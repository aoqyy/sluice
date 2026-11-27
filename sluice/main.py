"""sluice: one OpenAI-compatible endpoint over many LLM providers."""

from contextlib import asynccontextmanager
import json
import logging
import os
import time

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from sluice import __version__
from sluice.config import load_config
from sluice.observability import Observability, RequestIDMiddleware
from sluice.routing import forward_json, forward_stream, openai_error, select_candidates

_LOGGER = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.config = load_config()
    app.state.observability = Observability()
    _log_missing_keys(app.state.config)
    try:
        yield
    finally:
        _LOGGER.info('{"event":"shutdown"}')


def _log_missing_keys(config: dict) -> None:
    missing = []
    checked: set[str] = set()
    for provider in config["providers"]:
        key_env = provider["key_env"]
        key_names = [key_env] if isinstance(key_env, str) else key_env
        for key_name in key_names:
            if key_name in checked:
                continue
            checked.add(key_name)
            if not os.environ.get(key_name, "").strip():
                missing.append(key_name)

    if missing:
        _LOGGER.warning(
            "Provider API key environment variables are unset or blank: %s. "
            "Set only keys you have; sluice starts and /v1/models works "
            "without any provider keys.",
            ", ".join(missing),
        )


app = FastAPI(title="sluice", version=__version__, lifespan=lifespan)
app.add_middleware(RequestIDMiddleware)
STARTED = int(time.time())


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@app.get("/health/ready")
def ready():
    config = getattr(app.state, "config", None)
    config_ready = isinstance(config, dict) and bool(config.get("providers"))
    keys_ready = config_ready and any(
        any(
            os.environ.get(key_name, "").strip()
            for key_name in (
                [provider["key_env"]]
                if isinstance(provider["key_env"], str)
                else provider["key_env"]
            )
        )
        for provider in config["providers"]
    )
    ready_status = config_ready and keys_ready
    return JSONResponse(
        content={
            "status": "ready" if ready_status else "not_ready",
            "checks": {"config": config_ready, "provider_keys": keys_ready},
        },
        status_code=200 if ready_status else 503,
    )


@app.get("/metrics")
async def metrics():
    observability = getattr(app.state, "observability", None)
    if observability is None:
        return PlainTextResponse("Metrics unavailable.\n", status_code=503)
    return PlainTextResponse(
        await observability.metrics.render(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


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


async def _route_request(request: Request, endpoint: str):
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return openai_error(
            "Request body must be a JSON object.",
            400,
            "invalid_request_error",
            "invalid_request",
        )
    if not isinstance(payload, dict):
        return openai_error(
            "Request body must be a JSON object.",
            400,
            "invalid_request_error",
            "invalid_request",
        )

    model = payload.get("model")
    if not isinstance(model, str) or not model.strip():
        return openai_error(
            "A model must be specified.",
            400,
            "invalid_request_error",
            "model_required",
        )

    providers = request.app.state.config["providers"]
    if not any(model in provider["models"] for provider in providers):
        return openai_error(
            f"The model '{model}' does not exist.",
            404,
            "invalid_request_error",
            "model_not_found",
        )

    candidates = select_candidates(providers, model)
    if not candidates:
        return openai_error(
            "The API key for this model is not configured.",
            503,
            "server_error",
            "missing_api_key",
        )

    if payload.get("stream") is True:
        return await forward_stream(
            candidates, payload, endpoint, response_class=StreamingResponse
        )
    return await forward_json(candidates, payload, endpoint)


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    return await _route_request(request, "chat/completions")


@app.post("/v1/responses")
async def responses(request: Request):
    return await _route_request(request, "responses")
