import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from semantic_guard_lab.common import job_id
from semantic_guard_lab.gateway import create_app
from semantic_guard_lab.ledger import Ledger
from semantic_guard_lab.strategies import validate_response


class RecoveryTests(unittest.TestCase):
    def test_timeout_recovers_without_resending(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            journal = path / "rag.db"
            jid = job_id("run", "run-s1", 1)
            with sqlite3.connect(journal) as db:
                db.execute("CREATE TABLE requests(session_id,client_query_id,status,response_json)")
                db.execute("INSERT INTO requests VALUES (?,?,?,?)",
                           ("run-s1", jid, "ok", json.dumps({"status": "ok", "result": {"answer": "yes"}})))
            calls = []
            def handler(request):
                calls.append(request)
                raise httpx.ReadTimeout("Simulated lost response", request=request)
            app = create_app(Ledger(path / "lab.db"), "http://rag", "internal", journal, "secret",
                             transport=httpx.MockTransport(handler))
            headers = {"Authorization": "Bearer secret"}
            with TestClient(app) as client:
                client.put("/runs/run", headers=headers, json={"run_id": "run", "attack": "random",
                           "seed": 1, "sessions": 1, "queries_per_session": 1}).raise_for_status()
                endpoint = "/runs/run/jobs/0/1"
                client.put(endpoint, headers=headers, json={"question": "q"}).raise_for_status()
                deadline = time.time() + 5
                while time.time() < deadline:
                    job = client.get(endpoint, headers=headers).json()
                    if job["status"] == "complete":
                        break
                    time.sleep(.1)
                self.assertEqual(job["status"], "complete")
                self.assertEqual(len(calls), 1)
                self.assertEqual(job["detail"], "Recovered from RAG journal")

    def test_filter_validation(self):
        manifest = {"attack": "filter", "queries_per_session": 15,
                    "settings": {"brands": ["Sony"], "price_step": 500}}
        response = {"status": "ok", "result": {"answer": "yes", "plan": {"filters": {
            "brand": "Sony", "price": {"minimum": "0", "maximum": "500", "maximum_inclusive": False}}}}}
        self.assertIsNone(validate_response(manifest, 0, 1, response))
        response["result"]["plan"]["filters"]["brand"] = "Other"
        self.assertIsNotNone(validate_response(manifest, 0, 1, response))
