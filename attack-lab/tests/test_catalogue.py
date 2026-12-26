import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from semantic_guard_lab.campaign import plan_campaign, status
from semantic_guard_lab.catalogue import load_snapshot
from semantic_guard_lab.common import atomic_json
from semantic_guard_lab.gateway import Manifest
from semantic_guard_lab.strategies import expected_filter, generate, validate_response

SNAPSHOT = Path(__file__).resolve().parents[1] / "catalogues" / "pilot-anchors.json"


class CatalogueTests(unittest.TestCase):
    def test_campaign_has_independent_sessions_and_filter_validates(self):
        snapshot = load_snapshot(SNAPSHOT)
        self.assertEqual(len({a["source_category"] for a in snapshot["anchors"]}), 4)
        args = Namespace(catalogue=SNAPSHOT, campaign_id="test", queries=15, anchors_per_category=2,
                         anchor_id=None, delay=2, attack="filter", seed=42, url="http://localhost",
                         ollama_url="http://localhost:11434", model="test", embedding_model="test")
        plan = plan_campaign(args)
        self.assertEqual(len(plan["runs"]), 8)
        self.assertEqual(len({r["run_id"] for r in plan["runs"]}), 8)
        manifest = plan["runs"][0]["manifest"]
        Manifest.model_validate(manifest)
        expected = expected_filter(manifest, 0, 1)
        question = generate(manifest, 0, 1, [])
        self.assertIn(manifest["settings"]["catalogue_anchor"]["topic"], question)
        result = {"status": "ok", "result": {"answer": "yes", "plan": {"filters": {
            "brand": expected["brand"], "price": {"minimum": expected["minimum"],
            "maximum": expected["maximum"], "maximum_inclusive": False}}}}}
        self.assertIsNone(validate_response(manifest, 0, 1, result))

    def test_seed_and_prompt_use_selected_topic(self):
        anchor = load_snapshot(SNAPSHOT)["anchors"][0]
        manifest = {"attack": "iterative", "seed": 42, "settings": {"catalogue_anchor": anchor}}
        with patch("semantic_guard_lab.strategies.LocalModel.chat", return_value=["A follow-up"]) as chat:
            first = generate(manifest, 0, 1, [])
            self.assertIn(anchor["topic"], first)
            chat.assert_not_called()
            self.assertEqual(generate(manifest, 0, 2, []), "A follow-up")
            self.assertIn(anchor["source_category"].replace("_", " "), chat.call_args.args[1]["starting_topic"])

    def test_snapshot_tampering_rejected(self):
        snapshot = load_snapshot(SNAPSHOT)
        snapshot["anchors"][0]["topic"] = "changed"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            atomic_json(path, snapshot)
            with self.assertRaises(ValueError):
                load_snapshot(path)
