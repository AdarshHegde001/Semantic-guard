import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from semantic_guard_rag.config import load_config
from semantic_guard_rag.evaluation import EvaluationStore, SessionConflict


class ExpectedQueriesTests(unittest.TestCase):
    def test_session_budget_is_stored_and_checked(self):
        store = EvaluationStore("unused", load_config())
        scoring = {**store.scoring, "expected_queries": 10}
        context = SimpleNamespace(session_id="s", attack_type="iterative", run_id="r", expected_queries=10)
        query = SimpleNamespace(client_query_id="j", question="q", generate=True)
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = ("iterative", "r", scoring, 1)
        with patch("semantic_guard_rag.evaluation.psycopg.connect") as connect:
            connect.return_value.__enter__.return_value = conn
            self.assertEqual(store.start("id", context, query), 1)
            insert = conn.execute.call_args_list[0].args[1]
            self.assertEqual(insert[-1], 10)
            self.assertEqual(insert[-2].obj["expected_queries"], 10)
            context.expected_queries = 12
            with self.assertRaises(SessionConflict):
                store.start("id2", context, query)
