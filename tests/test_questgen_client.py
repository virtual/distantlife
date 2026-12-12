"""Tests for the structured Ollama client."""

from __future__ import annotations

import unittest

from questgen.client import LLMResponseError, OllamaClient


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200
        self.text = ""

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payload):
        self._payload = payload
        self.calls = []

    def request(self, method, url, timeout=None, **kwargs):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "timeout": timeout,
                **kwargs,
            }
        )
        return FakeResponse(self._payload)


class OllamaClientTestCase(unittest.TestCase):
    def test_generate_disables_thinking_for_structured_json(self):
        session = FakeSession({"message": {"content": '{"ok": true}'}})
        client = OllamaClient(session=session)

        result = client.generate(
            model="qwen3:8b",
            system="Return only JSON.",
            user="Return {ok: true}.",
            schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
        )

        self.assertEqual({"ok": True}, result)
        payload = session.calls[0]["json"]
        self.assertIs(False, payload["think"])
        self.assertEqual("qwen3:8b", payload["model"])
        self.assertIs(False, payload["stream"])

    def test_generate_reports_reasoning_without_content(self):
        session = FakeSession(
            {"message": {"content": "", "thinking": "internal reasoning"}}
        )
        client = OllamaClient(session=session)

        with self.assertRaises(LLMResponseError) as caught:
            client.generate(
                model="qwen3:8b",
                system="Return only JSON.",
                user="Return {ok: true}.",
            )

        self.assertIn("reasoning", str(caught.exception).lower())


if __name__ == "__main__":
    unittest.main()
