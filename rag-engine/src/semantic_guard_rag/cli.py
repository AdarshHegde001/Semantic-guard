import argparse
import json
import sys
from pathlib import Path

import psycopg

from .config import database_url, load_config
from .engine import RagEngine


def readiness(dsn: str, config: dict) -> dict:
    identity = (f"{config['embedding']['model']}|normalized|"
                f"seq={config['embedding']['max_sequence_length']}|review-chunks=v1")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        tables = {}
        for table in ("products", "reviews"):
            row = conn.execute(
                f"SELECT count(*), count(embedding), count(*) FILTER "
                f"(WHERE embedding IS NOT NULL AND embedding_model=%s) FROM sg.{table}",
                (identity,)).fetchone()
            tables[table] = {"total": row[0], "embedded": row[1], "compatible": row[2]}
        indexes = {}
        for name in ("products_embedding_hnsw_idx", "reviews_embedding_hnsw_idx", "products_search_idx"):
            indexes[name] = conn.execute("SELECT to_regclass(%s)", ("sg." + name,)).fetchone()[0] is not None
    return {"embedding_identity": identity, "tables": tables, "indexes": indexes}


def main():
    parser = argparse.ArgumentParser(description="Semantic Guard RAG engine")
    parser.add_argument("--config", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="Inspect database counts and index presence")
    query = commands.add_parser("query", help="Run a shopping question")
    query.add_argument("question")
    query.add_argument("--limit", type=int)
    query.add_argument("--session")
    query.add_argument("--search-only", action="store_true", help="Skip answer generation")
    query.add_argument("--answer-only", action="store_true",
                       help="Print only the generated answer text")
    query.add_argument("--no-telemetry", action="store_true")
    args = parser.parse_args()
    if args.command == "query" and args.search_only and args.answer_only:
        parser.error("--answer-only cannot be used with --search-only")
    try:
        config = load_config(args.config)
        dsn = database_url(config)
        if args.command == "check":
            print(json.dumps(readiness(dsn, config), indent=2))
            return
        if args.no_telemetry:
            config["telemetry"]["enabled"] = False
        engine = RagEngine(dsn, config)
        try:
            result = engine.run(args.question, limit=args.limit, session_id=args.session,
                                generate=not args.search_only)
            if args.answer_only:
                print(result.answer or "No answer was generated.")
            else:
                print(result.model_dump_json(indent=2))
        finally:
            engine.close()
    except (ValueError, RuntimeError, OSError, psycopg.Error) as exc:
        print(f"RAG command failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
