<div align="center">

# sluice

**OpenAI-compatible routing across LLM providers, with automatic fallback.**

`Python ≥3.11` &nbsp;·&nbsp; `FastAPI` &nbsp;·&nbsp; `httpx` &nbsp;·&nbsp; [`MIT`](LICENSE) &nbsp;·&nbsp; `v0.1.0`

[Terminal/API](#terminalapi) &nbsp;·&nbsp; [Docker](#docker) &nbsp;·&nbsp; [Configuration](#configuration) &nbsp;·&nbsp; [Structure](#structure) &nbsp;·&nbsp; [Roadmap](#roadmap) &nbsp;·&nbsp; [Credits](#credits) &nbsp;·&nbsp; [License](#license)

[GitHub repository](https://github.com/aoqyy/sluice)

</div>

## Terminal/API

Sluice exposes OpenAI-compatible **Chat Completions** and **Responses** endpoints.
It forwards streaming responses as received and falls back between configured
providers on transient upstream failures, before the first streamed byte.

<div align="center">

```powershell
py -3 -m venv .venv
Copy-Item config.example.toml config.toml
.\.venv\Scripts\python.exe -m pip install -e .
$env:GROQ_API_KEY = "<your-api-key>"
.\.venv\Scripts\python.exe -m uvicorn sluice.main:app --reload
```

```powershell
curl.exe http://localhost:8000/v1/chat/completions `
  -H "Content-Type: application/json" `
  -d '{"model":"openai/gpt-oss-20b","messages":[{"role":"user","content":"Hello"}]}'
```

</div>

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/v1/chat/completions` | Chat Completions requests |
| `POST` | `/v1/responses` | Responses API requests |
| `GET` | `/v1/models` | Configured model IDs |
| `GET` | `/health` | Liveness |
| `GET` | `/health/ready` | Readiness (configured provider and non-blank key required) |
| `GET` | `/metrics` | Prometheus-format process metrics |

Set `"stream": true` to pass through an upstream event stream. Once the first
stream byte is received, Sluice does not retry another provider.

## Docker

Build and run the image bound to localhost:

<div align="center">

```powershell
docker build -t sluice:0.1.0 .
$env:GROQ_API_KEY = "<your-api-key>"
docker compose up --build -d
docker compose logs -f sluice
```

</div>

Docker Compose configuration is in [`docker-compose.yml`](docker-compose.yml);
the image definition is in [`Dockerfile`](Dockerfile). Compose passes through
`GROQ_API_KEY`, `GOOGLE_API_KEY`, and the admission-control settings.

## Configuration

Start from [`config.example.toml`](config.example.toml) and copy it to
`config.toml`. If `config.toml` is absent, Sluice loads its built-in provider
defaults. Provider API keys are read from the process environment, never from
the configuration file.

| Field | Description |
|---|---|
| `name` | Provider name reported in the model list |
| `base_url` | Provider's OpenAI-compatible API base URL |
| `key_env` | One environment variable name, or a list of names to try in order |
| `models` | Non-empty list of model IDs routed to this provider |

Configure `SLUICE_MAX_CONCURRENT_REQUESTS` to bound active requests (default
`64`) and `SLUICE_REQUESTS_PER_SECOND` for an optional process-local rate limit
(default `0`, disabled). The live integration checks use Python's standard
`unittest`; enable them with `SLUICE_LIVE_INTEGRATION=1` and provide the
documented `SLUICE_LIVE_*` settings. They make real requests and may incur
provider charges.

For the live streaming Responses API test, start Sluice with a configured
provider and set `SLUICE_LIVE_BASE_URL`, `SLUICE_LIVE_API_KEY`, and
`SLUICE_LIVE_MODEL` for the running instance. Set all three opt-in flags:
`SLUICE_LIVE_INTEGRATION=1`, `SLUICE_LIVE_RESPONSES=1`, and
`SLUICE_LIVE_STREAMING=1`. For example, in PowerShell, after setting the URL,
API key, and model in your environment:

```powershell
$env:SLUICE_LIVE_INTEGRATION = "1"
$env:SLUICE_LIVE_RESPONSES = "1"
$env:SLUICE_LIVE_STREAMING = "1"
.\.venv\Scripts\python.exe -m unittest tests.test_integration.LiveIntegrationTests.test_live_responses_streaming
```

This sends a real request and incurs provider usage, potentially including charges.

## Structure

```text
sluice/
├── config.py          # configuration loading and validation
├── defaults.py        # built-in provider metadata
├── main.py            # FastAPI app and API routes
├── observability.py   # health-related metrics, request IDs, admission control
└── routing.py         # provider selection, fallback, and streaming
tests/
├── test_config.py
├── test_integration.py
├── test_observability.py
└── test_routing.py
```

## Roadmap

| Release status | Details |
|---|---|
| `0.1.0` | Tag pushed |
| GitHub Release | Pending release credential availability |

## Credits

Created by [aoqyy](https://github.com/aoqyy/sluice). Provider defaults and the
example configuration are based on provider OpenAI-compatible API metadata.

## License

[MIT License](LICENSE)
