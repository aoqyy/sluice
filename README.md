# sluice

OpenAI-compatible LLM router: free tiers first, paid keys as backup, automatic fallback on rate limits.

> Version 0.1.0 is tagged and pushed. GitHub Release publication is pending credentialed release tooling.
> The router loads provider configuration, lists configured models, and forwards
> chat completion and Responses API requests with automatic fallback between
> providers that declare the requested model.

## Configure and run locally

Python 3.11 or newer is required.

```powershell
py -3 -m venv .venv
Copy-Item config.example.toml config.toml
.\.venv\Scripts\python.exe -m pip install -e .
$env:GROQ_API_KEY = "<your-api-key>"
.\.venv\Scripts\python.exe -m uvicorn sluice.main:app --reload
```

Edit the ignored `config.toml` after copying the example. Each `[[providers]]`
entry requires:

- `name`: provider name shown as `owned_by` in `/v1/models`.
- `base_url`: provider API base URL; HTTPS is required except for localhost or
  loopback HTTP endpoints. URLs must not include credentials, a query, or a
  fragment.
- `key_env`: either one environment variable name holding an API key, or a list
  of names to try in order. For a single key:

  ```toml
  key_env = "GROQ_API_KEY"
  ```

  To configure multiple keys for the same provider:

  ```toml
  key_env = ["GROQ_PRIMARY_API_KEY", "GROQ_BACKUP_API_KEY"]
  ```

  Sluice tries configured, non-blank keys in order when routing that provider.
- `models`: a non-empty list of model ID strings for that provider.

Set each key in the process environment before starting the app, or optionally
load environment variables from a `.env` file with Uvicorn's
`--env-file .env` option:

```powershell
.\.venv\Scripts\python.exe -m uvicorn sluice.main:app --reload --env-file .env
```

Only the key environment variable's name is read from `config.toml`; key values
are not read or required to list models. Missing, malformed, or invalid
`config.toml` stops startup with an actionable error. The application does not
silently fall back to the example configuration. `/v1/models` reports the
configured IDs and does not check provider availability or API keys.

`POST /v1/chat/completions` and `POST /v1/responses` accept OpenAI-style JSON
requests with a configured `model` ID. For example, a Responses API request:

```powershell
curl.exe http://localhost:8000/v1/responses `
  -H "Content-Type: application/json" `
  -d '{"model":"openai/gpt-oss-20b","input":"Hello"}'
```

If multiple providers declare the model, Sluice tries them in configuration
order, skipping providers with missing or blank API keys. It falls back after
rate limiting (408 or 429), selected upstream server errors (500, 502, 503, or
504), connection/request errors, or invalid upstream JSON. Other upstream
statuses, including permanent client errors, are returned immediately with the
provider's JSON body. Both endpoints support `"stream": true` and pass upstream
event-stream bytes through; for example, add `"stream":true` to the Responses
request body. For streaming requests, fallback occurs only before the first
upstream response byte; once a byte has been received, the stream is returned
without retrying another provider. If the last HTTP response has parseable JSON
and a transient status, that status and body are returned; otherwise exhausted
fallback attempts return 502. Unknown models return 404, and if no matching
provider has a configured key, the request returns 503.

## Run with Docker

Build the image and run it bound to localhost:

```powershell
docker build -t sluice:0.1.0 .
docker run --name sluice --rm -p 127.0.0.1:8000:8000 `
  -e GROQ_API_KEY `
  -e SLUICE_MAX_CONCURRENT_REQUESTS=64 `
  -e SLUICE_REQUESTS_PER_SECOND=0 `
  sluice:0.1.0
```

By default, the container uses the built-in provider configuration. To use a
custom `config.toml`, mount it read-only at `/app/config.toml` and pass the
environment variables named by its `key_env` setting(s). With Docker Compose,
the included file passes through `GROQ_API_KEY` and `GOOGLE_API_KEY` and sets
the admission-control defaults:

```powershell
$env:GROQ_API_KEY = "<your-api-key>"
docker compose up --build -d
docker compose logs -f sluice
docker compose down
```

Check `http://localhost:8000/health` for liveness and
`http://localhost:8000/health/ready` for readiness (a configured provider and
at least one non-blank provider key are required). Prometheus-format metrics
are available at `http://localhost:8000/metrics`.

`SLUICE_MAX_CONCURRENT_REQUESTS` limits active requests (default `64`).
`SLUICE_REQUESTS_PER_SECOND` sets the admission rate (default `0`, disabled).
Set them in the process environment or container environment to adjust
admission control.

## Optional live integration checks

Start Sluice, then set the live-check environment variables for the live
endpoint, a provider API key, and a model ID configured by that instance.
The checks are skipped unless `SLUICE_LIVE_INTEGRATION=1`; Responses API is
checked only when `SLUICE_LIVE_RESPONSES=1`. These checks use only the Python
standard library; no additional test dependencies are needed.

The running Sluice instance must also have the provider key configured through
its own `key_env` setting; `SLUICE_LIVE_API_KEY` is used by the test client and
does not replace the server's upstream provider key.

```powershell
$env:SLUICE_LIVE_INTEGRATION = "1"
$env:SLUICE_LIVE_BASE_URL = "http://localhost:8000"
$env:SLUICE_LIVE_API_KEY = "<your-api-key>"
$env:SLUICE_LIVE_MODEL = "openai/gpt-oss-20b"
py -3 -m unittest discover -s tests -v
# Or run only the integration tests:
py -3 -m unittest tests.test_integration -v
```

The integration checks make real API requests and may incur provider usage
charges. They do not print or log the API key.

The sample model and API base URL are drawn from Groq's official
[Responses API documentation](https://console.groq.com/docs/responses-api) and
[model documentation](https://console.groq.com/docs/models).

## License

[MIT](LICENSE)
