# Sluice Project Status

**Project:** `aoqyy/sluice`  
**Version:** `0.1.0`  
**License:** MIT  
**Status date:** 2026-11-29

## Summary

Sluice is a local-only, self-hosted router for OpenAI-compatible Chat
Completions and Responses APIs. It routes requests by configured model, passes
JSON or upstream stream bytes through, and can retry another configured
provider or key after selected upstream failures. It is built with Python
3.11+, FastAPI, httpx, and uvicorn.

The API has no incoming client authentication. The intended deployment is on
one trusted PC, bound to loopback; do not expose it to other machines or the
internet.

## Install and run

`uv.lock` is checked in and was generated with uv `0.13.9`. It pins exact
versions of the resolved dependencies; the project dependencies in
`pyproject.toml` have not changed and no runtime dependencies were added.
For a locked install:

```powershell
uv sync --locked
$env:GROQ_API_KEY = "<your-api-key>"
uv run uvicorn sluice.main:app --host 127.0.0.1 --port 8000
```

The key above is a placeholder: set your own key in the process environment
and never put real credentials in project documentation. Sluice reads
`config.toml` from its working directory, or uses built-in defaults if that
file is absent. `config.example.toml` is an example of a provider entry.

Example request:

```powershell
curl.exe http://127.0.0.1:8000/v1/chat/completions `
  -H "Content-Type: application/json" `
  -d '{"model":"openai/gpt-oss-20b","messages":[{"role":"user","content":"Hello"}]}'
```

The locked install check `uv lock --check` passes. A clean-clone installation
run was intentionally omitted; successful installation from a clean clone
has therefore not been verified.

## API and behavior

| Method | Route | Behavior |
|---|---|---|
| `GET` | `/health` | Liveness and application version |
| `GET` | `/health/ready` | `200` only when provider config exists and at least one configured key environment variable is non-blank; does not check upstream availability |
| `GET` | `/v1/models` | Lists configured model IDs and provider names; does not require keys |
| `GET` | `/metrics` | Process-local Prometheus-format request counters, duration sum/count, and in-flight gauge |
| `POST` | `/v1/chat/completions` | Routes Chat Completions requests by model |
| `POST` | `/v1/responses` | Routes Responses requests by model |

Set `"stream": true` to pass through an upstream stream. Provider candidates
are tried in configuration order, then by the declared order of each
provider's key environment variable names. JSON requests and streams can
retry on request errors, invalid/non-JSON upstream responses, and HTTP `408`,
`429`, `500`, `502`, `503`, or `504`; other valid JSON HTTP responses are
returned without retry. Retry delays use exponential full jitter, starting
with a `0.1` second cap and increasing to a maximum cap of `2` seconds.
Streaming fallback is possible only before the first non-empty byte is sent
downstream; failures after that point do not trigger another candidate. Only
selected upstream response headers are forwarded.

Concurrency defaults to `64` active requests through
`SLUICE_MAX_CONCURRENT_REQUESTS`. `SLUICE_REQUESTS_PER_SECOND` defaults to
`0` (disabled). Both admission controls, metrics, and counters are in memory
and local to a process; they do not coordinate across workers or replicas.

## Configuration and deployment

`config.toml` contains a non-empty `providers` list. Each provider has a
unique name, base URL, `key_env` (one environment-variable name or an ordered
list), and a non-empty list of model IDs. Model IDs must be unique within
each provider. API key values are read from process environment variables;
Sluice does not read them from TOML or `.env` files. HTTPS is required for
provider URLs except HTTP on `localhost` or a loopback IP.

Built-in model metadata currently lists Groq `openai/gpt-oss-20b` and Google
`gemini-3.5-flash-lite`. Provider URLs, model availability, API compatibility,
and terms can change and need periodic review.

Docker Compose publishes port `8000` on host loopback (`127.0.0.1`); the
container listens on `0.0.0.0:8000`. Docker builds install runtime
dependencies from `uv.lock` using uv `0.13.9`. Compose passes through `GROQ_API_KEY`,
`GOOGLE_API_KEY`, `SLUICE_MAX_CONCURRENT_REQUESTS`, and
`SLUICE_REQUESTS_PER_SECOND`. The image runs as the unprivileged `sluice`
user and its health check uses `/health/ready`. Changing the host port
binding can expose the unauthenticated API.

The image does not include local `config.toml`. To use it with Compose, add
the read-only volume `./config.toml:/app/config.toml:ro` to the `sluice`
service and ensure the file is readable by the container user. Without the
mount, built-in provider defaults are used.

## Verification

The following distinguishes checks run against project files/commands from
live checks reported by the user. No real API keys are recorded here.

| Check | Evidence and result |
|---|---|
| Lockfile | **Command-verified:** generated with uv `0.13.9`; `uv lock --check` passed. |
| Automated tests | **Command-verified:** 71 run, 65 passed, 6 skipped. The skips were opt-in live tests and a platform-specific symlink test. Run after lockfile generation and before these documentation edits. |
| Live API | **User-reported:** health, models, non-streaming Chat Completions, and non-streaming Responses passed. Chat SSE and Responses SSE both completed with HTTP `200`. |
| Docker image | **Previously command-verified:** Docker `29.9.3`; `docker info` and an image build using the previous Dockerfile succeeded. Direct image smoke endpoints all passed using a placeholder key; this did not validate provider authentication. |
| Compose | **Command-verified:** Compose `5.7.1`; Compose configuration validation passed. Runtime smoke returned `/health` `200`, `/health/ready` `503` as expected with no keys, `/v1/models` `200`, and `/metrics` `200`. The temporary container was stopped. |
| Clean-clone install | **Not run:** intentionally omitted; no claim is made that a clean-clone install was verified. |

## Repository and release state

Before this documentation work, local `main` and `origin/main` were
synchronized at `b22dee2`. The existing `v0.1.0` tag points to `a2d05d2`,
which is older than that HEAD. The lockfile and these status documents are
pending a later commit; retagging `v0.1.0` to that commit and pushing are
planned, not completed. Formal publication of a GitHub Release is still
pending and planned.

## Remaining work and limitations

- Publish/align the release after the pending lockfile and documentation
  commit.
- Keep provider model metadata, API compatibility, and provider terms current.
- Add authentication or another protective layer only if deployment expands
  beyond the user's one PC; the API currently has no incoming authentication.
- Readiness only checks configuration and presence of at least one key; it
  does not verify provider reachability or per-model availability.
- Metrics and admission limits are process-local and are not persisted or
  shared across processes.
- Streaming fallback cannot recover after the first non-empty byte is sent.
