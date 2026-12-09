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
SARVAM_API_KEY = os.getenv("SARVAM_API_KEY", "")

# The date the synthetic data refers to. Days_Since_Last_Order and stock levels are
# relative to this date, so they are used as given rather than recomputed from today.
DATA_SNAPSHOT_DATE = date(2026, 11, 20)

# A retailer is due for a call once the latest order is this far into their usual cycle.
DUE_THRESHOLD = 0.85
