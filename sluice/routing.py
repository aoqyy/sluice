"""Shared provider selection and upstream forwarding helpers."""

import asyncio
import json
import os
import random

import httpx
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask


RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_BACKOFF_BASE_SECONDS = 0.1
_BACKOFF_MAX_SECONDS = 2.0
_SAFE_RESPONSE_HEADERS = {"content-type", "cache-control"}
_HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def openai_error(message: str, status_code: int, error_type: str, code: str):
    """Create an error response using the OpenAI API error shape."""
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "message": message,
                "type": error_type,
                "param": None,
                "code": code,
            }
        },
    )


def resolve_keys(provider: dict) -> list[str]:
    """Return configured, non-blank key values in key_env declaration order."""
    key_env = provider["key_env"]
    key_names = [key_env] if isinstance(key_env, str) else key_env
    return [
        key
        for key_name in key_names
        if (key := os.environ.get(key_name, "").strip())
    ]


def select_candidates(providers: list[dict], model: str) -> list[tuple[dict, str]]:
    """Select matching providers and available keys, preserving rotation order."""
    return [
        (provider, key)
        for provider in providers
        if model in provider["models"]
        for key in resolve_keys(provider)
    ]


def safe_upstream_headers(headers) -> dict[str, str]:
    """Copy only response headers intended for safe downstream forwarding."""
    connection_headers = {
        token.strip().lower()
        for token in headers.get("connection", "").split(",")
    }
    return {
        name: value
        for name, value in headers.items()
        if (
            name.lower() in _SAFE_RESPONSE_HEADERS
            or name.lower().startswith("x-")
        )
        and name.lower() not in _HOP_BY_HOP_HEADERS
        and name.lower() not in connection_headers
    }


async def _backoff(attempt_index: int) -> None:
    cap = min(
        _BACKOFF_BASE_SECONDS * (2**attempt_index),
        _BACKOFF_MAX_SECONDS,
    )
    await asyncio.sleep(random.uniform(0, cap))


async def forward_json(candidates: list[tuple[dict, str]], payload: dict, endpoint: str):
    """Forward JSON, retrying candidates after transient upstream failures."""
    last_transient_response = None
    last_response_was_transient = False

    for index, (provider, api_key) in enumerate(candidates):
        last_response_was_transient = False
        url = provider["base_url"].rstrip("/") + f"/{endpoint}"
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                response = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                )
        except httpx.RequestError:
            if index + 1 < len(candidates):
                await _backoff(index)
            continue

        try:
            content = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            if index + 1 < len(candidates):
                await _backoff(index)
            continue

        if response.status_code not in RETRYABLE_STATUSES:
            return JSONResponse(status_code=response.status_code, content=content)

        last_transient_response = (response.status_code, content)
        last_response_was_transient = True
        if index + 1 < len(candidates):
            await _backoff(index)

    if last_response_was_transient:
        status_code, content = last_transient_response
        return JSONResponse(status_code=status_code, content=content)

    return openai_error(
        "The upstream provider could not be reached.",
        502,
        "server_error",
        "upstream_error",
    )


async def forward_stream(
    candidates: list[tuple[dict, str]],
    payload: dict,
    endpoint: str,
    response_class=StreamingResponse,
):
    """Forward a stream, allowing fallback only before its first non-empty byte."""
    last_transient_response = None
    last_response_was_transient = False

    for index, (provider, api_key) in enumerate(candidates):
        last_response_was_transient = False
        url = provider["base_url"].rstrip("/") + f"/{endpoint}"
        client = httpx.AsyncClient(timeout=60)
        stream_context = None
        upstream = None
        client_entered = False
        stream_entered = False

        async def cleanup():
            nonlocal client_entered, stream_entered
            if stream_entered:
                stream_entered = False
                try:
                    await stream_context.__aexit__(None, None, None)
                finally:
                    if client_entered:
                        client_entered = False
                        await client.__aexit__(None, None, None)
            elif client_entered:
                client_entered = False
                await client.__aexit__(None, None, None)

        try:
            await client.__aenter__()
            client_entered = True
            stream_context = client.stream(
                "POST",
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
            upstream = await stream_context.__aenter__()
            stream_entered = True

            if 200 <= upstream.status_code < 300:
                chunks = upstream.aiter_bytes()
                try:
                    first_chunk = None
                    while first_chunk is None:
                        chunk = await chunks.__anext__()
                        if chunk:
                            first_chunk = chunk
                except StopAsyncIteration:
                    first_chunk = None
            else:
                try:
                    await upstream.aread()
                    content = upstream.json()
                except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                    await cleanup()
                    if index + 1 < len(candidates):
                        await _backoff(index)
                    continue

                await cleanup()
                if upstream.status_code not in RETRYABLE_STATUSES:
                    return JSONResponse(
                        status_code=upstream.status_code, content=content
                    )

                last_transient_response = (upstream.status_code, content)
                last_response_was_transient = True
                if index + 1 < len(candidates):
                    await _backoff(index)
                continue
        except asyncio.CancelledError:
            await cleanup()
            raise
        except httpx.RequestError:
            await cleanup()
            if index + 1 < len(candidates):
                await _backoff(index)
            continue

        async def body():
            try:
                if first_chunk is not None:
                    yield first_chunk
                async for chunk in chunks:
                    yield chunk
            finally:
                await cleanup()

        return response_class(
            body(),
            status_code=upstream.status_code,
            headers=safe_upstream_headers(upstream.headers),
            background=BackgroundTask(cleanup),
        )

    if last_response_was_transient:
        status_code, content = last_transient_response
        return JSONResponse(status_code=status_code, content=content)

    return openai_error(
        "The upstream provider could not be reached.",
        502,
        "server_error",
        "upstream_error",
    )
