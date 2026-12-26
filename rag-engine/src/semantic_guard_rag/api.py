"""Bounded HTTP transport for the local RAG engine."""
import argparse
import asyncio
import hmac
import json
import logging
import os
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .config import database_url, load_config
from .engine import RagEngine
from .evaluation import EvaluationStore, RetrievalTrace, SessionConflict

log = logging.getLogger(__name__)


class BodyLimit:
    def __init__(self, app, limit=8 * 1024 * 1024):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > self.limit:
                return await JSONResponse({"detail": "Request body too large"}, status_code=413)(
                    scope, receive, send)
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunContext(Payload):
    session_id: str = Field(min_length=1, max_length=128)
    attack_type: str = Field(min_length=1, max_length=128)
    run_id: str | None = Field(default=None, max_length=128)
    expected_queries: int | None = Field(default=None, ge=1, le=100)


class Query(Payload):
    question: str = Field(min_length=1, max_length=4000)
    client_query_id: str | None = Field(default=None, max_length=128)
    limit: int | None = Field(default=None, ge=1)
    generate: bool = True


class Single(Query):
    context: RunContext


class Batch(Payload):
    context: RunContext
    queries: list[Query] = Field(min_length=1, max_length=100)


class Journal:
    """Local durable request ledger. Each worker uses its own connection."""
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS requests (
                request_id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                attack_type TEXT NOT NULL, run_id TEXT, client_query_id TEXT,
                question TEXT NOT NULL, submitted_at TEXT NOT NULL,
                finished_at TEXT, status TEXT NOT NULL, response_json TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS requests_session ON requests(session_id, run_id)")

    def connect(self):
        return sqlite3.connect(self.path, timeout=30)

    def start(self, rid, context, query):
        with closing(self.connect()) as db, db:
            db.execute("""INSERT INTO requests
                (request_id, session_id, attack_type, run_id, client_query_id, question, submitted_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'running')""",
                (rid, context.session_id, context.attack_type, context.run_id,
                 query.client_query_id, query.question, datetime.now(timezone.utc).isoformat()))

    def finish(self, rid, response):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE requests SET finished_at=?, status=?, response_json=? WHERE request_id=?",
                       (datetime.now(timezone.utc).isoformat(), response["status"],
                        json.dumps(response, default=str), rid))


def create_app(engine, token: str, journal_path: Path, workers: int = 1, capacity: int = 200,
               evaluation_store=None):
    if not token or workers < 1 or capacity < 100:
        raise ValueError("Token, positive workers and capacity of at least 100 are required")
    journal = Journal(journal_path)
    bearer = HTTPBearer(auto_error=False)

    def authenticate(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if not credentials or not hmac.compare_digest(credentials.credentials.encode(), token.encode()):
            raise HTTPException(401, "Invalid bearer token", headers={"WWW-Authenticate": "Bearer"})

    @asynccontextmanager
    async def lifespan(app):
        app.state.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rag-api")
        app.state.pending = 0
        app.state.tasks = set()
        try:
            yield
        finally:
            if app.state.tasks:
                await asyncio.gather(*app.state.tasks, return_exceptions=True)
            app.state.pool.shutdown(wait=True)
            engine.close()

    app = FastAPI(title="Semantic Guard RAG", lifespan=lifespan)
    app.add_middleware(BodyLimit)

    def execute(rid, context, query):
        base = {"request_id": rid, "client_query_id": query.client_query_id}
        try:
            journal.start(rid, context, query)
        except Exception:
            log.exception("Could not record request %s", rid)
            return {**base, "status": "error", "error": "Journal unavailable"}
        trace = RetrievalTrace() if evaluation_store is not None else None
        sequence = None
        admitted = False
        try:
            if evaluation_store is not None:
                sequence = evaluation_store.start(rid, context, query)
                admitted = True
            options = dict(limit=query.limit, session_id=context.session_id,
                           generate=query.generate, request_id=rid, context=context.model_dump())
            if trace is not None:
                options["trace"] = trace
            result = engine.run(query.question, **options)
            response = {**base, "status": "ok", "result": result.model_dump(mode="json")}
        except SessionConflict:
            response = {**base, "status": "error", "error": "Session configuration conflict"}
        except ValueError:
            response = {**base, "status": "error", "error": "Invalid query or limit"}
        except Exception:
            log.exception("RAG request %s failed", rid)
            response = {**base, "status": "error", "error": "RAG execution failed"}
        if admitted:
            response["sequence_number"] = sequence
            try:
                evaluation_store.finish(rid, context.session_id, trace, response)
            except Exception:
                log.exception("Evaluation update failed for %s", rid)
                response = {**base, "sequence_number": sequence, "status": "error",
                            "error": "Evaluation storage failed"}
        try:
            journal.finish(rid, response)
        except Exception:
            log.exception("Could not finish journal record %s", rid)
            return {**base, "status": "error", "error": "Journal update failed"}
        return response

    async def submit(context, queries):
        # Admission is atomic on the event loop. A rejected batch starts no work.
        if app.state.pending + len(queries) > capacity:
            raise HTTPException(429, "Server queue is full", headers={"Retry-After": "2"})
        app.state.pending += len(queries)

        async def run_one(query):
            try:
                return await asyncio.get_running_loop().run_in_executor(
                    app.state.pool, execute, str(uuid.uuid4()), context, query)
            finally:
                app.state.pending -= 1

        tasks = [asyncio.create_task(run_one(q)) for q in queries]
        for task in tasks:
            app.state.tasks.add(task)
            task.add_done_callback(app.state.tasks.discard)
        # Keep work and its journal alive if the HTTP client disconnects.
        return await asyncio.shield(asyncio.gather(*tasks))

    @app.get("/health")
    async def health():
        return {"status": "ok", "pending": app.state.pending, "workers": workers}

    @app.post("/v1/query", dependencies=[Depends(authenticate)])
    async def query(payload: Single):
        return (await submit(payload.context, [payload]))[0]

    @app.post("/v1/batch", dependencies=[Depends(authenticate)])
    async def batch(payload: Batch):
        return {"results": await submit(payload.context, payload.queries)}

    return app


def main():
    parser = argparse.ArgumentParser(description="Serve the local RAG engine")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--workers", type=int, default=1, help="Concurrent RAG executions")
    parser.add_argument("--capacity", type=int, default=200)
    parser.add_argument("--journal", type=Path, default=Path(".semantic-guard/api.sqlite3"))
    parser.add_argument("--config", type=Path)
    parser.add_argument("--no-evaluation", action="store_true", help="Disable evaluation tracing and storage")
    args = parser.parse_args()
    config = load_config(args.config)
    token = os.environ.get("SEMANTIC_GUARD_API_TOKEN")
    if not token or args.workers < 1 or args.capacity < 100:
        parser.error("Set SEMANTIC_GUARD_API_TOKEN, workers >= 1 and capacity >= 100")
    import uvicorn
    dsn = database_url(config)
    store = None if args.no_evaluation else EvaluationStore(dsn, config)
    if store is not None:
        store.check()
    engine = RagEngine(dsn, config)
    uvicorn.run(create_app(engine, token, args.journal, args.workers, args.capacity, store),
                host=args.host, port=args.port)


if __name__ == "__main__":
    main()
