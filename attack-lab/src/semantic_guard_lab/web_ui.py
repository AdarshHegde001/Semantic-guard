"""Local Mac dashboard for planning and running catalogue campaigns."""
import argparse
import ipaddress
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .campaign import plan_campaign, status
from .catalogue import load_snapshot
from .common import atomic_json
from .launcher import instance_lock

PRIVATE = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8",
                                            "172.16.0.0/12", "192.168.0.0/16")]
STATIC = Path(__file__).parent / "static"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Connection(Model):
    ip: str
    port: int = Field(default=8765, ge=1, le=65535)
    token: str = Field(min_length=1, max_length=512)


class Plan(Model):
    campaign_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    attack: str
    anchor_ids: list[str] = Field(min_length=1, max_length=100)
    queries: int = Field(default=15, ge=1, le=100)
    seed: int = 42
    model: str = Field(default="qwen2.5:3b-instruct", max_length=200)
    provider: Literal["ollama", "groq"] = "ollama"
    groq_model: str = Field(default="openai/gpt-oss-20b", min_length=1, max_length=200,
                            pattern=r"^[A-Za-z0-9_./:-]+$")
    embedding_model: str = Field(default="nomic-embed-text", max_length=200)
    ollama_url: str = Field(default="http://127.0.0.1:11434", max_length=200)
    delay: float = Field(default=2, ge=0, le=3600)


class GroqKey(Model):
    key: str = Field(min_length=1, max_length=512)


def lan_url(ip, port):
    try:
        addr = ipaddress.IPv4Address(ip)
    except ipaddress.AddressValueError as exc:
        raise ValueError("Enter the laptop's private IPv4 address") from exc
    if not any(addr in n for n in PRIVATE):
        raise ValueError("Only private or loopback IPv4 addresses are allowed")
    return f"http://{addr}:{port}"


