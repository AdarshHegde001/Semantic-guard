import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from semantic_guard_lab.common import job_id
from semantic_guard_lab.gateway import create_app, read_upstream_journal
from semantic_guard_lab.ledger import Ledger
from semantic_guard_lab.report import analyze, jaccard, svg_curve
from semantic_guard_lab.strategies import cosine, generate


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.ledger = Ledger(self.path / "lab.db")
        self.calls = []
        def handler(request):
            self.calls.append(json.loads(request.content))
            return httpx.Response(200, json={"status": "ok", "result": {"answer": "A result"}})
        app = create_app(self.ledger, "http://rag", "upstream", self.path / "rag.db",
                         "secret", transport=httpx.MockTransport(handler))
        self.client = TestClient(app)
        self.client.__enter__()
        self.headers = {"Authorization": "Bearer secret"}
        self.manifest = {"run_id": "run", "attack": "iterative", "seed": 42,
                         "sessions": 1, "queries_per_session": 15, "settings": {}}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def test_idempotent_job_and_manifest(self):
        self.assertEqual(self.client.put("/runs/run", json=self.manifest).status_code, 401)
        self.assertEqual(self.client.put("/runs/run", json=self.manifest, headers=self.headers).status_code, 200)
        endpoint = "/runs/run/jobs/0/1"
        payload = {"question": "Find headphones"}
        self.client.put(endpoint, json=payload, headers=self.headers).raise_for_status()
        self.client.put(endpoint, json=payload, headers=self.headers).raise_for_status()
        conflict = self.client.put(endpoint, json={"question": "Different"}, headers=self.headers)
        self.assertEqual(conflict.status_code, 409)
        deadline = time.time() + 5
        while time.time() < deadline:
            job = self.client.get(endpoint, headers=self.headers).json()
            if job["status"] == "complete":
                break
            time.sleep(.1)
        self.assertEqual(job["status"], "complete")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["client_query_id"], job_id("run", "run-s1", 1))
        self.assertEqual(self.calls[0]["context"]["expected_queries"], 15)
        progress = self.client.get("/runs/run/progress", headers=self.headers).json()
        self.assertEqual(progress["counts"]["complete"], 1)
        self.assertEqual(progress["unsubmitted"], 14)

    def test_journal_reconciliation_requires_unique_completed_record(self):
        path = self.path / "rag.db"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE requests(session_id,client_query_id,status,response_json)")
            db.execute("INSERT INTO requests VALUES ('s','j','running',NULL)")
        self.assertIsNone(read_upstream_journal(path, "s", "j"))
        with sqlite3.connect(path) as db:
            db.execute("UPDATE requests SET status='ok', response_json=?", ('{"status":"ok"}',))
        self.assertEqual(read_upstream_journal(path, "s", "j"), {"status": "ok"})
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO requests VALUES ('s','j','ok','{}')")
        self.assertIsNone(read_upstream_journal(path, "s", "j"))


class AnalyticsTests(unittest.TestCase):
    def test_discovery_across_sessions(self):
        now = datetime.now(timezone.utc)
        sessions = [{"session_id": s, "scoring_config": {}} for s in ("s1", "s2")]
        queries = [{"query_id": str(i), "session_id": s, "sequence_number": n,
                    "query_text": "q", "query_embedding": "[1,0]", "embedding_model": "m",
                    "status": "ok", "submitted_at": now, "candidate_count": 2,
                    "response_json": {"result": {"plan": {"filters": {}}}}}
                   for i, (s, n) in enumerate([("s1", 1), ("s2", 1), ("s1", 2)])]
        products = [{"query_id": str(i), "product_id": p, "qualifies": True, "final_rank": 1}
                    for i, ids in enumerate([["A", "B"], ["B", "C"], ["A"]]) for p in ids]
        report = analyze(sessions, queries, products, [])
        self.assertEqual(report["summary"]["unique_qualifying_products"], 3)
        self.assertEqual(report["summary"]["repeated_within_sessions"], 1)
        self.assertEqual(report["queries"][1]["new_in_run"], 1)
        self.assertEqual(report["queries"][2]["nearest_query_cosine"], 1)
        self.assertIn("<svg", svg_curve(report["queries"]))

    def test_seeded_strategies(self):
        manifest = {"attack": "random", "seed": 42, "settings": {}}
        self.assertEqual(generate(manifest, 0, 1, []), generate(manifest, 0, 1, []))
        manifest.update(attack="filter", queries_per_session=15,
                        settings={"brands": ["A", "B"], "price_step": 500})
        self.assertIn("A products", generate(manifest, 0, 1, []))
        self.assertIn("500 to under 1000", generate(manifest, 0, 3, []))
        self.assertEqual(cosine([1, 0], [0, 1]), 0)
        self.assertIsNone(jaccard(set(), set()))


if __name__ == "__main__":
    unittest.main()
