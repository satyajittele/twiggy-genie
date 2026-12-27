"""Every setting the app reads from the environment lives here."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()  # reads .env, and never overrides variables that are already set


def _number(name: str, default: int) -> int:
    value = os.environ.get(name, "")
    return int(value) if value.isdigit() else default


PORT = _number("PORT", 3000)
ROOT = Path(__file__).parent.parent
# Where the local database keeps its data. "memory://" gives a fresh one that is thrown away.
LOCAL_DB_DIR = os.environ.get("LOCAL_DB_DIR") or str(ROOT / ".pgdata")
IS_PRODUCTION = os.environ.get("APP_ENV") == "production"

# Orders above this amount (rupees) need a second, separate confirmation.
HIGH_VALUE_LIMIT = 2000
CONFIRMATION_TTL_SECONDS = _number("CONFIRMATION_TTL_SECONDS", 600)
MAX_QUANTITY_PER_DISH = 50

# Seconds after placement at which the simulator reaches each stage.
SIMULATOR = {
    "PLACED": 0,
    "ACCEPTED": _number("SIM_ACCEPTED_SECONDS", 20),
    "PREPARING": _number("SIM_PREPARING_SECONDS", 60),
    "OUT_FOR_DELIVERY": _number("SIM_OUT_SECONDS", 120),
    "DELIVERED": _number("SIM_DELIVERED_SECONDS", 180),
}

LLM_MAX_STEPS = 8
LLM_TIMEOUT_SECONDS = _number("LLM_TIMEOUT_SECONDS", 20)


def database_url() -> str:
    """Postgres URL (Supabase, session pooler). Empty means: start a local embedded Postgres."""
    return os.environ.get("DATABASE_URL", "")


def llm_mode() -> str:
    """"auto" uses the configured providers, "rules" never calls an LLM."""
    return os.environ.get("GENIE_MODE") or "auto"
