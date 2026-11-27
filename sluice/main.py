"""sluice: one OpenAI-compatible endpoint over many LLM providers."""

from contextlib import asynccontextmanager
import json
import logging
import os
import time

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from sluice import __version__
from sluice.config import load_config

_LOGGER = logging.getLogger(__name__)
_RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.config = load_config()
    _log_missing_keys(app.state.config)
    yield


def _log_missing_keys(config: dict) -> None:
    missing = []
    checked: set[str] = set()
    for provider in config["providers"]:
        key_env = provider["key_env"]
        if key_env in checked:
            continue
        checked.add(key_env)
        if not os.environ.get(key_env, "").strip():
            missing.append(key_env)

    if missing:
        _LOGGER.warning(
            "Provider API key environment variables are unset or blank: %s. "
            "Set only keys you have; sluice starts and /v1/models works "
            "without any provider keys.",
            ", ".join(missing),
        )


app = FastAPI(title="sluice", version=__version__, lifespan=lifespan)
STARTED = int(time.time())


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@app.get("/v1/models")
def models():
    return {
        "object": "list",
        "data": [
            {
                "id": model_id,
                "object": "model",
                "created": STARTED,
                "owned_by": provider["name"],
            }
            for provider in app.state.config["providers"]
            for model_id in provider["models"]
        ],
    }


def _api_error(message: str, status_code: int, error_type: str, code: str):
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


async def _stream_chat_completion(
    candidates: list, payload: dict, endpoint: str = "chat/completions"
):
    last_transient_response = None
    last_response_was_transient = False

    for provider, api_key in candidates:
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

            if upstream.status_code >= 200 and upstream.status_code < 300:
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
                    continue

                await cleanup()
                if upstream.status_code not in _RETRYABLE_STATUSES:
                    return JSONResponse(
                        status_code=upstream.status_code, content=content
                    )

                last_transient_response = (upstream.status_code, content)
                last_response_was_transient = True
                continue
        except httpx.RequestError:
            await cleanup()
            continue

        # Keep both contexts open until StreamingResponse finishes consuming the
        # upstream body; returning a generator after closing them truncates it.
        connection_headers = {
            token.strip().lower()
            for token in upstream.headers.get("connection", "").split(",")
        }
        hop_by_hop = {
            "connection",
            "keep-alive",
            "proxy-authenticate",
            "proxy-authorization",
            "te",
            "trailer",
            "transfer-encoding",
            "upgrade",
        }
        headers = {
            name: value
            for name, value in upstream.headers.items()
            if (
                name.lower() in {"content-type", "cache-control"}
                or name.lower().startswith("x-")
            )
            and name.lower() not in hop_by_hop
            and name.lower() not in connection_headers
        }

        async def body():
            try:
                if first_chunk is not None:
                    yield first_chunk
                async for chunk in chunks:
                    yield chunk
            finally:
                await cleanup()

        return StreamingResponse(
            body(),
            status_code=upstream.status_code,
            headers=headers,
            background=BackgroundTask(cleanup),
        )

    if last_response_was_transient:
        status_code, content = last_transient_response
        return JSONResponse(status_code=status_code, content=content)

    return _api_error(
        "The upstream provider could not be reached.",
        502,
        "server_error",
        "upstream_error",
    )


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return _api_error(
            "Request body must be a JSON object.",
            400,
            "invalid_request_error",
            "invalid_request",
        )
    if not isinstance(payload, dict):
        return _api_error(
            "Request body must be a JSON object.",
            400,
            "invalid_request_error",
            "invalid_request",
        )

    model = payload.get("model")
    if not isinstance(model, str) or not model.strip():
        return _api_error(
            "A model must be specified.",
            400,
            "invalid_request_error",
            "model_required",
        )

    providers = [
        item for item in app.state.config["providers"] if model in item["models"]
    ]
    if not providers:
        return _api_error(
            f"The model '{model}' does not exist.",
            404,
            "invalid_request_error",
            "model_not_found",
        )

    candidates = [
        (provider, os.environ.get(provider["key_env"], "").strip())
        for provider in providers
    ]
    candidates = [(provider, key) for provider, key in candidates if key]
    if not candidates:
        return _api_error(
            "The API key for this model is not configured.",
            503,
            "server_error",
            "missing_api_key",
        )

    if payload.get("stream") is True:
        return await _stream_chat_completion(candidates, payload)

    last_transient_response = None
    last_response_was_transient = False
    for provider, api_key in candidates:
        last_response_was_transient = False
        url = provider["base_url"].rstrip("/") + "/chat/completions"
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                response = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                )
        except httpx.RequestError:
            continue

        try:
            content = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            continue

        if response.status_code not in _RETRYABLE_STATUSES:
            return JSONResponse(status_code=response.status_code, content=content)

        last_transient_response = (response.status_code, content)
        last_response_was_transient = True

    if last_response_was_transient:
        status_code, content = last_transient_response
        return JSONResponse(status_code=status_code, content=content)

    return _api_error(
        "The upstream provider could not be reached.",
        502,
        "server_error",
        "upstream_error",
    )


@app.post("/v1/responses")
async def responses(request: Request):
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return _api_error(
            "Request body must be a JSON object.",
            400,
            "invalid_request_error",
            "invalid_request",
        )
    if not isinstance(payload, dict):
        return _api_error(
            "Request body must be a JSON object.",
            400,
            "invalid_request_error",
            "invalid_request",
        )

    model = payload.get("model")
    if not isinstance(model, str) or not model.strip():
        return _api_error(
            "A model must be specified.",
            400,
            "invalid_request_error",
            "model_required",
        )

    providers = [
        item for item in app.state.config["providers"] if model in item["models"]
    ]
    if not providers:
        return _api_error(
            f"The model '{model}' does not exist.",
            404,
            "invalid_request_error",
            "model_not_found",
        )

    candidates = [
        (provider, os.environ.get(provider["key_env"], "").strip())
        for provider in providers
    ]
    candidates = [(provider, key) for provider, key in candidates if key]
    if not candidates:
        return _api_error(
            "The API key for this model is not configured.",
            503,
            "server_error",
            "missing_api_key",
        )

    if payload.get("stream") is True:
        return await _stream_chat_completion(candidates, payload, "responses")

    last_transient_response = None
    last_response_was_transient = False
    for provider, api_key in candidates:
        last_response_was_transient = False
        url = provider["base_url"].rstrip("/") + "/responses"
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                response = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                )
        except httpx.RequestError:
            continue

        try:
            content = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            continue

        if response.status_code not in _RETRYABLE_STATUSES:
            return JSONResponse(status_code=response.status_code, content=content)

        last_transient_response = (response.status_code, content)
        last_response_was_transient = True

    if last_response_was_transient:
        status_code, content = last_transient_response
        return JSONResponse(status_code=status_code, content=content)

    return _api_error(
        "The upstream provider could not be reached.",
        502,
        "server_error",
        "upstream_error",
    )
