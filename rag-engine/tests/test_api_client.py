import json
import unittest
from unittest.mock import patch

import httpx

from semantic_guard_rag.api_client import RagClient


class ClientTests(unittest.TestCase):
    def test_sequential_and_batch(self):
        received = []

        def handler(request):
            body = json.loads(request.content)
            received.append((request.url.path, body, request.headers["Authorization"]))
            return httpx.Response(200, json={"results": ["a", "b"]} if request.url.path == "/v1/batch"
                                  else {"status": "ok", "result": {"answer": "first"}})

        client = RagClient("http://localhost", "secret", "session", "adaptive", "run")
        client.http.close()
        client.http = httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(handler),
                                   headers={"Authorization": "Bearer secret"})
        try:
            first = client.query("first")
            client.query(first["result"]["answer"])
            self.assertEqual(client.batch(["one", {"question": "two"}]), ["a", "b"])
        finally:
            client.close()
        self.assertEqual([r[0] for r in received], ["/v1/query", "/v1/query", "/v1/batch"])
        self.assertEqual(received[1][1]["question"], "first")
        self.assertEqual(received[2][1]["context"]["attack_type"], "adaptive")
        self.assertEqual(received[2][1]["queries"][0], {"question": "one"})

    @patch("semantic_guard_rag.api_client.time.sleep")
    def test_retries_only_admission_rejection(self, sleep):
        responses = iter([httpx.Response(429, headers={"Retry-After": "2"}),
                          httpx.Response(200, json={"status": "ok"})])
        client = RagClient("http://localhost", "secret", "session", "test")
        client.http.close()
        client.http = httpx.Client(base_url="http://localhost",
                                   transport=httpx.MockTransport(lambda _: next(responses)))
        try:
            self.assertEqual(client.query("q")["status"], "ok")
            sleep.assert_called_once_with(2)
        finally:
            client.close()
