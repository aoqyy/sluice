"""sluice: one OpenAI-compatible endpoint over many LLM providers."""

from contextlib import asynccontextmanager
import logging
import os
import time

from fastapi import FastAPI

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
