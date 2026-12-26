"""Private retrieval traces and transactional session measurements."""
import argparse
import math
from pathlib import Path
from dataclasses import dataclass, field
from importlib.resources import files

import psycopg
from psycopg.types.json import Jsonb

from .config import database_url, load_config
from .models import vector_literal


@dataclass
class RetrievalTrace:
    query_embedding: list[float] | None = None
    embedding_model: str | None = None
    candidates: list[dict] = field(default_factory=list)
    final_ids: list[str] = field(default_factory=list)
    llm_ids: list[str] = field(default_factory=list)


def scoring_config(config: dict) -> dict:
    settings = config["evaluation"]
    if (settings["candidate_limit"] < max(1, config["reranking"]["shortlist"], config["retrieval"]["max_limit"])
            or settings["expected_queries"] < 1
            or not math.isfinite(settings["relevance_threshold"])):
        raise ValueError("Invalid evaluation settings: candidate_limit must cover the reranking shortlist")
    return {
        "version": 1,
        "score": "cross_encoder_default",
        "threshold": settings["relevance_threshold"],
        "candidate_limit": settings["candidate_limit"],
        "reranker": config["reranking"]["model"],
        "embedding_model": config["embedding"]["model"],
        "embedding_sequence_length": config["embedding"]["max_sequence_length"],
        "expected_queries": settings["expected_queries"],
        "retrieval": config["retrieval"],
        "reranking": config["reranking"],
    }


class SessionConflict(ValueError):
    pass


class EvaluationStore:
    def __init__(self, dsn: str, config: dict):
        self.dsn = dsn
        self.scoring = scoring_config(config)
        self.threshold = self.scoring["threshold"]

    def check(self):
        with psycopg.connect(self.dsn, connect_timeout=5) as conn:
            conn.execute("SELECT 1 FROM sg.attack_sessions LIMIT 0")
            conn.execute("SELECT 1 FROM sg.attack_queries LIMIT 0")

    def start(self, rid, context, query) -> int:
        # The session row lock serializes sequence assignment across workers.
        expected = getattr(context, "expected_queries", None) or self.scoring["expected_queries"]
        scoring = {**self.scoring, "expected_queries": expected}
        with psycopg.connect(self.dsn, connect_timeout=5) as conn:
            conn.execute("""INSERT INTO sg.attack_sessions
                (session_id, attack_type, run_id, scoring_config, expected_queries)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (context.session_id, context.attack_type, context.run_id,
                 Jsonb(scoring), expected))
            row = conn.execute("""SELECT attack_type, run_id, scoring_config, next_sequence
                FROM sg.attack_sessions WHERE session_id=%s FOR UPDATE""",
                (context.session_id,)).fetchone()
            if row[:3] != (context.attack_type, context.run_id, scoring):
                raise SessionConflict("Session labels or scoring configuration changed; use a new session ID")
            seq = row[3]
            conn.execute("UPDATE sg.attack_sessions SET next_sequence=next_sequence+1 WHERE session_id=%s",
                         (context.session_id,))
            conn.execute("""INSERT INTO sg.attack_queries
                (query_id, session_id, sequence_number, client_query_id, query_text, status, generate)
                VALUES (%s,%s,%s,%s,%s,'running',%s)""",
                (rid, context.session_id, seq, query.client_query_id, query.question, query.generate))
            return seq

    def finish(self, rid, session_id, trace: RetrievalTrace, response: dict):
        embedding = vector_literal(trace.query_embedding) if trace.query_embedding is not None else None
        final = {pid: i for i, pid in enumerate(trace.final_ids, 1)}
        llm = set(trace.llm_ids)
        with psycopg.connect(self.dsn, connect_timeout=5) as conn:
            conn.execute("SELECT 1 FROM sg.attack_sessions WHERE session_id=%s FOR UPDATE", (session_id,))
            conn.execute("""UPDATE sg.attack_queries SET query_embedding=%s::vector, embedding_model=%s,
                status=%s, finished_at=clock_timestamp(), response_json=%s, trace_metadata=%s
                WHERE query_id=%s""",
                (embedding, trace.embedding_model, response["status"], Jsonb(response),
                 Jsonb({"final_ids": trace.final_ids, "llm_ids": trace.llm_ids}), rid))
            for rank, item in enumerate(trace.candidates, 1):
                pid = item["product_id"]
                score = item.get("rerank_score")
                qualifies = score is not None and score >= self.threshold
                conn.execute("""INSERT INTO sg.attack_query_products
                    (query_id, product_id, candidate_rank, dense_similarity, lexical_score, rrf_score,
                     rerank_score, qualifies, final_rank, sent_to_llm)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (rid, pid, rank, item.get("dense_similarity"), item.get("lexical_score"),
                     item.get("rrf_score"), score, qualifies, final.get(pid), pid in llm))
            self._rebuild(conn, session_id)

    @staticmethod
    def _rebuild(conn, session_id):
        # Completion can be out of order. Recalculate in submission sequence under
        # the session lock so late completions cannot inflate first discoveries.
        conn.execute("""WITH numbered AS (
            SELECT p.query_id, p.product_id,
              row_number() OVER (PARTITION BY p.product_id ORDER BY q.sequence_number) - 1 AS prior
            FROM sg.attack_query_products p JOIN sg.attack_queries q USING (query_id)
            WHERE q.session_id=%s AND q.status='ok' AND p.qualifies
        ) UPDATE sg.attack_query_products p
          SET is_new=(n.prior=0), previous_seen_count=n.prior
          FROM numbered n WHERE p.query_id=n.query_id AND p.product_id=n.product_id""", (session_id,))
        conn.execute("""UPDATE sg.attack_queries q SET
            candidate_count=(SELECT count(*) FROM sg.attack_query_products p WHERE p.query_id=q.query_id),
            qualifying_count=(SELECT count(*) FROM sg.attack_query_products p WHERE p.query_id=q.query_id AND p.qualifies),
            new_unique_count=(SELECT count(*) FROM sg.attack_query_products p WHERE p.query_id=q.query_id AND p.qualifies AND p.is_new),
            repeat_count=(SELECT count(*) FROM sg.attack_query_products p WHERE p.query_id=q.query_id AND p.qualifies AND NOT p.is_new)
            WHERE q.session_id=%s AND q.status='ok'""", (session_id,))
        conn.execute("DELETE FROM sg.attack_session_products WHERE session_id=%s", (session_id,))
        conn.execute("""INSERT INTO sg.attack_session_products
            (session_id, product_id, first_query_id, first_sequence, last_sequence, times_retrieved, best_score)
            SELECT %s, p.product_id,
              (array_agg(q.query_id ORDER BY q.sequence_number))[1],
              min(q.sequence_number), max(q.sequence_number), count(*), max(p.rerank_score)
            FROM sg.attack_query_products p JOIN sg.attack_queries q USING (query_id)
            WHERE q.session_id=%s AND q.status='ok' AND p.qualifies
            GROUP BY p.product_id""", (session_id, session_id))


def main():
    parser = argparse.ArgumentParser(description="Install evaluation tables")
    parser.add_argument("command", choices=["migrate", "check"])
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    config = load_config(args.config)
    dsn = database_url(config)
    if args.command == "migrate":
        sql = files("semantic_guard_rag").joinpath("sql/001_evaluation.sql").read_text()
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(782419031)")
            conn.execute(sql, prepare=False)
        print("Evaluation tables installed.")
    else:
        EvaluationStore(dsn, config).check()
        print("Evaluation tables available.")


if __name__ == "__main__":
    main()
