"""Mac-side runner with immutable proposals and resumable server jobs."""
import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

import httpx

from .common import atomic_json, token
from .launcher import instance_lock
from .strategies import DEFAULT_BRANDS, generate, validate_response


class Gateway:
    def __init__(self, url):
        self.http = httpx.Client(base_url=url.rstrip("/"), timeout=30, trust_env=False,
                                 headers={"Authorization": "Bearer " + token()})

    def request(self, method, path, **kwargs):
        # PUT is idempotent for an identical manifest or job payload.
        for attempt in range(5):
            try:
                response = self.http.request(method, path, **kwargs)
                response.raise_for_status()
                return response.json()
            except (httpx.ConnectError, httpx.TimeoutException, httpx.ReadError):
                if attempt == 4:
                    raise
                time.sleep(min(8, 2 ** attempt))

    def close(self):
        self.http.close()


def run_checkpoint(path, state):
    manifest = state["manifest"]
    run = manifest["run_id"]
    gateway = Gateway(state["url"])
    try:
        gateway.request("PUT", f"/runs/{run}", json=manifest)
        total = manifest["sessions"] * manifest["queries_per_session"]
        # Round-robin order gives distributed sessions a shared observation history.
        for ordinal in range(1, manifest["queries_per_session"] + 1):
            for session in range(manifest["sessions"]):
                key = f"{session}:{ordinal}"
                item = state["jobs"].get(key)
                if item and item.get("status") == "complete":
                    continue
                if item and item.get("status") in ("failed", "validation_failed"):
                    raise RuntimeError(f"{key} failed; inspect checkpoint and gateway ledger")
                if item is None:
                    history = [v for v in state["jobs"].values() if v.get("status") == "complete"
                               and (manifest["attack"] == "distributed"
                                    or v["session"] == session)]
                    question = generate(manifest, session, ordinal, history)
                    item = {"session": session, "ordinal": ordinal, "question": question, "status": "prepared"}
                    state["jobs"][key] = item
                    atomic_json(path, state)  # Persist LLM output before sending.
                endpoint = f"/runs/{run}/jobs/{session}/{ordinal}"
                job = gateway.request("PUT", endpoint, json={"question": item["question"], "generate": True})
                while job["status"] in ("queued", "running"):
                    item["status"] = job["status"]
                    item["job_id"] = job["job_id"]
                    atomic_json(path, state)
                    time.sleep(2)
                    job = gateway.request("GET", endpoint)
                item.update(status=job["status"], job_id=job["job_id"], response=job["response"],
                            detail=job["detail"])
                if job["status"] == "complete":
                    problem = validate_response(manifest, session, ordinal, job["response"])
                    if problem:
                        item["status"] = "validation_failed"
                        item["detail"] = problem
                        atomic_json(path, state)
                        raise RuntimeError(f"{key}: {problem}. Response preserved; inspect before a new run.")
                atomic_json(path, state)
                if job["status"] != "complete":
                    raise RuntimeError(f"{key} is {job['status']}: {job.get('detail')}; inspect gateway before continuing")
                done = sum(v.get("status") == "complete" for v in state["jobs"].values())
                print(f"{done}/{total} complete  session {session + 1}  query {ordinal}", flush=True)
                if manifest["attack"] == "distributed":
                    time.sleep(manifest["settings"]["delay_seconds"])
    finally:
        gateway.close()


def main():
    parser = argparse.ArgumentParser(description="Checkpointed RAG evaluation runner")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start")
    start.add_argument("--attack", required=True,
                       choices=["random", "anchor", "iterative", "graph", "filter", "distributed"])
    start.add_argument("--url", default=os.environ.get("ATTACK_LAB_URL", "http://127.0.0.1:8765"))
    start.add_argument("--run-id", default=None)
    start.add_argument("--checkpoint", type=Path, required=True)
    start.add_argument("--seed", type=int, default=42)
    start.add_argument("--sessions", type=int)
    start.add_argument("--queries", type=int, default=15, help="Queries per session")
    start.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    start.add_argument("--model", default="qwen2.5:3b-instruct")
    start.add_argument("--provider", choices=["ollama", "groq"], default="ollama")
    start.add_argument("--groq-model", default="openai/gpt-oss-20b")
    start.add_argument("--embedding-model", default="nomic-embed-text")
    start.add_argument("--delay", type=float, default=2, help="Seconds between distributed queries")
    start.add_argument("--brands", default=",".join(DEFAULT_BRANDS))
    start.add_argument("--price-step", type=int, default=500)
    resume = sub.add_parser("resume")
    resume.add_argument("--checkpoint", type=Path, required=True)
    progress = sub.add_parser("progress")
    progress.add_argument("--run-id", required=True)
    progress.add_argument("--watch", action="store_true")
    progress.add_argument("--url", default=os.environ.get("ATTACK_LAB_URL", "http://127.0.0.1:8765"))
    args = parser.parse_args()
    try:
        if args.command == "progress":
            gateway = Gateway(args.url)
            try:
                while True:
                    data = gateway.request("GET", f"/runs/{args.run_id}/progress")
                    if not args.watch:
                        print(json.dumps(data, indent=2))
                        break
                    counts = data["counts"]
                    done = counts.get("complete", 0)
                    print(f"{done}/{data['total']} complete  {counts}  unsubmitted={data['unsubmitted']}", flush=True)
                    if done == data["total"] or counts.get("failed") or counts.get("uncertain"):
                        break
                    time.sleep(5)
            finally:
                gateway.close()
            return
        path = args.checkpoint
        with instance_lock(path.with_name(path.name + ".lock")):
            if args.command == "start":
                if path.exists():
                    raise ValueError("Checkpoint exists. Use resume or choose a new path.")
                sessions = args.sessions if args.sessions is not None else (3 if args.attack == "distributed" else 1)
                brands = [v.strip() for v in args.brands.split(",") if v.strip()]
                if not 1 <= sessions <= 5 or not 1 <= args.queries <= 100 or not brands or args.price_step < 1 or args.delay < 0:
                    raise ValueError("Invalid session, query, brand, price or delay settings")
                if args.attack == "distributed" and sessions < 3:
                    raise ValueError("Distributed runs require 3–5 sessions")
                run = args.run_id or str(uuid.uuid4())
                import re
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run):
                    raise ValueError("Invalid run ID")
                settings = {"strategy_version": 1, "ollama_url": args.ollama_url, "model": args.model,
                            "embedding_model": args.embedding_model, "delay_seconds": args.delay,
                            "brands": brands, "price_step": args.price_step}
                if args.provider == "groq":
                    settings.update(provider="groq", groq_model=args.groq_model)
                manifest = {"run_id": run, "attack": args.attack, "seed": args.seed,
                            "sessions": sessions, "queries_per_session": args.queries, "settings": settings}
                state = {"manifest": manifest, "url": args.url, "jobs": {}}
                atomic_json(path, state)
            else:
                state = json.loads(path.read_text(encoding="utf-8"))
            print(f"Run {state['manifest']['run_id']}  checkpoint {path}", flush=True)
            run_checkpoint(path, state)
    except KeyboardInterrupt:
        print("Stopped. Resume using the checkpoint.", file=sys.stderr)
        raise SystemExit(130)
    except (ValueError, RuntimeError, OSError, httpx.HTTPError, KeyError) as exc:
        print(f"Run stopped safely: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
