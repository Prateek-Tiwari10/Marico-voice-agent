"""Paths, environment settings and business thresholds used across the app."""

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT_DIR / "data" / "marico_synthetic_data.xlsx"
OUTPUTS_DIR = ROOT_DIR / "outputs"
ENV_FILE = ROOT_DIR / ".env"


def _load_env_file(path: Path) -> None:
    """Reads KEY=VALUE lines from a .env file into the environment.

    Variables already set in the real environment take precedence, so a deployment
    can override anything in the file.
    """
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


_load_env_file(ENV_FILE)

# LLM
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
LLM_FALLBACK_MODEL = os.getenv("LLM_FALLBACK_MODEL", "llama-3.3-70b-versatile")

# Voice
VOICE_PROVIDER = os.getenv("VOICE_PROVIDER", "browser")
SARVAM_API_KEY = os.getenv("SARVAM_API_KEY", "")

# Data snapshot. Days_Since_Last_Order and stock levels are relative to this date,
# so the planner uses the fields as given instead of recomputing from today.
SNAPSHOT_DATE = "2026-11-20"

# When to call: a retailer is due once the most recent order is this far into
# their usual purchase cycle.
DUE_SCORE_THRESHOLD = 0.85

# What to recommend: same cycle threshold applied per SKU, and how many items
# the agent leads with on the call.
SKU_DUE_THRESHOLD = 0.85
TOP_RECOMMENDATIONS = 3
DAYS_PER_MONTH = 30

CURRENCY = "INR"
