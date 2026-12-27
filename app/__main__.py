"""`python -m app` starts the server."""
import uvicorn

from . import config
from .llm import configured_providers

if __name__ == "__main__":
    models = " -> ".join(f"{provider.name}/{provider.model}" for provider in configured_providers())
    print(f"Twiggy is starting on http://localhost:{config.PORT}")
    print(f"Database: {'Postgres' if config.database_url() else f'local ({config.LOCAL_DB_DIR})'}")
    print(f"Genie: {f'{models} -> rules' if models else 'rules only (no LLM key set)'}", flush=True)
    uvicorn.run(
        "app.main:app", host="0.0.0.0", port=config.PORT, access_log=False, log_level="warning",
        # Render's proxy sends the visitor's address in X-Forwarded-For. Only the soft rate limit uses it.
        proxy_headers=True, forwarded_allow_ips="*",
        timeout_graceful_shutdown=3)  # open live-update streams never end by themselves