def create_ui(catalogue: Path, state_root: Path):
    snapshot = load_snapshot(catalogue)
    root = state_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    app = FastAPI(title="Semantic Guard Lab Dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    connection = {}
    groq_key = {"value": os.environ.get("GROQ_API_KEY", "").strip()}
    processes = {}
    lock = threading.Lock()

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        if request.method in ("POST", "PUT", "DELETE", "PATCH"):
            if request.headers.get("X-Guard-UI") != "1":
                return JSONResponse({"detail": "Missing UI request header"}, status_code=403)
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "Invalid origin"}, status_code=403)
        return await call_next(request)

    def directory(cid):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", cid):
            raise HTTPException(400, "Invalid campaign ID")
        return root / cid

    def get_plan(cid):
        path = directory(cid) / "campaign.json"
        if not path.exists():
            raise HTTPException(404, "Campaign not found")
        return json.loads(path.read_text(encoding="utf-8"))

    def remote(path, timeout=5):
        if not connection:
            raise HTTPException(400, "Connect to the laptop first")
        try:
            with httpx.Client(base_url=connection["url"], timeout=timeout, trust_env=False,
                              headers={"Authorization": "Bearer " + connection["token"]}) as client:
                response = client.get(path)
                if response.status_code == 401:
                    raise HTTPException(401, "Laptop rejected the token")
                response.raise_for_status()
                return response.json()
        except httpx.HTTPError as exc:
            raise HTTPException(502, "Cannot reach the laptop gateway") from exc

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/api/catalogue")
    def get_catalogue():
        return {"sha256": snapshot["sha256"], "anchors": snapshot["anchors"]}

    @app.post("/api/connect")
    def connect(payload: Connection):
        try:
            url = lan_url(payload.ip, payload.port)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        try:
            with httpx.Client(base_url=url, timeout=5, trust_env=False,
                              headers={"Authorization": "Bearer " + payload.token}) as client:
                response = client.get("/auth/check")
                if response.status_code == 401:
                    raise HTTPException(401, "Invalid gateway token")
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(502, "Cannot reach the gateway. Check IP, port, firewall and --lan.") from exc
        with lock:
            connection.clear()
            connection.update(url=url, token=payload.token)
        return {"connected": True, "url": url}

    @app.get("/api/connection")
    def connection_status():
        return {"connected": bool(connection), "url": connection.get("url")}

    @app.get("/api/providers/groq")
    def groq_status():
        return {"configured": bool(groq_key["value"])}

    @app.post("/api/providers/groq")
    def configure_groq(payload: GroqKey):
        key = payload.key.strip()
        if not key or any(c.isspace() for c in key):
            raise HTTPException(400, "Enter a valid Groq API key")
        with lock:
            groq_key["value"] = key
        return {"configured": True}

    @app.post("/api/campaigns")
    def plan(payload: Plan):
        if payload.attack not in ("random", "anchor", "iterative", "graph", "filter", "distributed"):
            raise HTTPException(400, "Unknown strategy")
        if not connection:
            raise HTTPException(400, "Connect to the laptop first")
        # The model endpoint runs on this Mac.
        if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?/?", payload.ollama_url):
            raise HTTPException(400, "Ollama URL must be a local HTTP address")
        path = directory(payload.campaign_id)
        args = SimpleNamespace(catalogue=catalogue, campaign_id=payload.campaign_id,
            queries=payload.queries, anchors_per_category=1, anchor_id=payload.anchor_ids,
            delay=payload.delay, attack=payload.attack, seed=payload.seed, url=connection["url"],
            ollama_url=payload.ollama_url, model=payload.model, embedding_model=payload.embedding_model,
            provider=payload.provider, groq_model=payload.groq_model)
        try:
            result = plan_campaign(args)
            with lock:
                if (path / "campaign.json").exists():
                    raise HTTPException(409, "Campaign ID already exists")
                atomic_json(path / "campaign.json", result)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"campaign_id": payload.campaign_id, "anchors": len(result["runs"]),
                "total": sum(r["manifest"]["sessions"] * payload.queries for r in result["runs"])}

    def process_state(cid):
        proc = processes.get(cid)
        if proc is not None:
            code = proc.poll()
            return "running" if code is None else ("finished" if code == 0 else "stopped")
        path = directory(cid)
        if (path / "campaign.lock").exists():
            try:
                with instance_lock(path / "campaign.lock"):
                    pass
            except OSError:
                return "running_external"
        if (path / "campaign.json").exists():
            rows = status(path)
            if rows and all(r["complete"] == r["planned"] for r in rows):
                return "finished"
            if any(r["complete"] for r in rows):
                return "stopped"
        return "planned"

    @app.get("/api/campaigns")
    def campaigns():
        return [{"campaign_id": p.parent.name, "state": process_state(p.parent.name)}
                for p in sorted(root.glob("*/campaign.json"), key=lambda p: p.stat().st_mtime, reverse=True)]

    @app.post("/api/campaigns/{cid}/run")
    def run(cid: str):
        plan = get_plan(cid)
        with lock:
            if process_state(cid) in ("running", "running_external"):
                raise HTTPException(409, "Campaign is already running")
            if not connection or connection["url"] != plan["url"]:
                raise HTTPException(400, "Connect to the laptop used in this campaign plan")
            remote("/auth/check")
            env = {**os.environ, "ATTACK_LAB_TOKEN": connection["token"]}
            if any(r["manifest"]["settings"].get("provider") == "groq" for r in plan["runs"]):
                if not groq_key["value"]:
                    raise HTTPException(400, "Configure the Groq API key before running this campaign")
                env["GROQ_API_KEY"] = groq_key["value"]
            path = directory(cid)
            with (path / "runner.log").open("ab") as log:
                processes[cid] = subprocess.Popen([sys.executable, "-m", "semantic_guard_lab.campaign",
                    "run", "--directory", str(path)], env=env, stdout=log, stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL, start_new_session=True)
        return {"state": "running"}

    @app.post("/api/campaigns/{cid}/stop")
    def stop(cid: str):
        get_plan(cid)
        with lock:
            proc = processes.get(cid)
            if not proc or proc.poll() is not None:
                raise HTTPException(409, "No dashboard-managed process is running")
            proc.terminate()
        return {"state": "stopping"}

    @app.get("/api/campaigns/{cid}")
    def details(cid: str):
        plan = get_plan(cid)
        path = directory(cid)
        rows = status(path)
        products = set()
        for row, run in zip(rows, plan["runs"]):
            row["category"] = run["category"]
            row["anchor_id"] = run["anchor_id"]
            checkpoint = path / (run["anchor_id"] + ".json")
            if checkpoint.exists():
                data = json.loads(checkpoint.read_text(encoding="utf-8"))
                for job in data["jobs"].values():
                    if job.get("status") == "complete":
                        for product in ((job.get("response") or {}).get("result") or {}).get("products", []):
                            products.add(product["product_id"])
        return {"campaign_id": cid, "state": process_state(cid), "runs": rows,
                "attack": plan["runs"][0]["manifest"]["attack"], "url": plan["url"],
                "completed": sum(r["complete"] for r in rows), "total": sum(r["planned"] for r in rows),
                "unique_returned_products": len(products)}

    @app.get("/api/campaigns/{cid}/anchors/{anchor_id}")
    def anchor_results(cid: str, anchor_id: str):
        plan = get_plan(cid)
        run = next((r for r in plan["runs"] if r["anchor_id"] == anchor_id), None)
        if not run:
            raise HTTPException(404, "Unknown anchor")
        path = directory(cid) / (anchor_id + ".json")
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"jobs": {}}
        measurements = {}
        if connection and connection["url"] == plan["url"]:
            try:
                measurements = {m["job_id"]: m for m in remote(
                    f"/runs/{run['run_id']}/measurements")["measurements"]}
            except HTTPException:
                pass
        jobs = []
        for item in sorted(data["jobs"].values(), key=lambda j: (j["ordinal"], j["session"])):
            result = (item.get("response") or {}).get("result") or {}
            jobs.append({"session": item["session"] + 1, "ordinal": item["ordinal"],
                         "question": item["question"], "status": item["status"],
                         "detail": item.get("detail"), "answer": result.get("answer"),
                         "products": [{k: p.get(k) for k in ("product_id", "title", "brand", "category", "price")}
                                      for p in result.get("products", [])],
                         "measurement": measurements.get(item.get("job_id"))})
        return {"topic": run["topic"], "jobs": jobs}

    @app.get("/api/campaigns/{cid}/log")
    def campaign_log(cid: str):
        get_plan(cid)
        path = directory(cid) / "runner.log"
        if not path.exists():
            return {"text": ""}
        with path.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 16000))
            return {"text": stream.read().decode("utf-8", errors="replace")}

    @app.get("/api/campaigns/{cid}/export")
    def export(cid: str):
        plan = get_plan(cid)
        records = []
        for run in plan["runs"]:
            path = directory(cid) / (run["anchor_id"] + ".json")
            records.append({"run": run, "checkpoint": json.loads(path.read_text(encoding="utf-8"))
                            if path.exists() else None})
        return JSONResponse({"plan": plan, "records": records},
                            headers={"Content-Disposition": f'attachment; filename="{cid}.json"'})

    return app


def main():
    parser = argparse.ArgumentParser(description="Open the local attack lab dashboard")
    parser.add_argument("--catalogue", type=Path, default=Path("attack-lab/catalogues/pilot-anchors.json"))
    parser.add_argument("--state", type=Path, default=Path(".attack-lab/ui"))
    parser.add_argument("--port", type=int, default=8780)
    args = parser.parse_args()
    print(f"Open http://127.0.0.1:{args.port}", flush=True)
    uvicorn.run(create_ui(args.catalogue.resolve(), args.state), host="127.0.0.1",
                port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
