"""Model connection encryption and provider adapters (no network)."""

import contextlib
import json
import unittest
from unittest import mock

from agentone import config, model, model_gateway


class FakeLedger:
    def __init__(self):
        self.calls = []

    @contextlib.contextmanager
    def _tx(self):
        yield self

    def run(self, sql, **params):
        self.calls.append((sql, params))
        return []


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def read(self, limit=None):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, payload):
        self.payload = payload
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        return FakeResponse(self.payload)


class ConnectionEncryptionTests(unittest.TestCase):
    def setUp(self):
        from cryptography.fernet import Fernet
        self.key = Fernet.generate_key().decode()
        self.patch = mock.patch.object(config, "MODEL_KEK", self.key)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def test_create_encrypts_key_and_never_returns_it(self):
        ledger = FakeLedger()
        result = model_gateway.create(
            ledger, "u1", "my model", "anthropic",
            "https://model.example/v1", "claude-test", "sk-secret")
        self.assertTrue(result["has_key"])
        self.assertNotIn("api_key", result)
        sql, params = ledger.calls[-1]
        self.assertIn("INSERT INTO model_connections", sql)
        self.assertNotEqual(params["c"], "sk-secret")
        self.assertEqual(model_gateway._decrypt(params["c"]), "sk-secret")

    def test_missing_kek_refuses_to_store_a_key(self):
        with mock.patch.object(config, "MODEL_KEK", ""):
            with self.assertRaises(model_gateway.ModelGatewayError):
                model_gateway.create(
                    FakeLedger(), "u1", "m", "openai",
                    "https://model.example", "m", "sk-secret")

    def test_metadata_endpoint_is_rejected(self):
        with self.assertRaises(model_gateway.ModelGatewayError):
            model_gateway.create(
                FakeLedger(), "u1", "m", "openai",
                "http://169.254.169.254", "m", "sk-secret")


class ProviderAdapterTests(unittest.TestCase):
    def test_openai_response_is_normalized(self):
        payload = {"choices": [{"finish_reason": "tool_calls", "message": {
            "content": "checking",
            "tool_calls": [{"id": "call-1", "function": {
                "name": "code_run", "arguments": "{\"code\": \"print(1)\"}"}}]}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 7}}
        opener = FakeOpener(payload)
        connection = {"provider": "openai", "base_url": "https://m.example",
                      "model": "gpt-test", "api_key": "k"}
        with mock.patch.object(model, "_opener", return_value=opener):
            result = model.invoke([{"role": "user", "content": "hi"}],
                                  connection=connection)
        self.assertEqual(result["usage"],
                         {"input_tokens": 5, "output_tokens": 7})
        self.assertEqual(result["content"][0],
                         {"type": "text", "text": "checking"})
        self.assertEqual(result["content"][1]["name"], "code_run")
        self.assertTrue(opener.requests[0].full_url.endswith(
            "/v1/chat/completions"))

    def test_anthropic_response_is_normalized(self):
        payload = {"content": [{"type": "text", "text": "ok"}],
                   "usage": {"input_tokens": 2, "output_tokens": 3},
                   "stop_reason": "end_turn"}
        opener = FakeOpener(payload)
        connection = {"provider": "anthropic", "base_url": "https://m.example",
                      "model": "claude-test", "api_key": "k"}
        with mock.patch.object(model, "_opener", return_value=opener):
            result = model.invoke([{"role": "user", "content": "hi"}],
                                  connection=connection)
        self.assertEqual(result["model"], "claude-test")
        self.assertEqual(result["content"], [{"type": "text", "text": "ok"}])
        self.assertTrue(opener.requests[0].full_url.endswith("/v1/messages"))

    def test_http_error_becomes_model_error(self):
        class Boom:
            def open(self, request, timeout=None):
                raise model.urllib.error.HTTPError(
                    request.full_url, 401, "denied", {}, None)
        with mock.patch.object(model, "_opener", return_value=Boom()):
            with self.assertRaises(model.ModelError):
                model.invoke([{"role": "user", "content": "hi"}],
                             connection={"provider": "openai",
                                         "base_url": "https://m.example",
                                         "model": "m", "api_key": "k"})


if __name__ == "__main__":
    unittest.main()
