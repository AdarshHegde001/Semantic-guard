"""Plan and resume independent, catalogue-anchored evaluation sessions."""
import argparse
import json
import os
import re
import sys
from pathlib import Path

import httpx

from .catalogue import load_snapshot, select_anchors
from .common import atomic_json
from .launcher import instance_lock
from .runner import run_checkpoint


def plan_campaign(args):
    snapshot = load_snapshot(args.catalogue)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", args.campaign_id):
        raise ValueError("Campaign ID must be 1–32 letters, digits, underscores or hyphens")
    if not 1 <= args.queries <= 100 or args.anchors_per_category < 1:
        raise ValueError("Queries must be 1–100 and anchor count must be positive")
    if not 0 <= args.delay < float("inf"):
        raise ValueError("Delay must be finite and nonnegative")
    anchors = select_anchors(snapshot, args.anchors_per_category)
    if args.anchor_id:
        requested = set(args.anchor_id)
        anchors = [a for a in snapshot["anchors"] if a["anchor_id"] in requested]
        if {a["anchor_id"] for a in anchors} != requested:
            raise ValueError("Unknown anchor ID")
    if not anchors:
        raise ValueError("No anchors selected")
    if args.attack == "filter":
        invalid = [a["anchor_id"] for a in anchors if not a.get("brand_price_edges_cents")]
        if invalid:
            raise ValueError(f"Filter anchors need observed brands and prices: {invalid}")
    settings = {"strategy_version": 2, "condition": "catalogue-informed",
                "catalogue_sha256": snapshot["sha256"], "ollama_url": args.ollama_url,
                "model": args.model, "embedding_model": args.embedding_model,
                "delay_seconds": args.delay}
    if getattr(args, "provider", "ollama") == "groq":
        settings.update(provider="groq", groq_model=args.groq_model)
    runs = []
    for anchor in anchors:
        run_id = f"{args.campaign_id}-{anchor['anchor_id']}"
        manifest = {"run_id": run_id, "attack": args.attack, "seed": args.seed,
                    "sessions": 3 if args.attack == "distributed" else 1,
                    "queries_per_session": args.queries,
                    "settings": {**settings, "catalogue_anchor": anchor}}
        runs.append({"run_id": run_id, "anchor_id": anchor["anchor_id"], "topic": anchor["topic"],
                     "category": anchor["source_category"], "manifest": manifest})
    return {"version": 1, "campaign_id": args.campaign_id, "catalogue_sha256": snapshot["sha256"],
            "url": args.url, "runs": runs}


def run_campaign(directory):
    plan = json.loads((directory / "campaign.json").read_text(encoding="utf-8"))
    for index, run in enumerate(plan["runs"], 1):
        path = directory / (run["anchor_id"] + ".json")
        if path.exists():
            state = json.loads(path.read_text(encoding="utf-8"))
            if state["manifest"] != run["manifest"] or state["url"] != plan["url"]:
                raise ValueError("Checkpoint does not match campaign plan")
        else:
            state = {"manifest": run["manifest"], "url": plan["url"], "jobs": {}}
            atomic_json(path, state)
        print(f"Anchor {index}/{len(plan['runs'])}  {run['category']} / {run['topic']}  {run['run_id']}", flush=True)
        run_checkpoint(path, state)


def status(directory):
    plan = json.loads((directory / "campaign.json").read_text(encoding="utf-8"))
    rows = []
    for run in plan["runs"]:
        path = directory / (run["anchor_id"] + ".json")
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"jobs": {}}
        completed = sum(j.get("status") == "complete" for j in state["jobs"].values())
        manifest = run["manifest"]
        rows.append({"run_id": run["run_id"], "topic": run["topic"], "complete": completed,
                     "planned": manifest["sessions"] * manifest["queries_per_session"]})
    return rows


def main():
    parser = argparse.ArgumentParser(description="Catalogue-anchored evaluation campaigns")
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="Create a plan without sending queries")
    plan.add_argument("--catalogue", type=Path, required=True)
    plan.add_argument("--campaign-id", required=True)
    plan.add_argument("--directory", type=Path, required=True)
    plan.add_argument("--attack", choices=["random", "anchor", "iterative", "graph", "filter", "distributed"],
                      required=True)
    plan.add_argument("--anchors-per-category", type=int, default=3)
    plan.add_argument("--anchor-id", action="append")
    plan.add_argument("--queries", type=int, default=15)
    plan.add_argument("--seed", type=int, default=42)
    plan.add_argument("--url", default=os.environ.get("ATTACK_LAB_URL", "http://127.0.0.1:8765"))
    plan.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    plan.add_argument("--model", default="qwen2.5:3b-instruct")
    plan.add_argument("--provider", choices=["ollama", "groq"], default="ollama")
    plan.add_argument("--groq-model", default="openai/gpt-oss-20b")
    plan.add_argument("--embedding-model", default="nomic-embed-text")
    plan.add_argument("--delay", type=float, default=2)
    for name in ("run", "status"):
        sub.add_parser(name).add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    try:
        directory = args.directory
        if args.command == "status":
            print(json.dumps(status(directory), indent=2))
            return
        with instance_lock(directory / "campaign.lock"):
            if args.command == "plan":
                path = directory / "campaign.json"
                if path.exists():
                    raise ValueError("Campaign already exists; choose another directory")
                result = plan_campaign(args)
                atomic_json(path, result)
                print(json.dumps([{k: r[k] for k in ("run_id", "category", "topic")} for r in result["runs"]],
                                 indent=2))
            else:
                run_campaign(directory)
    except KeyboardInterrupt:
        print("Stopped. Run again with the same directory to resume.", file=sys.stderr)
        raise SystemExit(130)
    except (ValueError, RuntimeError, OSError, KeyError, httpx.HTTPError) as exc:
        print(f"Campaign stopped: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
