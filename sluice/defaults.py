"""Built-in provider metadata, based on the providers' official documentation.

Groq: https://console.groq.com/docs/openai
Groq models: https://console.groq.com/docs/models
Google: https://aistudio.google.com/docs/openai
Google models: https://aistudio.google.com/docs/models
"""

DEFAULT_CONFIG = {
    "providers": [
        {
            "name": "groq",
            "base_url": "https://api.groq.com/openai/v1",
            "key_env": "GROQ_API_KEY",
            "models": ["openai/gpt-oss-20b"],
        },
        {
            "name": "google",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "key_env": "GOOGLE_API_KEY",
            "models": ["gemini-3.5-flash-lite"],
        },
    ]
}
