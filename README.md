# sluice

OpenAI-compatible LLM router: free tiers first, paid keys as backup, automatic fallback on rate limits.

> Status: early development, not usable yet.

## Run locally

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
uvicorn sluice.main:app --reload
```

open [http://localhost:8000/health](http://localhost:8000/health)

## License

[MIT](LICENSE)
