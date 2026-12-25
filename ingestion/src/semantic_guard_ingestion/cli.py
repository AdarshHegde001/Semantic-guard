import argparse
import os
import tomllib
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from .loader import ensure_schema, import_categories, inspect_category

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "config" / "ingestion.toml"


def main():
    parser = argparse.ArgumentParser(description="Semantic Guard local ingestion")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--source-root", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    sub.add_parser("status")
    sub.add_parser("prepare-model", help="Download or reuse the configured embedding model")
    for name in ("inspect", "import"):
        command = sub.add_parser(name)
        group = command.add_mutually_exclusive_group()
        group.add_argument("--category", action="append")
        group.add_argument("--all", action="store_true")
        if name == "import":
            command.add_argument("--force", action="store_true")
            command.add_argument("--batch-size", type=int)
    command = sub.add_parser("embed")
    command.add_argument("--kind", choices=("products", "reviews"), required=True)
    command.add_argument("--batch-size", type=int)
    command.add_argument("--limit", type=int, help="Process at most this many records")
    command.add_argument("--device", choices=("cpu", "cuda", "mps"), help="Override the configured device")
    sub.add_parser("indexes")
    args = parser.parse_args()
    config_path = args.config.expanduser().resolve()
    with config_path.open("rb") as stream:
        config = tomllib.load(stream)
    load_dotenv(ROOT / ".env")
    root = args.source_root or (config_path.parent / config["source_root"]).resolve()
    dsn = os.environ.get(config.get("database_url_env", "DATABASE_URL"))
    if args.command == "prepare-model":
        from .embeddings import prepare_model
        prepare_model(config["embedding"])
        return
    if args.command in ("inspect", "import"):
        categories = None if args.all else (args.category or config["categories"])
        if args.command == "inspect":
            if categories is None:
                categories = sorted(p.name for p in root.iterdir() if (p / "COMPLETE.json").is_file())
            for category in categories:
                if Path(category).name != category:
                    parser.error("Invalid category")
                files = inspect_category(root / category, config["schema_version"])
                print(category, {k: v["rows"] for k, v in files.manifest["files"].items()})
            return
    if not dsn:
        parser.error("Set DATABASE_URL in ingestion/.env or the environment")
    if args.command == "import":
        size = args.batch_size if args.batch_size is not None else config["batch_size"]
        if size < 1:
            parser.error("Batch size must be positive")
        import_categories(dsn, root, categories, config["schema_version"], size, args.force)
    elif args.command == "embed":
        from .embeddings import embed
        if args.limit is not None and args.limit < 1:
            parser.error("--limit must be positive")
        embedding_config = dict(config["embedding"])
        if args.device:
            embedding_config["device"] = args.device
        print("Processed", embed(dsn, embedding_config, args.kind, args.batch_size, args.limit))
    else:
        with psycopg.connect(dsn) as conn:
            if args.command == "migrate":
                ensure_schema(conn)
                print("Semantic Guard schema ready")
            elif args.command == "indexes":
                conn.execute((ROOT / "migrations" / "vector_indexes.sql").read_text(), prepare=False)
                print("Vector indexes ready")
            elif args.command == "status":
                for row in conn.execute("SELECT category,product_count,review_count,relationship_count,imported_at FROM sg.ingestion_runs ORDER BY category"):
                    print(row)
                for table in ("products", "reviews"):
                    print(table, conn.execute(f"SELECT count(*),count(embedding) FROM sg.{table}").fetchone(),
                          "(total, embedded)")


if __name__ == "__main__":
    main()
