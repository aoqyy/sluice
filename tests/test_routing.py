"""Focused tests for shared provider routing helpers."""

import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from sluice.routing import forward_json, forward_stream, resolve_keys, select_candidates


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_key_rotation_preserves_environment_name_order(self):
        provider = {
            "key_env": ["PRIMARY_KEY", "SECONDARY_KEY", "MISSING_KEY"],
            "models": ["shared-model"],
        }
        with patch.dict(
            os.environ,
            {"PRIMARY_KEY": " primary ", "SECONDARY_KEY": "secondary"},
            clear=True,
        ):
            self.assertEqual(resolve_keys(provider), ["primary", "secondary"])
            self.assertEqual(
                select_candidates([provider], "shared-model"),
                [(provider, "primary"), (provider, "secondary")],
            )

    async def test_json_retry_uses_jittered_exponential_backoff(self):
        provider = {"base_url": "https://api.example.test/v1"}
        invalid_json = Mock()
        invalid_json.json.side_effect = json.JSONDecodeError("bad", "x", 0)
        success = Mock()
        success.status_code = 200
        success.json.return_value = {"id": "ok"}

        with patch("sluice.routing.httpx.AsyncClient") as async_client:
            client = async_client.return_value.__aenter__.return_value
            client.post = AsyncMock(
                side_effect=[
                    invalid_json,
                    httpx.ConnectError("offline"),
                    success,
                ]
            )
            with patch("sluice.routing.asyncio.sleep", new_callable=AsyncMock) as sleep:
                with patch("sluice.routing.random.uniform", return_value=0.05) as jitter:
                    response = await forward_json(
                        [(provider, "one"), (provider, "two"), (provider, "three")],
                        {"model": "shared-model"},
                        "chat/completions",
                    )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body, b'{"id":"ok"}')
        self.assertEqual(client.post.await_count, 3)
        self.assertEqual(
            [call.args for call in jitter.call_args_list],
            [(0, 0.1), (0, 0.2)],
        )
        self.assertEqual(
            [call.args for call in sleep.await_args_list],
            [(0.05,), (0.05,)],
        )

    async def test_retryable_status_retries_and_final_transient_is_returned(self):
        provider = {"base_url": "https://api.example.test/v1"}
        limited = Mock()
        limited.status_code = 429
        limited.json.return_value = {"error": {"message": "limited"}}
        with patch("sluice.routing.httpx.AsyncClient") as async_client:
            client = async_client.return_value.__aenter__.return_value
            client.post = AsyncMock(return_value=limited)
            with patch("sluice.routing.asyncio.sleep", new_callable=AsyncMock):
                response = await forward_json(
                    [(provider, "one"), (provider, "two")],
                    {"model": "shared-model"},
                    "responses",
                )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.body, b'{"error":{"message":"limited"}}')
        self.assertEqual(client.post.await_count, 2)

    async def test_cancellation_during_first_chunk_read_cleans_up_before_reraising(self):
        started_reading = asyncio.Event()
        never_ready = asyncio.Event()

        class Upstream:
            status_code = 200
            headers = {}

            def aiter_bytes(self):
                return self

            async def __anext__(self):
                started_reading.set()
                await never_ready.wait()

        class StreamContext:
            exits = 0

            async def __aenter__(self):
                return Upstream()

            async def __aexit__(self, *args):
                self.exits += 1

        class Client:
            exits = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                self.exits += 1

            def stream(self, *args, **kwargs):
                return stream_context

        stream_context = StreamContext()
        client = Client()
        provider = {"base_url": "https://api.example.test/v1"}
        with patch("sluice.routing.httpx.AsyncClient", return_value=client):
            task = asyncio.create_task(
                forward_stream(
                    [(provider, "test-key")],
                    {"model": "shared-model"},
                    "chat/completions",
                )
            )
            await started_reading.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(stream_context.exits, 1)
        self.assertEqual(client.exits, 1)


if __name__ == "__main__":
    unittest.main()
