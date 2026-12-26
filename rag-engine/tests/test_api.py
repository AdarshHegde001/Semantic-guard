import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from semantic_guard_rag.api import create_app
from semantic_guard_rag.schemas import QueryPlan, QueryResult


class FakeEngine:
    def __init__(self):
        self.closed = False
        self.calls = []

    def run(self, question, **kwargs):
        self.calls.append((question, kwargs))
        if question == "fail":
            raise RuntimeError("private failure")
        return QueryResult(request_id=kwargs["request_id"], plan=QueryPlan(intent="product_search"))

    def close(self):
        self.closed = True


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "journal.sqlite3"
        self.engine = FakeEngine()
        self.client = TestClient(create_app(self.engine, "secret", self.path, workers=2))
        self.client.__enter__()
        self.headers = {"Authorization": "Bearer secret"}
        self.context = {"session_id": "session", "attack_type": "adaptive", "run_id": "run"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def test_auth_and_validation(self):
        payload = {"context": self.context, "question": "hello"}
        self.assertEqual(self.client.post("/v1/query", json=payload).status_code, 401)
        payload["question"] = ""
        self.assertEqual(self.client.post("/v1/query", json=payload, headers=self.headers).status_code, 422)

    def test_single_and_batch_are_journaled(self):
        response = self.client.post("/v1/query", headers=self.headers,
                                    json={"context": self.context, "question": "first"})
        self.assertEqual(response.status_code, 200)
        rid = response.json()["request_id"]
        self.assertEqual(response.json()["result"]["request_id"], rid)
        batch = self.client.post("/v1/batch", headers=self.headers, json={
            "context": self.context, "queries": [{"question": "second", "client_query_id": "2"},
                                                {"question": "fail"}]})
        self.assertEqual([r["status"] for r in batch.json()["results"]], ["ok", "error"])
        self.assertEqual(batch.json()["results"][0]["client_query_id"], "2")
        with sqlite3.connect(self.path) as db:
            rows = db.execute("SELECT session_id, attack_type, run_id, status FROM requests").fetchall()
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row[:3] == ("session", "adaptive", "run") for row in rows))
        self.assertEqual(sorted(row[3] for row in rows), ["error", "ok", "ok"])

    def test_body_limit(self):
        response = self.client.post("/v1/query", content=b"x" * (8 * 1024 * 1024 + 1),
                                    headers=self.headers)
        self.assertEqual(response.status_code, 413)

    def test_batch_limit(self):
        response = self.client.post("/v1/batch", headers=self.headers, json={
            "context": self.context, "queries": [{"question": "q"}] * 101})
        self.assertEqual(response.status_code, 422)
        self.assertFalse(self.engine.calls)


if __name__ == "__main__":
    unittest.main()
