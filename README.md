# sluice

OpenAI-compatible LLM router: free tiers first, paid keys as backup, automatic fallback on rate limits.

> Status: early development. The router loads provider configuration, lists
> configured models, and forwards chat completion and Responses API requests
> with automatic fallback between providers that declare the requested model.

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
- `key_env`: the name of the environment variable that will hold the API key.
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

Open [http://localhost:8000/health](http://localhost:8000/health).

The sample model and API base URL are drawn from Groq's official
[Responses API documentation](https://console.groq.com/docs/responses-api) and
[model documentation](https://console.groq.com/docs/models).

## License

[MIT](LICENSE)
