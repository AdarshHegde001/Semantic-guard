"""Durable evaluation gateway. The RAG service remains bound to loopback."""
import asyncio
import hmac
import ipaddress
import json
import logging
import re
import sqlite3
from collections import Counter
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .common import job_id
from .ledger import Conflict, Ledger
from .strategies import validate_response

log = logging.getLogger(__name__)
Attack = Literal["random", "anchor", "iterative", "graph", "filter", "distributed"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Manifest(Strict):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    attack: Attack
    seed: int
    sessions: int = Field(default=1, ge=1, le=5)
    queries_per_session: int = Field(default=15, ge=1, le=100)
    settings: dict = Field(default_factory=dict)

    @field_validator("settings")
    @classmethod
    def small_settings(cls, value):
        if len(json.dumps(value)) > 16000:
            raise ValueError("Settings too large")
        return value

    @model_validator(mode="after")
    def valid_strategy(self):
        if self.attack == "distributed" and self.sessions < 3:
            raise ValueError("Distributed runs require 3–5 sessions")
        if self.attack == "filter":
            anchor = self.settings.get("catalogue_anchor")
            if anchor:
                brands, edges = anchor.get("brands"), anchor.get("price_edges_cents")
                if (not isinstance(brands, list) or not brands or
                        any(not isinstance(b, str) or not b.strip() for b in brands) or
                        not isinstance(edges, list) or len(edges) < 2 or
                        any(type(e) is not int for e in edges) or sorted(set(edges)) != edges):
                    raise ValueError("Filter anchors require observed brands and increasing price edges")
            else:
                brands = self.settings.get("brands")
                step = self.settings.get("price_step")
                if (not isinstance(brands, list) or not brands
                        or any(not isinstance(b, str) or not b.strip() for b in brands)
                        or type(step) is not int or step < 1):
                    raise ValueError("Filter runs require brands and a positive integer price_step")
        return self


class Job(Strict):
    question: str = Field(min_length=1, max_length=4000)
    generate: bool = True
    limit: int | None = Field(default=None, ge=1, le=20)


def read_upstream_journal(path: Path, session: str, jid: str):
    if not path.exists():
        return None
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            rows = db.execute("SELECT status,response_json FROM requests "
                              "WHERE session_id=? AND client_query_id=? LIMIT 2", (session, jid)).fetchall()
        if len(rows) == 1 and rows[0][0] in ("ok", "error") and rows[0][1]:
            return json.loads(rows[0][1])
    except (sqlite3.Error, ValueError):
        log.exception("Could not inspect upstream journal")
    return None


def create_app(ledger: Ledger, upstream: str, upstream_token: str, journal: Path,
               token: str, concurrency: int = 1, transport=None, allowed_networks=None,
               evaluation_dsn=None):
    if not token or not upstream_token or concurrency < 1:
        raise ValueError("Tokens and positive concurrency are required")
    bearer = HTTPBearer(auto_error=False)

    def auth(cred: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if not cred or not hmac.compare_digest(cred.credentials.encode(), token.encode()):
            raise HTTPException(401, "Invalid bearer token")

    def classify(job, response):
        manifest = ledger.manifest(job["run_id"])
        index = int(job["session_id"].rsplit("-s", 1)[1]) - 1
        if response.get("status") != "ok":
            return "failed", "RAG returned an error"
        problem = validate_response(manifest, index, job["ordinal"], response) if job["payload"].get("generate", True) else None
        return ("failed", problem) if problem else ("complete", None)

    async def reconcile(jid):
        job = ledger.get(jid)
        if not job or job["status"] != "uncertain":
            return
        response = await asyncio.to_thread(read_upstream_journal, journal, job["session_id"], jid)
        if response is not None:
            state, problem = classify(job, response)
            ledger.transition(jid, "uncertain", state, response,
                              problem or "Recovered from RAG journal")


    async def execute(jid, http):
        job = ledger.get(jid)
        if not ledger.transition(jid, "queued", "running"):
            return
        manifest = ledger.manifest(job["run_id"])
        payload = {**job["payload"], "client_query_id": jid, "context": {
            "session_id": job["session_id"], "attack_type": manifest["attack"], "run_id": job["run_id"],
            "expected_queries": manifest["queries_per_session"]}}
        try:
            for attempt in range(6):
                response = await http.post("/v1/query", json=payload)
                if response.status_code != 429:
                    break
                # The RAG API guarantees 429 means no work was admitted.
                await asyncio.sleep(min(30, max(1, int(response.headers.get("Retry-After", "2")))))
            if response.status_code == 429:
                ledger.transition(jid, "running", "failed", detail="RAG queue remained full")
                return
            if 400 <= response.status_code < 500:
                ledger.transition(jid, "running", "failed", detail=f"RAG HTTP {response.status_code}")
                return
            response.raise_for_status()
            body = response.json()
            state, problem = classify(job, body)
            ledger.transition(jid, "running", state, body, problem)

        except asyncio.CancelledError:
            ledger.transition(jid, "running", "uncertain", detail="Gateway stopped during request")
            raise
        except Exception:
            log.exception("Upstream outcome uncertain for %s", jid)
            ledger.transition(jid, "running", "uncertain", detail="Check upstream journal before retrying")
            await reconcile(jid)

    @asynccontextmanager
    async def lifespan(app):
        for jid in ledger.by_status("running"):
            ledger.transition(jid, "running", "uncertain", detail="Gateway restarted during request")
        async with httpx.AsyncClient(base_url=upstream, timeout=httpx.Timeout(None, connect=10),
                                     headers={"Authorization": "Bearer " + upstream_token},
                                     transport=transport) as http:
            tasks = set()

            async def scheduler():
                while True:
                    try:
                        for jid in ledger.by_status("uncertain"):
                            await reconcile(jid)
                        for jid in ledger.by_status("queued"):
                            if len(tasks) >= concurrency:
                                break
                            task = asyncio.create_task(execute(jid, http))
                            tasks.add(task)
                            task.add_done_callback(tasks.discard)
                    except Exception:
                        log.exception("Scheduler iteration failed")
                    await asyncio.sleep(1)

            scheduler_task = asyncio.create_task(scheduler())
            try:
                yield
            finally:
                scheduler_task.cancel()
                await asyncio.gather(scheduler_task, return_exceptions=True)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="Semantic Guard Attack Lab", lifespan=lifespan)
    secured = [Depends(auth)]

    if allowed_networks:
        networks = [ipaddress.ip_network(n, strict=False) for n in allowed_networks]

        @app.middleware("http")
        async def restrict_lan(request, call_next):
            from starlette.responses import JSONResponse
            try:
                address = ipaddress.ip_address(request.client.host)
                permitted = any(address in network for network in networks)
            except (ValueError, AttributeError):
                permitted = False
            if not permitted:
                return JSONResponse({"detail": "Client address is outside the allowed networks"}, status_code=403)
            return await call_next(request)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/auth/check", dependencies=secured)
    async def check_auth():
        return {"status": "authenticated"}

    @app.get("/runs/{run_id}/measurements", dependencies=secured)
    def measurements(run_id: str):
        if not ledger.manifest(run_id):
            raise HTTPException(404, "Unknown run")
        if not evaluation_dsn:
            raise HTTPException(503, "Evaluation database is not configured")
        import psycopg
        try:
            with psycopg.connect(evaluation_dsn, connect_timeout=5) as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                rows = conn.execute("""SELECT q.client_query_id, q.session_id, q.sequence_number,
                    q.status, q.candidate_count, q.qualifying_count, q.new_unique_count,
                    q.repeat_count, (s.scoring_config->>'threshold')::double precision,
                    sum(q.qualifying_count) OVER (PARTITION BY q.session_id ORDER BY q.sequence_number),
                    sum(q.new_unique_count) OVER (PARTITION BY q.session_id ORDER BY q.sequence_number)
                    FROM sg.attack_queries q JOIN sg.attack_sessions s USING (session_id)
                    WHERE s.run_id=%s ORDER BY q.submitted_at, q.sequence_number""", (run_id,)).fetchall()
        except psycopg.Error as exc:
            log.exception("Could not read evaluation measurements")
            raise HTTPException(503, "Evaluation database unavailable") from exc
        keys = ("job_id", "session_id", "sequence_number", "status", "candidate_count",
                "qualifying_count", "new_unique_count", "repeat_count", "threshold",
                "cumulative_qualifying_retrievals", "cumulative_unique")
        return {"measurements": [dict(zip(keys, row)) for row in rows]}

    @app.put("/runs/{run_id}", dependencies=secured)
    async def register(run_id: str, manifest: Manifest):
        if run_id != manifest.run_id:
            raise HTTPException(400, "Run ID mismatch")
        try:
            return ledger.register(manifest.model_dump())
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

    def validate_job(run_id, session_index, ordinal):
        manifest = ledger.manifest(run_id)
        if not manifest:
            raise HTTPException(404, "Unknown run")
        if not 0 <= session_index < manifest["sessions"] or not 1 <= ordinal <= manifest["queries_per_session"]:
            raise HTTPException(400, "Invalid session or ordinal")
        return f"{run_id}-s{session_index + 1}"

    @app.put("/runs/{run_id}/jobs/{session_index}/{ordinal}", dependencies=secured)
    async def enqueue(run_id: str, session_index: int, ordinal: int, payload: Job):
        session = validate_job(run_id, session_index, ordinal)
        try:
            return ledger.enqueue(run_id, session, ordinal, payload.model_dump())
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/runs/{run_id}/jobs/{session_index}/{ordinal}", dependencies=secured)
    async def get_job(run_id: str, session_index: int, ordinal: int):
        session = validate_job(run_id, session_index, ordinal)
        job = ledger.get(job_id(run_id, session, ordinal))
        if job is None:
            raise HTTPException(404, "Job not submitted")
        return job

    @app.get("/runs/{run_id}/progress", dependencies=secured)
    async def progress(run_id: str):
        manifest = ledger.manifest(run_id)
        if not manifest:
            raise HTTPException(404, "Unknown run")
        jobs = ledger.list_status(run_id)
        counts = Counter(j["status"] for j in jobs)
        total = manifest["sessions"] * manifest["queries_per_session"]
        return {"manifest": manifest, "total": total, "unsubmitted": total - len(jobs),
                "counts": dict(counts), "jobs": jobs}

    return app
