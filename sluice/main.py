"""sluice: one OpenAI-compatible endpoint over many LLM providers."""

from contextlib import asynccontextmanager
import json
import logging
import os
import time

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from sluice import __version__
from sluice.config import load_config

_LOGGER = logging.getLogger(__name__)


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

    if payload.get("stream") is True:
        return _api_error(
            "Streaming is not supported.",
            400,
            "invalid_request_error",
            "streaming_not_supported",
        )

    model = payload.get("model")
    if not isinstance(model, str) or not model.strip():
        return _api_error(
            "A model must be specified.",
            400,
            "invalid_request_error",
            "model_required",
        )

    provider = next(
        (
            item
            for item in app.state.config["providers"]
            if model in item["models"]
        ),
        None,
    )
    if provider is None:
        return _api_error(
            f"The model '{model}' does not exist.",
            404,
            "invalid_request_error",
            "model_not_found",
        )

    api_key = os.environ.get(provider["key_env"], "").strip()
    if not api_key:
        return _api_error(
            "The API key for this model is not configured.",
            503,
            "server_error",
            "missing_api_key",
        )

    url = provider["base_url"].rstrip("/") + "/chat/completions"
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
    except httpx.RequestError:
        return _api_error(
            "The upstream provider could not be reached.",
            502,
            "server_error",
            "upstream_error",
        )

    try:
        content = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return _api_error(
            "The upstream provider could not be reached.",
            502,
            "server_error",
            "upstream_error",
        )

    return JSONResponse(status_code=response.status_code, content=content)
