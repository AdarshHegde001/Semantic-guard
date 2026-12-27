"""Export the attack evaluation tables to reproducible CSV files."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import psycopg

from semantic_guard_rag.config import database_url, load_config


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "data" / "attacks-sim"
BATCH_SIZE = 1000

EXPORTS = {
    "attack_sessions.csv": (
        "SELECT session_id, attack_type, run_id, scoring_config, expected_queries, "
        "next_sequence, created_at FROM sg.attack_sessions ORDER BY created_at, session_id",
        ("session_id", "attack_type", "run_id", "scoring_config", "expected_queries",
         "next_sequence", "created_at"),
    ),
    "attack_queries.csv": (
        "SELECT query_id, session_id, sequence_number, client_query_id, query_text, "
        "query_embedding::text AS query_embedding, embedding_model, status, generate, "
        "submitted_at, finished_at, candidate_count, qualifying_count, new_unique_count, "
        "repeat_count, response_json, trace_metadata "
        "FROM sg.attack_queries ORDER BY session_id, sequence_number",
        ("query_id", "session_id", "sequence_number", "client_query_id", "query_text",
         "query_embedding", "embedding_model", "status", "generate", "submitted_at",
         "finished_at", "candidate_count", "qualifying_count", "new_unique_count",
         "repeat_count", "response_json", "trace_metadata"),
    ),
    "attack_query_products.csv": (
        "SELECT query_id, product_id, candidate_rank, dense_similarity, lexical_score, "
        "rrf_score, rerank_score, qualifies, final_rank, sent_to_llm, is_new, "
        "previous_seen_count FROM sg.attack_query_products "
        "ORDER BY query_id, candidate_rank, product_id",
        ("query_id", "product_id", "candidate_rank", "dense_similarity", "lexical_score",
         "rrf_score", "rerank_score", "qualifies", "final_rank", "sent_to_llm", "is_new",
         "previous_seen_count"),
    ),
    "attack_session_products.csv": (
        "SELECT session_id, product_id, first_query_id, first_sequence, last_sequence, "
        "times_retrieved, best_score FROM sg.attack_session_products "
        "ORDER BY session_id, first_sequence, product_id",
        ("session_id", "product_id", "first_query_id", "first_sequence", "last_sequence",
         "times_retrieved", "best_score"),
    ),
}


def csv_value(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    return value


def export_table(conn, destination: Path, filename: str, query: str, columns: tuple[str, ...]):
    row_count = 0
    with destination.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(columns)
        with conn.cursor(name=f"export_{filename.removesuffix('.csv')}") as cursor:
            cursor.execute(query)
            while batch := cursor.fetchmany(BATCH_SIZE):
                writer.writerows([[csv_value(value) for value in row] for row in batch])
                row_count += len(batch)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    return {"rows": row_count, "bytes": destination.stat().st_size, "sha256": digest}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Export all four attack-study tables to CSV")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--config", type=Path, help="Optional RAG TOML configuration")
    args = parser.parse_args()

    config = load_config(args.config)
    dsn = database_url(config)
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="attacks-sim-export-", dir=output_dir.parent) as temp:
        staging = Path(temp)
        manifest = {
            "exported_at_utc": datetime.now(timezone.utc).isoformat(),
            "source_schema": "sg",
            "tables": {},
        }
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                for filename, (query, columns) in EXPORTS.items():
                    manifest["tables"][filename] = export_table(
                        conn, staging / filename, filename, query, columns
                    )

        manifest_path = staging / "export_manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        for path in (*staging.iterdir(),):
            os.replace(path, output_dir / path.name)

    print(f"Exported attack study data to {output_dir}")
    for filename, details in manifest["tables"].items():
        print(f"{filename}: {details['rows']:,} rows, {details['bytes']:,} bytes")
    print("export_manifest.json: row counts and SHA-256 checksums")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
