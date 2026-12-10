"""Paths, environment settings and business thresholds used across the app."""

import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_FILE = BASE_DIR / "data" / "marico_synthetic_data.xlsx"
OUTPUT_DIR = BASE_DIR / "outputs"

# Real environment variables take precedence over values in .env.
load_dotenv(BASE_DIR / ".env")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
SARVAM_API_KEY = os.getenv("SARVAM_API_KEY", "")

# Optional shared code for a hosted demo. When set, every /api/* call except /api/health
# must send it in the X-Access-Code header. Unset locally, so there is no check.
DEMO_ACCESS_CODE = os.getenv("DEMO_ACCESS_CODE", "")

# Hosting platforms such as Render set PORT; locally the server uses 8000.
PORT = int(os.getenv("PORT", "8000"))

# The date the synthetic data refers to. Days_Since_Last_Order and stock levels are
# relative to this date, so they are used as given rather than recomputed from today.
DATA_SNAPSHOT_DATE = date(2026, 11, 20)

# A retailer is due for a call once the latest order is this far into their usual cycle.
DUE_THRESHOLD = 0.85

# Speech-to-text (Sarvam Saaras). Code-mix mode keeps English words in Latin script and
# Indic words in native script, which Bulbul reads back naturally.
STT_MODEL = "saaras:v4"
STT_MODE = "codemix"
STT_MAX_SECONDS = 30
STT_MAX_KEYTERMS = 50
# A clip shorter than this with no words in it is treated as noise and ignored.
NOISE_CLIP_MS = 1500

# Text-to-speech (Sarvam Bulbul). Speaker names differ between Bulbul models.
TTS_MODEL = "bulbul:v3"
TTS_SPEAKER = "shubh"
TTS_SAMPLE_RATE = 22050
TTS_LANGUAGES = {
    "hi-IN", "en-IN", "bn-IN", "gu-IN", "kn-IN", "mr-IN", "pa-IN", "ta-IN", "te-IN", "ml-IN", "od-IN",
}
DEFAULT_TTS_LANGUAGE = "hi-IN"

# Retailer Preferred_Language values mapped to the codes the speech services use.
LANGUAGE_CODES = {
    "Hindi": "hi-IN", "English": "en-IN", "Bengali": "bn-IN", "Gujarati": "gu-IN",
    "Kannada": "kn-IN", "Marathi": "mr-IN", "Punjabi": "pa-IN", "Tamil": "ta-IN",
    "Telugu": "te-IN", "Malayalam": "ml-IN", "Odia": "od-IN", "Assamese": "as-IN",
}

# LLM. Groq is the default; OpenAI is used when LLM_PROVIDER=openai, or when only an
# OpenAI key is set. Both speak the same chat-completions API, so only the client and
# model names change. Low reasoning effort keeps gpt-oss fast enough for a phone turn.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "openai" if OPENAI_API_KEY and not GROQ_API_KEY else "groq").lower()
LLM_MODELS = {
    "groq": ("openai/gpt-oss-120b", "openai/gpt-oss-20b"),
    "openai": ("gpt-4.1-mini", "gpt-4o-mini"),
}
LLM_MODEL = os.getenv("LLM_MODEL", LLM_MODELS.get(LLM_PROVIDER, LLM_MODELS["groq"])[0])
LLM_FALLBACK_MODEL = os.getenv("LLM_FALLBACK_MODEL", LLM_MODELS.get(LLM_PROVIDER, LLM_MODELS["groq"])[1])
# If the chosen provider fails on both its models, the other provider's models are tried when
# its key is set. A provider that reports no credit or a bad key is skipped for this long.
LLM_PROVIDER_COOLDOWN_SECONDS = 600
LLM_TIMEOUT_SECONDS = 15
LLM_REASONING_EFFORT = "low"
LLM_MAX_HISTORY_MESSAGES = 12

# Recommendations: how many due SKUs to lead with, and how many other shops must stock a
# product before "other shops nearby are selling it" is said.
REPLENISH_TOP_N = 3
SOCIAL_PROOF_MIN_PEERS = 2

# Agent guards.
MAX_TOOL_ROUNDS = 4
CLARIFY_LIMIT = 2
UNCLEAR_LIMIT = 2
