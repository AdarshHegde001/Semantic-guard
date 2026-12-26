import json
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from semantic_guard_lab.ledger import Ledger
from semantic_guard_lab.monitor import age_seconds, collect, journal_status, read_ledger, render


class MonitorTests(unittest.TestCase):
    def test_read_only_progress_and_stall_display(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ledger = Ledger(state / "lab.sqlite3")
            manifest = {"run_id": "pilot-a", "attack": "iterative", "sessions": 1,
                        "queries_per_session": 15, "settings": {}}
            ledger.register(manifest)
            for i in range(1, 7):
                job = ledger.enqueue("pilot-a", "pilot-a-s1", i, {"question": f"question {i}"})
                if i <= 5:
                    ledger.transition(job["job_id"], "queued", "complete", {"status": "ok"})
                else:
                    ledger.transition(job["job_id"], "queued", "running")
            with sqlite3.connect(state / "rag-journal.sqlite3") as db:
                db.execute("""CREATE TABLE requests(request_id,client_query_id,status,submitted_at,finished_at)""")
                db.execute("INSERT INTO requests VALUES (?,?,?,?,?)",
                           ("rid", job["job_id"], "running", "2026-01-01T00:00:00Z", None))
            args = Namespace(state=state, run_id=None, prefix="pilot-", show_queries=True,
                             no_db=True, logs=0, gateway_url="http://localhost", rag_url="http://localhost",
                             limit=3, stalled_after=1, config=None, env_file=None)
            with patch("semantic_guard_lab.monitor.health", return_value="HTTP 200"):
                snapshot = collect(args)
            output = render(snapshot, args)
            self.assertIn("complete 5/15", output)
            self.assertIn("running 1", output)
            self.assertIn("RAG=running", output)
            self.assertIn("question 6", output)
            self.assertEqual(len(read_ledger(state / "lab.sqlite3", prefix="pilot-")), 1)
            self.assertEqual(len(journal_status(state / "rag-journal.sqlite3", [job["job_id"]])), 1)
            self.assertIsNone(age_seconds("invalid"))

    def test_missing_database_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.sqlite3"
            with self.assertRaises(sqlite3.Error):
                read_ledger(path)
            self.assertFalse(path.exists())
