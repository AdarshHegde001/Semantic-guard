import os
import unittest
import uuid
from contextlib import contextmanager
from importlib.resources import files
from types import SimpleNamespace
from unittest.mock import patch

import psycopg

from semantic_guard_rag.config import database_url, load_config
from semantic_guard_rag.evaluation import EvaluationStore, RetrievalTrace, SessionConflict, scoring_config


class EvaluationConfigTests(unittest.TestCase):
    def test_candidate_limit_must_cover_served_results(self):
        config = load_config()
        config["evaluation"]["candidate_limit"] = 1
        with self.assertRaises(ValueError):
            scoring_config(config)


@unittest.skipUnless(os.environ.get("SEMANTIC_GUARD_RUN_DB_TESTS") == "1", "PostgreSQL integration test")
class EvaluationDatabaseTests(unittest.TestCase):
    def test_discovery_rebuild_in_submission_order(self):
        # A unique schema inside a transaction is always rolled back.
        config = load_config()
        dsn = database_url(config)
        schema = "sg_test_" + uuid.uuid4().hex
        with psycopg.connect(dsn, connect_timeout=5) as connection:
            try:
                sql = files("semantic_guard_rag").joinpath("sql/001_evaluation.sql").read_text()
                sql = sql.replace("CREATE SCHEMA IF NOT EXISTS sg;", f"CREATE SCHEMA {schema};")
                sql = sql.replace("CREATE EXTENSION IF NOT EXISTS vector;", "").replace("sg.", schema + ".")
                connection.execute(sql, prepare=False)

                class Proxy:
                    def execute(self, sql, *args, **kwargs):
                        return connection.execute(sql.replace("sg.", schema + "."), *args, **kwargs)

                @contextmanager
                def nested_connection(*args, **kwargs):
                    with connection.transaction():
                        yield Proxy()

                context = SimpleNamespace(session_id="test", attack_type="adaptive", run_id="run")
                query = SimpleNamespace(client_query_id=None, question="headphones", generate=True)
                ids = [str(uuid.uuid4()) for _ in range(3)]
                store = EvaluationStore(dsn, config)
                with patch("semantic_guard_rag.evaluation.psycopg.connect", nested_connection):
                    self.assertEqual([store.start(rid, context, query) for rid in ids], [1, 2, 3])
                    with self.assertRaises(SessionConflict):
                        store.start(str(uuid.uuid4()), SimpleNamespace(
                            session_id="test", attack_type="other", run_id="run"), query)

                    def finish(index, products):
                        trace = RetrievalTrace(query_embedding=[1.0] + [0.0] * 767,
                            embedding_model="test",
                            candidates=[{"product_id": p, "rerank_score": 1.0} for p in products],
                            final_ids=products, llm_ids=products[:1])
                        store.finish(ids[index], "test", trace, {"status": "ok", "result": {"answer": "yes"}})

                    finish(2, ["B", "C"])
                    finish(0, ["A", "B"])
                    finish(1, ["B", "D"])

                rows = connection.execute(f"""SELECT sequence_number, qualifying_count,
                    new_unique_count, repeat_count, query_embedding IS NOT NULL
                    FROM {schema}.attack_queries ORDER BY sequence_number""").fetchall()
                self.assertEqual(rows, [(1, 2, 2, 0, True), (2, 2, 1, 1, True), (3, 2, 1, 1, True)])
                products = connection.execute(f"""SELECT product_id, first_sequence, times_retrieved
                    FROM {schema}.attack_session_products ORDER BY product_id""").fetchall()
                self.assertEqual(products, [("A", 1, 1), ("B", 1, 3), ("C", 3, 1), ("D", 2, 1)])
            finally:
                connection.rollback()


if __name__ == "__main__":
    unittest.main()
