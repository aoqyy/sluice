"""sluice: one OpenAI-compatible endpoint over many LLM providers."""

import time

from fastapi import FastAPI

from sluice import __version__

app = FastAPI(title="sluice", version=__version__)
STARTED = int(time.time())


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@app.get("/v1/models")
def models():
    # This list is static for now; it will be built from config.toml later.
    return {
        "object": "list",
        "data": [
            {"id": "auto", "object": "model", "created": STARTED, "owned_by": "sluice"}
        ],
    }
