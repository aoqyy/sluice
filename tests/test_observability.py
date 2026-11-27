"""Focused tests for HTTP observability and readiness."""

import asyncio
import json
import logging
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from sluice.defaults import DEFAULT_CONFIG
from sluice.main import app
from sluice.observability import (
    AdmissionController,
    Observability,
    RequestIDMiddleware,
    _safe_method,
)


class ObservabilityTests(unittest.TestCase):
    def test_safe_method_allows_and_normalizes_only_standard_methods(self):
        methods = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
        for method in methods:
            with self.subTest(method=method):
                self.assertEqual(_safe_method(method.lower()), method)

        for method in ("CUSTOM", "GET;secret", "", None):
            with self.subTest(method=method):
                self.assertEqual(_safe_method(method), "OTHER")

    def test_request_id_metrics_and_structured_log_are_safe(self):
        secret = "QUERY_SECRET_DO_NOT_LOG"
        with patch("sluice.main.load_config", return_value=DEFAULT_CONFIG):
            with patch.dict(
                os.environ,
                {"GROQ_API_KEY": "test-key", "GOOGLE_API_KEY": "test-key"},
                clear=True,
            ):
                with self.assertLogs("sluice.observability", level=logging.INFO) as logs:
                    with TestClient(app) as client:
                        response = client.get(
                            f"/health?token={secret}",
                            headers={"X-Request-ID": "untrusted-header-value"},
                        )
                        metrics = client.get("/metrics")

        request_id = response.headers["X-Request-ID"]
        self.assertRegex(request_id, r"^[0-9a-f]{32}$")
        self.assertEqual(response.status_code, 200)
        self.assertIn('sluice_http_requests_total{method="GET",path="/health",status="200"} 1',
                      metrics.text)
        log_entry = json.loads(logs.records[0].getMessage())
        self.assertEqual(
            set(log_entry),
            {"event", "request_id", "method", "path", "status", "duration_ms"},
        )
        self.assertEqual(log_entry["request_id"], request_id)
        self.assertEqual(log_entry["path"], "/health")
        self.assertNotIn(secret, logs.output[0])
        self.assertNotIn("untrusted-header-value", logs.output[0])
        self.assertNotIn(secret, metrics.text)

    def test_ready_health_checks_config_and_key_presence_without_values(self):
        marker = "API_KEY_VALUE_MUST_NOT_LEAK"
        with patch("sluice.main.load_config", return_value=DEFAULT_CONFIG):
            with patch.dict(
                os.environ,
                {"GROQ_API_KEY": marker, "GOOGLE_API_KEY": marker},
                clear=True,
            ):
                with TestClient(app) as client:
                    response = client.get("/health/ready")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "ready",
                "checks": {"config": True, "provider_keys": True},
            },
        )
        self.assertNotIn(marker, response.text)

        with patch("sluice.main.load_config", return_value=DEFAULT_CONFIG):
            with patch.dict(os.environ, {}, clear=True):
                with TestClient(app) as client:
                    response = client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["provider_keys"], False)

    def test_ready_when_only_one_provider_has_a_nonblank_key(self):
        with patch("sluice.main.load_config", return_value=DEFAULT_CONFIG):
            with patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}, clear=True):
                with TestClient(app) as client:
                    response = client.get("/health/ready")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "ready",
                "checks": {"config": True, "provider_keys": True},
            },
        )

    def test_unknown_paths_are_normalized_in_logs_and_metrics(self):
        unknown_path = "/" + "unlisted/" * 40
        with patch("sluice.main.load_config", return_value=DEFAULT_CONFIG):
            with patch.dict(
                os.environ,
                {"GROQ_API_KEY": "test-key", "GOOGLE_API_KEY": "test-key"},
                clear=True,
            ):
                with self.assertLogs("sluice.observability", level=logging.INFO) as logs:
                    with TestClient(app) as client:
                        response = client.get(unknown_path)
                        metrics = client.get("/metrics")

        self.assertEqual(response.status_code, 404)
        self.assertIn(
            'sluice_http_requests_total{method="GET",path="/unknown",status="404"} 1',
            metrics.text,
        )
        log_entry = json.loads(logs.records[0].getMessage())
        self.assertEqual(log_entry["path"], "/unknown")
        self.assertNotIn(unknown_path, logs.output[0])

    def test_concurrency_limit_returns_503_and_releases_capacity(self):
        async def run_test():
            entered = asyncio.Event()
            release = asyncio.Event()

            class BlockingApp:
                state = SimpleNamespace(observability=Observability())

                async def __call__(self, scope, receive, send):
                    entered.set()
                    await release.wait()
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 200,
                            "headers": [],
                        }
                    )
                    await send(
                        {"type": "http.response.body", "body": b"ok", "more_body": False}
                    )

            target = BlockingApp()
            target.state.observability.admission.max_concurrent = 1
            middleware = RequestIDMiddleware(target)

            async def invoke():
                sent = []

                async def receive():
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def send(message):
                    sent.append(message)

                await middleware(
                    {
                        "type": "http",
                        "asgi": {"version": "3.0"},
                        "http_version": "1.1",
                        "method": "GET",
                        "scheme": "http",
                        "path": "/test",
                        "query_string": b"secret=not-logged",
                        "headers": [],
                        "server": ("test", 80),
                        "client": ("127.0.0.1", 1),
                    },
                    receive,
                    send,
                )
                return sent

            first = asyncio.create_task(invoke())
            await entered.wait()
            rejected = await invoke()
            self.assertEqual(rejected[0]["status"], 503)
            self.assertTrue(
                any(name == b"x-request-id" for name, _ in rejected[0]["headers"])
            )
            release.set()
            completed = await first
            self.assertEqual(completed[0]["status"], 200)
            self.assertEqual(await target.state.observability.admission.active(), 0)
            metrics = await target.state.observability.metrics.render()
            self.assertIn(
                'method="GET",path="/unknown",status="503"} 1',
                metrics,
            )
            self.assertIn(
                'method="GET",path="/unknown",status="200"} 1',
                metrics,
            )

        with self.assertLogs("sluice.observability", level=logging.INFO) as logs:
            asyncio.run(run_test())
        entries = [json.loads(record.getMessage()) for record in logs.records]
        self.assertEqual(sorted(entry["status"] for entry in entries), [200, 503])

    def test_token_bucket_can_reject_requests_when_enabled(self):
        async def run_test():
            limiter = AdmissionController(max_concurrent=3, requests_per_second=0.5)
            self.assertTrue(await limiter.try_acquire())
            self.assertFalse(await limiter.try_acquire())
            await limiter.release()

        asyncio.run(run_test())


if __name__ == "__main__":
    unittest.main()
