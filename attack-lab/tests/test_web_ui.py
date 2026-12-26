import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from semantic_guard_lab.gateway import create_app
from semantic_guard_lab.ledger import Ledger
from semantic_guard_lab.web_ui import create_ui, lan_url

SNAPSHOT = Path(__file__).resolve().parents[1] / "catalogues" / "pilot-anchors.json"
HEADERS = {"X-Guard-UI": "1"}


class DashboardTests(unittest.TestCase):
    def test_lan_addresses(self):
        self.assertEqual(lan_url("192.168.1.105", 8765), "http://192.168.1.105:8765")
        for value in ("8.8.8.8", "example.com", "169.254.1.1", "192.168.1.1/path"):
            with self.assertRaises(ValueError):
                lan_url(value, 8765)

    def test_plan_and_export_without_leaking_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = create_ui(SNAPSHOT, Path(tmp))
            with TestClient(app, base_url="http://127.0.0.1") as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertEqual(client.get("/static/app.js").status_code, 200)
                catalogue = client.get("/api/catalogue").json()
                anchor = catalogue["anchors"][0]["anchor_id"]
                connection = {"ip": "192.168.1.105", "port": 8765, "token": "secret"}
                self.assertEqual(client.post("/api/connect", json=connection).status_code, 403)
                fake = MagicMock()
                fake.__enter__.return_value = fake
                fake.get.return_value.status_code = 200
                with patch("semantic_guard_lab.web_ui.httpx.Client", return_value=fake):
                    result = client.post("/api/connect", json=connection, headers=HEADERS)
                self.assertEqual(result.status_code, 200)
                self.assertNotIn("secret", client.get("/api/connection").text)
                plan = {"campaign_id": "demo", "attack": "iterative", "anchor_ids": [anchor]}
                self.assertEqual(client.post("/api/campaigns", json=plan, headers=HEADERS).status_code, 200)
                details = client.get("/api/campaigns/demo").json()
                self.assertEqual(details["total"], 15)
                self.assertEqual(details["runs"][0]["anchor_id"], anchor)
                export = client.get("/api/campaigns/demo/export")
                self.assertEqual(export.status_code, 200)
                self.assertNotIn("secret", export.text)
                self.assertEqual(client.post("/api/campaigns", json=plan, headers=HEADERS).status_code, 409)

    def test_gateway_lan_restriction(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(Ledger(Path(tmp) / "lab.db"), "http://rag", "internal",
                             Path(tmp) / "rag.db", "secret", allowed_networks=["192.168.1.8/32"])
            with TestClient(app, client=("192.168.1.8", 1234)) as client:
                self.assertEqual(client.get("/auth/check", headers={"Authorization": "Bearer secret"}).status_code, 200)
                self.assertEqual(client.get("/auth/check").status_code, 401)
            with TestClient(app, client=("192.168.1.9", 1234)) as client:
                self.assertEqual(client.get("/health").status_code, 403)
