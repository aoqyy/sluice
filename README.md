<div align="center">

<img src="docs/banner.svg" alt="sluice: one OpenAI-compatible endpoint, many LLM providers, automatic fallback" width="800">

**One OpenAI-compatible endpoint · many LLM providers · automatic fallback**

`Python ≥3.11` &nbsp;·&nbsp; `FastAPI` &nbsp;·&nbsp; `httpx` &nbsp;·&nbsp; [`MIT`](LICENSE) &nbsp;·&nbsp; `v0.1.0`

[Quick start](#quick-start) &nbsp;·&nbsp; [API](#api) &nbsp;·&nbsp; [Docker](#docker) &nbsp;·&nbsp; [Configuration](#configuration) &nbsp;·&nbsp; [Security](#security) &nbsp;·&nbsp; [Operations](#operations) &nbsp;·&nbsp; [Project status](#project-status) &nbsp;·&nbsp; [Credits](#credits) &nbsp;·&nbsp; [License](#license)

[GitHub repository](https://github.com/aoqyy/sluice)

</div>

Sluice is a self-hosted router for OpenAI-compatible Chat Completions and
Responses APIs. It forwards streaming responses as received and can fall back
to another configured provider on transient upstream failures, but only before
the first streamed byte.

## Quick start

Use Python 3.11 or newer and install [uv](https://docs.astral.sh/uv/). From
the project directory, optionally copy the example configuration, synchronize
the virtual environment from `uv.lock`, set a provider key, and start the
local server:

```powershell
uv sync --locked
Copy-Item config.example.toml config.toml
$env:GROQ_API_KEY = "<your-api-key>"
uv run uvicorn sluice.main:app --host 127.0.0.1 --reload
```

`uv sync --locked` creates or synchronizes `.venv` and installs the exact
versions recorded in `uv.lock`.

If `config.toml` is absent, Sluice loads its built-in provider defaults.
`config.example.toml` shows how to configure Groq explicitly.

Send a Chat Completions request:

```powershell
curl.exe http://localhost:8000/v1/chat/completions `
  -H "Content-Type: application/json" `
  -d '{"model":"openai/gpt-oss-20b","messages":[{"role":"user","content":"Hello"}]}'
```

For applications using the OpenAI Python SDK, install that SDK separately; it
is not a Sluice dependency:

```powershell
.\.venv\Scripts\python.exe -m pip install openai
```

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="local-only")
response = client.chat.completions.create(
    model="openai/gpt-oss-20b",
    messages=[{"role": "user", "content": "Hello"}],
)
print(response.choices[0].message.content)
```

The local API does not authenticate callers; the `api_key` above is supplied
to satisfy the SDK client and is not checked by Sluice. Keep the service
local-only; do not expose it to other machines or the internet.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/v1/chat/completions` | Chat Completions requests |
| `POST` | `/v1/responses` | Responses API requests |
| `GET` | `/v1/models` | Configured model IDs |
| `GET` | `/health` | Liveness and version |
| `GET` | `/health/ready` | Readiness: configured providers and at least one non-blank provider key |
| `GET` | `/metrics` | Prometheus-format process metrics |

Set `"stream": true` to pass through an upstream event stream. Sluice retries
another candidate only before the first streamed byte is sent.

## Docker

The Docker build installs runtime dependencies from `uv.lock` using uv
`0.13.9`. Build and run with Docker Compose:

```powershell
docker build -t sluice:0.1.0 .
$env:GROQ_API_KEY = "<your-api-key>"
docker compose up --build -d
docker compose logs -f sluice
```

[`docker-compose.yml`](docker-compose.yml) maps the host port to
`127.0.0.1:8000`, so the published service is reachable only through the
host's loopback interface by default. Uvicorn listens on `0.0.0.0:8000`
inside the container; this is the container-side listener, not a localhost-only
container bind. The Compose health check uses `/health/ready`. The image is
defined in [`Dockerfile`](Dockerfile).

Compose passes through `GROQ_API_KEY`, `GOOGLE_API_KEY`,
`SLUICE_MAX_CONCURRENT_REQUESTS`, and `SLUICE_REQUESTS_PER_SECOND`.

The image does not include the local `config.toml`. To use custom providers,
copy `config.example.toml` to `config.toml`, edit it, and add this read-only
volume to the `sluice` service in `docker-compose.yml`:

```yaml
services:
  sluice:
    volumes:
      - ./config.toml:/app/config.toml:ro
```

Ensure the file is readable by the container's `sluice` user. Without this
mount, Compose uses the built-in provider defaults even if a local
`config.toml` exists.

## Configuration

Copy [`config.example.toml`](config.example.toml) to `config.toml` to customize
providers. If `config.toml` is absent, the built-in defaults are used. Provider
API keys are read from process environment variables, never from the
configuration file.

| Field | Description |
|---|---|
| `name` | Provider name reported in the model list |
| `base_url` | Provider's OpenAI-compatible API base URL |
| `key_env` | An environment variable name or a list of names to try in order |
| `models` | Non-empty list of model IDs routed to the provider |

HTTPS is required for provider base URLs except when using `localhost` or a
loopback IP address, where HTTP is allowed.

The built-in provider model IDs are `openai/gpt-oss-20b` for Groq and
`gemini-3.5-flash-lite` for Google. See the providers' official documentation:
[Groq OpenAI compatibility](https://console.groq.com/docs/openai),
[Groq models](https://console.groq.com/docs/models),
[Google OpenAI compatibility](https://aistudio.google.com/docs/openai), and
[Google models](https://aistudio.google.com/docs/models).

## Security

The API has no caller authentication. Bind it to loopback and do not expose it
to an untrusted network or the public internet. Docker Compose publishes the
port on host loopback by default; changing that mapping can expose the
unauthenticated API.

Sluice can try configured provider keys in order. Any key rotation or use of
multiple keys must comply with the provider's terms and must not be used to
evade rate limits or other provider restrictions.

## Operations

Set `SLUICE_MAX_CONCURRENT_REQUESTS` to bound active requests (default `64`)
and `SLUICE_REQUESTS_PER_SECOND` for an optional process-local rate limit
(default `0`, disabled).

The standard-library integration checks can be enabled with
`SLUICE_LIVE_INTEGRATION=1` and the documented `SLUICE_LIVE_*` settings. They
make real provider requests and may incur charges.

For the live streaming Responses API test, start Sluice with a configured
provider and set `SLUICE_LIVE_BASE_URL`, `SLUICE_LIVE_API_KEY`, and
`SLUICE_LIVE_MODEL` for the running instance. Set all three opt-in flags:
`SLUICE_LIVE_INTEGRATION=1`, `SLUICE_LIVE_RESPONSES=1`, and
`SLUICE_LIVE_STREAMING=1`. For example, after setting the URL, API key, and
model in your PowerShell environment:

```powershell
$env:SLUICE_LIVE_INTEGRATION = "1"
$env:SLUICE_LIVE_RESPONSES = "1"
$env:SLUICE_LIVE_STREAMING = "1"
.\.venv\Scripts\python.exe -m unittest tests.test_integration.LiveIntegrationTests.test_live_responses_streaming
```

This sends a real request and incurs provider usage, potentially including
charges.

## Project status

| Release status | Details |
|---|---|
| `v0.1.0` tag | Pushed |
| GitHub Release | Pending publication |

## Credits

Created by [aoqyy](https://github.com/aoqyy/sluice). Provider defaults and the
example configuration are based on provider OpenAI-compatible API metadata.

## License

[MIT License](LICENSE)
