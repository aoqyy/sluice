"""Stage 1 configuration and metadata contract tests (stdlib unittest)."""

import json
import os
from pathlib import Path
import tempfile
import traceback
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi.testclient import TestClient

from sluice import __version__
from sluice.config import ConfigError, _validate_config, load_config
from sluice.defaults import DEFAULT_CONFIG
from sluice.main import STARTED, _log_missing_keys, app


def provider(**changes):
    values = {
        "name": '"alpha"',
        "base_url": '"https://api.example.test/v1"',
        "key_env": '"ALPHA_API_KEY"',
        "models": '["model-one", "model-two"]',
    }
    values.update(changes)
    return "[[providers]]\n" + "".join(
        f"{key} = {value}\n" for key, value in values.items()
    )


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "stage1-fixture.toml"

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")
        return self.path

    def assert_invalid(self, text, expected):
        self.write(text)
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn(expected, str(caught.exception))

    def test_multi_provider_metadata_and_health_through_lifespan(self):
        text = provider() + "\n" + provider(
            name='"beta"',
            base_url='"https://other.example.test/api"',
            key_env='"BETA_API_KEY"',
            models='["model-two", "model-three"]',
        )
        self.write(text)
        expected = {
            "object": "list",
            "data": [
                {"id": "model-one", "object": "model", "created": STARTED, "owned_by": "alpha"},
                {"id": "model-two", "object": "model", "created": STARTED, "owned_by": "alpha"},
                {"id": "model-two", "object": "model", "created": STARTED, "owned_by": "beta"},
                {"id": "model-three", "object": "model", "created": STARTED, "owned_by": "beta"},
            ],
        }
        # Neither provider's key is present; metadata does not need key values.
        with patch.dict(os.environ, {}, clear=True):
            with patch("sluice.main.load_config", side_effect=lambda: load_config(self.path)) as loader:
                with TestClient(app) as client:
                    loader.assert_called_once_with()
                    models = client.get("/v1/models")
                    health = client.get("/health")
                    self.assertEqual(models.status_code, 200)
                    self.assertEqual(models.json(), expected)
                    self.assertEqual(health.status_code, 200)
                    self.assertEqual(health.json(), {"status": "ok", "version": __version__})

    def test_example_config_loads_and_lists_its_models(self):
        example = Path(__file__).resolve().parents[1] / "config.example.toml"
        config = load_config(example)
        self.assertTrue(config["providers"])
        with patch("sluice.main.load_config", side_effect=lambda: load_config(example)):
            with TestClient(app) as client:
                response = client.get("/v1/models")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "object": "list",
            "data": [
                {"id": model, "object": "model", "created": STARTED, "owned_by": item["name"]}
                for item in config["providers"] for model in item["models"]
            ],
        })

    def test_missing_file_stops_lifespan_with_actionable_error(self):
        with patch("sluice.main.load_config", side_effect=lambda: load_config(self.path)):
            with self.assertRaises(ConfigError) as caught:
                with TestClient(app):
                    self.fail("startup should not succeed")
        self.assertIn("missing", str(caught.exception))
        self.assertIn("config.example.toml", str(caught.exception))

    def test_malformed_toml_error_does_not_expose_parse_data(self):
        marker = "FAKE_PARSE_DATA_DO_NOT_LEAK"
        text = '[[providers]]\nname = "' + marker + '\n'
        self.write(text)
        with patch("sluice.main.load_config", side_effect=lambda: load_config(self.path)):
            with self.assertRaises(ConfigError) as caught:
                with TestClient(app):
                    self.fail("startup should not succeed")
        message = str(caught.exception)
        formatted = "".join(traceback.format_exception(caught.exception))
        self.assertIn("TOML", message)
        self.assertIn("syntax", message)
        self.assertNotIn(marker, message)
        self.assertNotIn(marker, formatted)

    def test_invalid_provider_stops_lifespan(self):
        self.write(provider(models="[]"))
        with patch("sluice.main.load_config", side_effect=lambda: load_config(self.path)):
            with self.assertRaises(ConfigError) as caught:
                with TestClient(app):
                    self.fail("startup should not succeed")
        self.assertIn("models", str(caught.exception))
        self.assertIn("non-empty list", str(caught.exception))

    def test_invalid_utf8_is_actionable(self):
        self.path.write_bytes(b"\xff")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("UTF-8", str(caught.exception))

    def test_invalid_top_level_shapes(self):
        for value in (None, [], "providers", 42, True):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ConfigError, "providers list"):
                    _validate_config(value)
        for text in ("", "providers = []\n", 'providers = "not-a-list"\n',
                     "providers = 42\n", "[providers]\nname = 'alpha'\n"):
            with self.subTest(text=text):
                self.assert_invalid(text, "providers list")

    def test_invalid_provider_shapes_and_unknown_fields(self):
        cases = [
            ("providers = [1]\n", "must be a table"),
            ('providers = ["alpha"]\n', "must be a table"),
            ("providers = [true]\n", "must be a table"),
            ('unexpected = "value"\n' + provider(), "Unsupported field in top-level"),
            (provider(extra='"value"'), "Unsupported field in provider 1"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assert_invalid(text, expected)

    def test_each_required_provider_field_is_checked(self):
        for field in ("name", "base_url", "key_env", "models"):
            with self.subTest(field=field):
                lines = provider().splitlines()
                text = "\n".join(line for line in lines if not line.startswith(field + " =")) + "\n"
                self.assert_invalid(text, f"missing required field {field}")

    def test_wrong_types_and_empty_values(self):
        cases = [
            ("name", '""', "name"),
            ("name", '"   "', "name"),
            ("name", "12", "name"),
            ("base_url", '""', "base_url"),
            ("base_url", "false", "base_url"),
            ("key_env", "42", "key_env"),
            ("models", "[]", "models"),
            ("models", '"model-one"', "models"),
            ("models", "false", "models"),
            ("models", '[""]', "model IDs"),
            ("models", '["  "]', "model IDs"),
            ("models", "[1]", "model IDs"),
        ]
        for field, value, expected in cases:
            with self.subTest(field=field, value=value):
                self.assert_invalid(provider(**{field: value}), expected)

    def test_duplicate_provider_names_and_model_ids(self):
        cases = [
            (provider() + provider(models='["different"]'), "Provider names must be unique"),
            (provider(models='["duplicate", "duplicate"]'), "duplicate model IDs"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assert_invalid(text, expected)

    def test_environment_variable_names(self):
        for value in ('""', '"1KEY"', '"BAD-NAME"', '"BAD NAME"', '"NAME=VALUE"',
                      '"éKEY"'):
            with self.subTest(value=value):
                self.assert_invalid(provider(key_env=value), "environment variable name")
        for value in ('"_KEY"', '"key_123"'):
            with self.subTest(value=value):
                self.write(provider(key_env=value))
                self.assertEqual(load_config(self.path)["providers"][0]["key_env"], value[1:-1])

    def test_key_env_lists_are_validated_and_preserved(self):
        valid = '["PRIMARY_KEY", "_SECONDARY2"]'
        self.write(provider(key_env=valid))
        self.assertEqual(
            load_config(self.path)["providers"][0]["key_env"],
            ["PRIMARY_KEY", "_SECONDARY2"],
        )

        invalid_values = (
            "[]",
            '["PRIMARY_KEY", "PRIMARY_KEY"]',
            '["PRIMARY_KEY", "BAD-NAME"]',
            '["PRIMARY_KEY", ""]',
            '["PRIMARY_KEY", 42]',
            "[false]",
        )
        for value in invalid_values:
            with self.subTest(value=value):
                self.assert_invalid(provider(key_env=value), "key_env")

    def test_invalid_base_urls(self):
        cases = [
            ('"http://api.example.test/v1"', "HTTP"),
            ('"http://localhost.example.test/v1"', "HTTP"),
            ('"http://192.168.1.1/v1"', "HTTP"),
            ('"https://user:FAKE_PASSWORD_MARKER@api.example.test/v1"', "base_url"),
            ('"https://user@api.example.test/v1"', "base_url"),
            ('"https://api.example.test/v1?key=FAKE_QUERY_MARKER"', "base_url"),
            ('"https://api.example.test/v1?"', "base_url"),
            ('"https://api.example.test/v1#FAKE_FRAGMENT_MARKER"', "base_url"),
            ('"https://api.example.test/v1#"', "base_url"),
            ('"ftp://api.example.test/v1"', "base_url"),
            ('"https://api.example.test:bad/v1"', "base_url"),
            ('"not a URL"', "base_url"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assert_invalid(provider(base_url=value), expected)

    def test_local_loopback_http_is_allowed(self):
        for url in ("http://localhost:8000/v1", "http://LOCALHOST./v1",
                    "http://127.0.0.1:8000/v1", "http://127.2.3.4/v1",
                    "http://[::1]:8000/v1"):
            with self.subTest(url=url):
                self.write(provider(base_url=f'"{url}"'))
                self.assertEqual(load_config(self.path)["providers"][0]["base_url"], url)

    def test_validation_errors_do_not_leak_fake_key_values(self):
        cases = [
            (provider(key_env='"FAKE-KEY-VALUE-MARKER"'), "key_env", "FAKE-KEY-VALUE-MARKER"),
            (provider(base_url='"https://user:FAKE_PASSWORD_MARKER@api.example.test/v1"'),
             "credentials", "FAKE_PASSWORD_MARKER"),
            (provider(base_url='"https://api.example.test/v1?key=FAKE_QUERY_MARKER"'),
             "query", "FAKE_QUERY_MARKER"),
            (provider(secret='"FAKE_UNKNOWN_VALUE_MARKER"'), "Unsupported field", "FAKE_UNKNOWN_VALUE_MARKER"),
            (provider(FAKE_UNKNOWN_FIELD_MARKER='"value"'), "Unsupported field", "FAKE_UNKNOWN_FIELD_MARKER"),
        ]
        for text, expected, marker in cases:
            with self.subTest(marker=marker):
                self.write(text)
                with self.assertRaises(ConfigError) as caught:
                    load_config(self.path)
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn(marker, str(caught.exception))
                self.assertNotIn(marker, "".join(traceback.format_exception(caught.exception)))

    def test_large_model_list_remains_complete_and_ordered(self):
        model_ids = [f"model-{i}" for i in range(2000)]
        text = provider(models="[" + ", ".join(f'"{item}"' for item in model_ids) + "]")
        self.write(text)
        with patch("sluice.main.load_config", side_effect=lambda: load_config(self.path)):
            with TestClient(app) as client:
                response = client.get("/v1/models")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "object": "list",
            "data": [
                {"id": item, "object": "model", "created": STARTED, "owned_by": "alpha"}
                for item in model_ids
            ],
        })


class ChatCompletionTests(unittest.TestCase):
    def post_candidates(self, providers, outcomes, keys, endpoint="/v1/chat/completions"):
        config = {"providers": providers}
        with patch("sluice.main.load_config", return_value=config):
            with patch.dict(os.environ, keys, clear=True):
                with patch("sluice.main.httpx.AsyncClient") as async_client:
                    client = async_client.return_value.__aenter__.return_value
                    client.post = AsyncMock(side_effect=outcomes)
                    with TestClient(app) as test_client:
                        response = test_client.post(
                            endpoint,
                            json={"model": "shared-model", "messages": []},
                        )
        return response, client

    @staticmethod
    def provider_candidate(name, key_env):
        return {
            "name": name,
            "base_url": f"https://{name}.example.test/v1",
            "key_env": key_env,
            "models": ["shared-model"],
        }

    @staticmethod
    def upstream_response(status_code, body):
        response = Mock()
        response.status_code = status_code
        response.json.return_value = body
        return response

    @staticmethod
    def upstream_stream(status_code, chunks=(), body=None, headers=None, events=None):
        events = events if events is not None else []

        class Response:
            def __init__(self):
                self.status_code = status_code
                self.headers = headers or {}

            async def aread(self):
                return b"".join(chunks)

            def json(self):
                return body

            def aiter_bytes(self):
                async def iterate():
                    for chunk in chunks:
                        events.append("first_chunk" if not events else "next_chunk")
                        yield chunk
                return iterate()

        class Context:
            async def __aenter__(self):
                return Response()

            async def __aexit__(self, *_):
                events.append("closed")

        return Context()

    def post_stream_candidates(
        self, providers, outcomes, keys, payload=None, endpoint="/v1/chat/completions"
    ):
        config = {"providers": providers}
        payload = payload or {"model": "shared-model", "messages": [], "stream": True}
        with patch("sluice.main.load_config", return_value=config):
            with patch.dict(os.environ, keys, clear=True):
                with patch("sluice.main.httpx.AsyncClient") as async_client:
                    client = async_client.return_value
                    client.stream = Mock(side_effect=outcomes)
                    with TestClient(app) as test_client:
                        response = test_client.post(
                            endpoint, json=payload
                        )
        return response, async_client, client

    def post(self, payload, *, api_key="FAKE_API_KEY", upstream_status=200,
             upstream_body=None, transport_error=None, upstream_json_error=None,
             base_url=None, endpoint="/v1/chat/completions"):
        provider_config = {
            "name": "alpha",
            "base_url": base_url or "https://api.example.test/v1///",
            "key_env": "ALPHA_API_KEY",
            "models": ["model-one"],
        }
        config = {"providers": [provider_config]}
        with patch("sluice.main.load_config", return_value=config):
            with patch.dict(
                os.environ,
                {} if api_key is None else {"ALPHA_API_KEY": api_key},
                clear=True,
            ):
                with patch("sluice.main.httpx.AsyncClient") as async_client:
                    client = async_client.return_value.__aenter__.return_value
                    client.post = AsyncMock()
                    if transport_error is not None:
                        client.post.side_effect = transport_error
                    else:
                        upstream_response = Mock()
                        upstream_response.status_code = upstream_status
                        upstream_response.json.return_value = (
                            {"id": "chatcmpl-test"}
                            if upstream_body is None
                            else upstream_body
                        )
                        if upstream_json_error is not None:
                            upstream_response.json.side_effect = upstream_json_error
                        client.post.return_value = upstream_response
                    with TestClient(app) as test_client:
                        response = test_client.post(endpoint, json=payload)
        return response, async_client, client

    def assert_error(self, response, status_code, code):
        self.assertEqual(response.status_code, status_code)
        self.assertEqual(response.json()["error"]["code"], code)
        self.assertIsNone(response.json()["error"]["param"])

    def test_forwards_request_to_configured_provider(self):
        payload = {
            "model": "model-one",
            "messages": [{"role": "user", "content": "Hello"}],
            "temperature": 0.25,
        }
        response, async_client, client = self.post(
            payload, upstream_body={"id": "upstream-result"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "upstream-result"})
        async_client.assert_called_once_with(timeout=60)
        client.post.assert_awaited_once_with(
            "https://api.example.test/v1/chat/completions",
            headers={"Authorization": "Bearer FAKE_API_KEY"},
            json=payload,
        )

    def test_unknown_model_returns_openai_error(self):
        response, async_client, _ = self.post({"model": "unknown"})
        self.assert_error(response, 404, "model_not_found")
        async_client.assert_not_called()

    def test_missing_or_blank_key_returns_openai_error(self):
        for key in (None, " \t "):
            with self.subTest(key=key):
                response, async_client, _ = self.post(
                    {"model": "model-one"}, api_key=key
                )
                self.assert_error(response, 503, "missing_api_key")
                async_client.assert_not_called()

    def test_provider_status_and_json_body_are_passed_through(self):
        body = {"error": {"message": "rate limited"}}
        response, _, _ = self.post(
            {"model": "model-one"}, upstream_status=429, upstream_body=body
        )
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json(), body)

    def test_transport_failure_returns_openai_error(self):
        response, _, client = self.post(
            {"model": "model-one"},
            transport_error=httpx.ConnectError("connection failed"),
        )
        self.assert_error(response, 502, "upstream_error")
        client.post.assert_awaited_once()

    def test_rate_limit_falls_back_to_next_configured_provider(self):
        providers = [
            self.provider_candidate("alpha", "ALPHA_API_KEY"),
            self.provider_candidate("beta", "BETA_API_KEY"),
        ]
        response, client = self.post_candidates(
            providers,
            [
                self.upstream_response(429, {"error": {"message": "limited"}}),
                self.upstream_response(200, {"id": "second-provider"}),
            ],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "second-provider"})
        self.assertEqual(client.post.await_count, 2)
        self.assertEqual(
            [
                call.kwargs["headers"]["Authorization"]
                for call in client.post.await_args_list
            ],
            ["Bearer alpha-key", "Bearer beta-key"],
        )

    def test_candidate_without_key_is_skipped(self):
        providers = [
            self.provider_candidate("alpha", "ALPHA_API_KEY"),
            self.provider_candidate("beta", "BETA_API_KEY"),
        ]
        response, client = self.post_candidates(
            providers,
            [self.upstream_response(200, {"id": "beta"})],
            {"BETA_API_KEY": "beta-key"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "beta"})
        client.post.assert_awaited_once_with(
            "https://beta.example.test/v1/chat/completions",
            headers={"Authorization": "Bearer beta-key"},
            json={"model": "shared-model", "messages": []},
        )

    def test_permanent_401_is_returned_without_fallback(self):
        providers = [
            self.provider_candidate("alpha", "ALPHA_API_KEY"),
            self.provider_candidate("beta", "BETA_API_KEY"),
        ]
        body = {"error": {"message": "unauthorized"}}
        response, client = self.post_candidates(
            providers,
            [self.upstream_response(401, body)],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), body)
        client.post.assert_awaited_once()

    def test_last_transient_response_is_passed_through(self):
        providers = [
            self.provider_candidate("alpha", "ALPHA_API_KEY"),
            self.provider_candidate("beta", "BETA_API_KEY"),
        ]
        body = {"error": {"message": "temporarily unavailable"}}
        response, client = self.post_candidates(
            providers,
            [
                self.upstream_response(429, {"error": {"message": "limited"}}),
                self.upstream_response(503, body),
            ],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), body)
        self.assertEqual(client.post.await_count, 2)

    def test_all_transport_failures_return_upstream_error(self):
        providers = [
            self.provider_candidate("alpha", "ALPHA_API_KEY"),
            self.provider_candidate("beta", "BETA_API_KEY"),
        ]
        response, client = self.post_candidates(
            providers,
            [
                httpx.ConnectError("first connection failed"),
                httpx.ConnectError("second connection failed"),
            ],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
        )
        self.assert_error(response, 502, "upstream_error")
        self.assertEqual(client.post.await_count, 2)

    def test_transient_response_then_transport_failure_returns_upstream_error(self):
        providers = [
            self.provider_candidate("alpha", "ALPHA_API_KEY"),
            self.provider_candidate("beta", "BETA_API_KEY"),
        ]
        response, client = self.post_candidates(
            providers,
            [
                self.upstream_response(429, {"error": {"message": "limited"}}),
                httpx.ConnectError("second connection failed"),
            ],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
        )
        self.assert_error(response, 502, "upstream_error")
        self.assertEqual(client.post.await_count, 2)

    def test_invalid_upstream_json_returns_openai_error(self):
        response, _, _ = self.post(
            {"model": "model-one"},
            upstream_json_error=json.JSONDecodeError("bad", "not json", 0),
        )
        self.assert_error(response, 502, "upstream_error")

    def test_streaming_passes_through_sse_bytes_and_safe_headers(self):
        events = []
        context = self.upstream_stream(
            200,
            [b"data: one\n\n", b"data: [DONE]\n\n"],
            headers={
                "content-type": "text/event-stream",
                "cache-control": "no-cache",
                "x-request-id": "upstream-id",
                "connection": "x-private",
                "x-private": "do-not-copy",
                "content-length": "123",
            },
            events=events,
        )
        response, _, client = self.post_stream_candidates(
            [self.provider_candidate("alpha", "ALPHA_API_KEY")],
            [context],
            {"ALPHA_API_KEY": "alpha-key"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"data: one\n\ndata: [DONE]\n\n")
        self.assertEqual(response.headers["content-type"], "text/event-stream")
        self.assertEqual(response.headers["cache-control"], "no-cache")
        self.assertEqual(response.headers["x-request-id"], "upstream-id")
        self.assertNotIn("x-private", response.headers)
        self.assertNotIn("content-length", response.headers)
        client.stream.assert_called_once_with(
            "POST",
            "https://alpha.example.test/v1/chat/completions",
            headers={"Authorization": "Bearer alpha-key"},
            json={"model": "shared-model", "messages": [], "stream": True},
        )
        self.assertEqual(events.count("closed"), 1)

    def test_stream_retries_429_before_first_chunk(self):
        response, _, client = self.post_stream_candidates(
            [
                self.provider_candidate("alpha", "ALPHA_API_KEY"),
                self.provider_candidate("beta", "BETA_API_KEY"),
            ],
            [
                self.upstream_stream(
                    429, body={"error": {"message": "limited"}}
                ),
                self.upstream_stream(200, [b"data: second\n\n"]),
            ],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"data: second\n\n")
        self.assertEqual(client.stream.call_count, 2)

    def test_stream_permanent_401_does_not_fallback(self):
        body = {"error": {"message": "unauthorized"}}
        response, _, client = self.post_stream_candidates(
            [
                self.provider_candidate("alpha", "ALPHA_API_KEY"),
                self.provider_candidate("beta", "BETA_API_KEY"),
            ],
            [self.upstream_stream(401, body=body)],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), body)
        self.assertEqual(client.stream.call_count, 1)

    def test_stream_reads_first_chunk_before_returning_response(self):
        events = []
        context = self.upstream_stream(200, [b"first"], events=events)
        from fastapi.responses import StreamingResponse as FastAPIStreamingResponse

        def checked_response(*args, **kwargs):
            self.assertIn("first_chunk", events)
            return FastAPIStreamingResponse(*args, **kwargs)

        with patch("sluice.main.StreamingResponse", side_effect=checked_response):
            response, _, _ = self.post_stream_candidates(
                [self.provider_candidate("alpha", "ALPHA_API_KEY")],
                [context],
                {"ALPHA_API_KEY": "alpha-key"},
            )
        self.assertEqual(response.content, b"first")

    def test_stream_missing_key_returns_503_without_client(self):
        response, async_client, _ = self.post(
            {"model": "model-one", "stream": True}, api_key=None
        )
        self.assert_error(response, 503, "missing_api_key")
        async_client.assert_not_called()

    def test_responses_forwards_request_to_responses_url_with_auth(self):
        payload = {"model": "model-one", "input": "Hello"}
        response, async_client, client = self.post(
            payload,
            upstream_body={"id": "response-test"},
            endpoint="/v1/responses",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "response-test"})
        async_client.assert_called_once_with(timeout=60)
        client.post.assert_awaited_once_with(
            "https://api.example.test/v1/responses",
            headers={"Authorization": "Bearer FAKE_API_KEY"},
            json=payload,
        )

    def test_responses_stream_passes_through_bytes_status_and_safe_headers(self):
        events = []
        context = self.upstream_stream(
            206,
            [b"data: response\n\n", b"data: [DONE]\n\n"],
            headers={
                "content-type": "text/event-stream",
                "cache-control": "no-cache",
                "x-request-id": "upstream-id",
                "connection": "x-private",
                "x-private": "do-not-copy",
                "content-length": "123",
            },
            events=events,
        )
        payload = {"model": "shared-model", "input": "Hello", "stream": True}
        response, _, client = self.post_stream_candidates(
            [self.provider_candidate("alpha", "ALPHA_API_KEY")],
            [context],
            {"ALPHA_API_KEY": "alpha-key"},
            payload=payload,
            endpoint="/v1/responses",
        )
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, b"data: response\n\ndata: [DONE]\n\n")
        self.assertEqual(response.headers["content-type"], "text/event-stream")
        self.assertEqual(response.headers["cache-control"], "no-cache")
        self.assertEqual(response.headers["x-request-id"], "upstream-id")
        self.assertNotIn("x-private", response.headers)
        self.assertNotIn("content-length", response.headers)
        client.stream.assert_called_once_with(
            "POST",
            "https://alpha.example.test/v1/responses",
            headers={"Authorization": "Bearer alpha-key"},
            json=payload,
        )
        self.assertEqual(events.count("closed"), 1)

    def test_responses_stream_retries_429_before_first_byte(self):
        response, _, client = self.post_stream_candidates(
            [
                self.provider_candidate("alpha", "ALPHA_API_KEY"),
                self.provider_candidate("beta", "BETA_API_KEY"),
            ],
            [
                self.upstream_stream(
                    429, body={"error": {"message": "limited"}}
                ),
                self.upstream_stream(200, [b"data: second\n\n"]),
            ],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
            endpoint="/v1/responses",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"data: second\n\n")
        self.assertEqual(client.stream.call_count, 2)

    def test_responses_retries_429_with_second_provider(self):
        providers = [
            self.provider_candidate("alpha", "ALPHA_API_KEY"),
            self.provider_candidate("beta", "BETA_API_KEY"),
        ]
        response, client = self.post_candidates(
            providers,
            [
                self.upstream_response(429, {"error": {"message": "limited"}}),
                self.upstream_response(200, {"id": "second-provider"}),
            ],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
            endpoint="/v1/responses",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "second-provider"})
        self.assertEqual(client.post.await_count, 2)
        self.assertEqual(
            [call.kwargs["headers"]["Authorization"] for call in client.post.await_args_list],
            ["Bearer alpha-key", "Bearer beta-key"],
        )

    def test_responses_permanent_401_does_not_fallback(self):
        providers = [
            self.provider_candidate("alpha", "ALPHA_API_KEY"),
            self.provider_candidate("beta", "BETA_API_KEY"),
        ]
        body = {"error": {"message": "unauthorized"}}
        response, client = self.post_candidates(
            providers,
            [self.upstream_response(401, body)],
            {"ALPHA_API_KEY": "alpha-key", "BETA_API_KEY": "beta-key"},
            endpoint="/v1/responses",
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), body)
        client.post.assert_awaited_once()

    def test_responses_unknown_model_returns_openai_error(self):
        response, async_client, _ = self.post(
            {"model": "unknown"}, endpoint="/v1/responses"
        )
        self.assert_error(response, 404, "model_not_found")
        async_client.assert_not_called()

    def test_responses_missing_key_returns_openai_error(self):
        response, async_client, _ = self.post(
            {"model": "model-one"}, api_key=None, endpoint="/v1/responses"
        )
        self.assert_error(response, 503, "missing_api_key")
        async_client.assert_not_called()

    def test_responses_invalid_upstream_json_returns_502(self):
        response, _, _ = self.post(
            {"model": "model-one"},
            upstream_json_error=json.JSONDecodeError("bad", "not json", 0),
            endpoint="/v1/responses",
        )
        self.assert_error(response, 502, "upstream_error")


class ZeroConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.path = self.directory / "config.toml"
        self.cwd = patch("sluice.config.Path.cwd", return_value=self.directory)
        self.cwd.start()
        self.addCleanup(self.cwd.stop)

    def test_absent_default_validates_logs_and_returns_independent_copy(self):
        with patch("sluice.config._validate_config", wraps=_validate_config) as validate:
            with self.assertLogs("sluice.config", level="INFO") as logs:
                config = load_config()
        self.assertEqual(config, DEFAULT_CONFIG)
        validate.assert_called_once_with(config)
        self.assertIn("defaults", " ".join(logs.output).lower())
        self.assertIn("config.toml", " ".join(logs.output))
        config["providers"][0]["models"].append("test-only-mutation")
        self.assertNotEqual(config, DEFAULT_CONFIG)
        with self.assertLogs("sluice.config", level="INFO"):
            self.assertEqual(load_config(), DEFAULT_CONFIG)

    def test_invalid_packaged_defaults_are_not_silently_accepted(self):
        with patch("sluice.config.DEFAULT_CONFIG", {"providers": []}):
            with self.assertNoLogs("sluice.config", level="INFO"):
                with self.assertRaises(ConfigError):
                    load_config()

    def test_explicit_missing_path_does_not_use_defaults(self):
        with self.assertNoLogs("sluice.config", level="INFO"):
            with self.assertRaises(ConfigError) as caught:
                load_config(self.directory / "missing-custom.toml")
        self.assertIn("missing", str(caught.exception).lower())

    def test_existing_custom_config_replaces_defaults_for_both_path_modes(self):
        self.path.write_text(provider(), encoding="utf-8")
        expected = {"providers": [{
            "name": "alpha",
            "base_url": "https://api.example.test/v1",
            "key_env": "ALPHA_API_KEY",
            "models": ["model-one", "model-two"],
        }]}
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                with self.assertNoLogs("sluice.config", level="INFO"):
                    self.assertEqual(load_config(self.path if explicit else None), expected)

    def test_existing_bad_configs_never_fall_back(self):
        cases = (
            ('[[providers]]\nname = "FAKE_PARSE_MARKER\n', "TOML"),
            (provider(models="[]"), "models"),
            ("", "providers"),
        )
        for text, expected in cases:
            self.path.write_text(text, encoding="utf-8")
            for explicit in (False, True):
                with self.subTest(expected=expected, explicit=explicit):
                    with self.assertNoLogs("sluice.config", level="INFO"):
                        with self.assertRaises(ConfigError) as caught:
                            load_config(self.path if explicit else None)
                    self.assertIn(expected, str(caught.exception))
                    self.assertNotIn("FAKE_PARSE_MARKER", "".join(
                        traceback.format_exception(caught.exception)
                    ))

    def test_unreadable_existing_config_never_falls_back(self):
        self.path.write_text(provider(), encoding="utf-8")
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                with patch("pathlib.Path.open", side_effect=PermissionError("FAKE_IO_MARKER")):
                    with self.assertNoLogs("sluice.config", level="INFO"):
                        with self.assertRaises(ConfigError) as caught:
                            load_config(self.path if explicit else None)
                self.assertIn("read", str(caught.exception).lower())
                self.assertNotIn("FAKE_IO_MARKER", "".join(
                    traceback.format_exception(caught.exception)
                ))

    def test_dangling_symlink_never_falls_back(self):
        try:
            self.path.symlink_to(self.directory / "nonexistent-target.toml")
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Creating a symlink is unavailable: {type(exc).__name__}")
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                with self.assertNoLogs("sluice.config", level="INFO"):
                    with self.assertRaises(ConfigError) as caught:
                        load_config(self.path if explicit else None)
                self.assertIn("read", str(caught.exception).lower())

    def test_dangling_symlink_failure_when_symlink_creation_unavailable(self):
        # Simulate the OS result of opening a dangling symlink, including lexists.
        with patch("pathlib.Path.open", side_effect=FileNotFoundError):
            with patch("sluice.config.os.path.lexists", return_value=True):
                for explicit in (False, True):
                    with self.subTest(explicit=explicit):
                        with self.assertNoLogs("sluice.config", level="INFO"):
                            with self.assertRaises(ConfigError):
                                load_config(self.path if explicit else None)

    def test_missing_and_blank_key_guidance_never_logs_values(self):
        config = {"providers": [
            {"key_env": "PRESENT_KEY"},
            {"key_env": "MISSING_KEY"},
            {"key_env": "BLANK_KEY"},
            {"key_env": "EMPTY_KEY"},
            {"key_env": "MISSING_KEY"},
        ]}
        environment = {
            "PRESENT_KEY": "FAKE_KEY_VALUE_MARKER", "BLANK_KEY": " \t\n", "EMPTY_KEY": ""
        }
        with patch.dict(os.environ, environment, clear=True):
            with self.assertLogs("sluice.main", level="WARNING") as logs:
                _log_missing_keys(config)
        message = "\n".join(logs.output)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("MISSING_KEY", message)
        self.assertIn("BLANK_KEY", message)
        self.assertIn("EMPTY_KEY", message)
        self.assertEqual(message.count("MISSING_KEY"), 1)
        self.assertNotIn("PRESENT_KEY", message)
        self.assertNotIn("FAKE_KEY_VALUE_MARKER", message)
        self.assertIn("/v1/models", message)
        self.assertIn("without", message.lower())

    def test_all_keys_present_emits_no_missing_key_warning(self):
        config = {"providers": [{"key_env": "ONE_KEY"}, {"key_env": "TWO_KEY"}]}
        with patch.dict(os.environ, {"ONE_KEY": "FAKE_ONE", "TWO_KEY": "FAKE_TWO"}, clear=True):
            with self.assertNoLogs("sluice.main", level="WARNING"):
                _log_missing_keys(config)

    def test_default_startup_without_keys_serves_health_and_all_models(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertLogs(level="INFO") as logs:
                with TestClient(app) as client:
                    health = client.get("/health")
                    models = client.get("/v1/models")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), {"status": "ok", "version": __version__})
        self.assertEqual(models.status_code, 200)
        self.assertEqual(models.json(), {
            "object": "list",
            "data": [
                {"id": model, "object": "model", "created": STARTED, "owned_by": item["name"]}
                for item in DEFAULT_CONFIG["providers"] for model in item["models"]
            ],
        })
        config_logs = " ".join(record.getMessage() for record in logs.records
                               if record.name == "sluice.config")
        key_logs = " ".join(record.getMessage() for record in logs.records
                            if record.name == "sluice.main")
        self.assertIn("defaults", config_logs.lower())
        for item in DEFAULT_CONFIG["providers"]:
            self.assertIn(item["key_env"], key_logs)
        self.assertIn("/v1/models", key_logs)

    def test_default_startup_with_one_key_only_reports_other_keys(self):
        keys = list(dict.fromkeys(item["key_env"] for item in DEFAULT_CONFIG["providers"]))
        self.assertGreaterEqual(len(keys), 2)
        with patch.dict(os.environ, {keys[0]: "FAKE_STARTUP_KEY_MARKER"}, clear=True):
            with self.assertLogs(level="INFO") as logs:
                with TestClient(app) as client:
                    self.assertEqual(client.get("/health").status_code, 200)
                    self.assertEqual(client.get("/v1/models").status_code, 200)
        message = "\n".join(record.getMessage() for record in logs.records
                            if record.name == "sluice.main")
        self.assertNotIn(keys[0], message)
        self.assertNotIn("FAKE_STARTUP_KEY_MARKER", "\n".join(logs.output))
        for key in keys[1:]:
            self.assertIn(key, message)

    def test_invalid_implicit_config_stops_startup(self):
        self.path.write_text(provider(models="[]"), encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True):
            with self.assertNoLogs("sluice.config", level="INFO"):
                with self.assertRaises(ConfigError) as caught:
                    with TestClient(app):
                        self.fail("startup should not succeed")
        self.assertIn("models", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
