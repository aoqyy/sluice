"""Opt-in live integration checks for a running Sluice instance."""

import json
import os
import unittest
from urllib.parse import urlsplit

import httpx


SLUICE_LIVE_INTEGRATION = os.environ.get("SLUICE_LIVE_INTEGRATION")
_REQUIRED_ENV = (
    "SLUICE_LIVE_BASE_URL",
    "SLUICE_LIVE_API_KEY",
    "SLUICE_LIVE_MODEL",
)


def _configured_value(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise unittest.SkipTest(
            "missing required live integration environment variable(s): " + name
        )
    return value


def _base_url() -> str:
    value = _configured_value("SLUICE_LIVE_BASE_URL")
    try:
        parsed = urlsplit(value)
        parsed.port
        valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.netloc)
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and not any(character.isspace() for character in value)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(
            "SLUICE_LIVE_BASE_URL must be an http(s) URL without credentials, "
            "query, or fragment"
        )
    return value.rstrip("/")


@unittest.skipUnless(
    SLUICE_LIVE_INTEGRATION == "1",
    "set SLUICE_LIVE_INTEGRATION=1 to enable live integration checks",
)
class LiveIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        missing = [
            name for name in _REQUIRED_ENV if not os.environ.get(name, "").strip()
        ]
        if missing:
            raise unittest.SkipTest(
                "missing required live integration environment variable(s): "
                + ", ".join(missing)
            )
        _base_url()

    def _live_request(self, method: str, path: str, **kwargs) -> httpx.Response:
        url = f"{_base_url()}{path}"
        with httpx.Client(timeout=60.0) as client:
            return client.request(method, url, **kwargs)

    def test_live_health(self):
        response = self._live_request("GET", "/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json().get("status"), "ok")

    def test_live_models(self):
        response = self._live_request("GET", "/v1/models")
        self.assertEqual(response.status_code, 200)
        models = response.json()
        self.assertEqual(models.get("object"), "list")
        model = _configured_value("SLUICE_LIVE_MODEL")
        self.assertTrue(
            any(item.get("id") == model for item in models.get("data", []))
        )

    def test_live_chat_completion(self):
        response = self._live_request(
            "POST",
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {_configured_value('SLUICE_LIVE_API_KEY')}"
            },
            json={
                "model": _configured_value("SLUICE_LIVE_MODEL"),
                "messages": [
                    {"role": "user", "content": "Reply with the single word OK."}
                ],
                "stream": False,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.json(), dict)

    @unittest.skipUnless(
        os.environ.get("SLUICE_LIVE_RESPONSES") == "1",
        "set SLUICE_LIVE_RESPONSES=1 to enable the optional Responses API check",
    )
    def test_live_responses(self):
        response = self._live_request(
            "POST",
            "/v1/responses",
            headers={
                "Authorization": f"Bearer {_configured_value('SLUICE_LIVE_API_KEY')}"
            },
            json={
                "model": _configured_value("SLUICE_LIVE_MODEL"),
                "input": "Reply with the single word OK.",
                "stream": False,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.json(), dict)

    @unittest.skipUnless(
        os.environ.get("SLUICE_LIVE_RESPONSES") == "1"
        and os.environ.get("SLUICE_LIVE_STREAMING") == "1",
        "set SLUICE_LIVE_RESPONSES=1 and SLUICE_LIVE_STREAMING=1 "
        "to enable the optional streaming Responses API check",
    )
    def test_live_responses_streaming(self):
        def is_completed(data_lines):
            data = "\n".join(data_lines)
            if data == "[DONE]":
                return False
            try:
                event = json.loads(data)
            except json.JSONDecodeError:
                raise self.failureException("stream contained invalid JSON data") from None
            self.assertTrue(isinstance(event, dict), "stream event must be an object")
            return event.get("type") == "response.completed"

        with httpx.Client(timeout=60.0) as client:
            with client.stream(
                "POST",
                f"{_base_url()}/v1/responses",
                headers={
                    "Authorization": f"Bearer {_configured_value('SLUICE_LIVE_API_KEY')}"
                },
                json={
                    "model": _configured_value("SLUICE_LIVE_MODEL"),
                    "input": "Reply with the single word OK.",
                    "stream": True,
                },
            ) as response:
                self.assertEqual(response.status_code, 200)
                content_type = response.headers.get("content-type", "").split(";", 1)[0]
                self.assertTrue(
                    content_type.strip().lower() == "text/event-stream",
                    "response is not an event stream",
                )
                completed = False
                data_lines = []
                for line in response.iter_lines():
                    if not line:
                        if data_lines:
                            if is_completed(data_lines):
                                completed = True
                            data_lines = []
                    elif line == "data" or line.startswith("data:"):
                        value = line[5:] if line.startswith("data:") else ""
                        data_lines.append(value[1:] if value.startswith(" ") else value)
                if data_lines and is_completed(data_lines):
                    completed = True
                self.assertTrue(completed, "stream did not contain response.completed")
