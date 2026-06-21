"""
Central configuration for the pre-market research pipeline.
Edit this file, not the scripts, when changing instruments, timestamps, or paths.
"""

import os
from pathlib import Path
from zoneinfo import ZoneInfo

# --- Timezone ---
MARKET_TZ = ZoneInfo("America/New_York")

# --- Instruments tracked for SMT divergence ---
INSTRUMENTS = {
    "NQ": {"tv_symbol": "CME_MINI:NQ1!", "label": "Nasdaq 100 E-mini"},
    "ES": {"tv_symbol": "CME_MINI:ES1!", "label": "S&P 500 E-mini"},
    "YM": {"tv_symbol": "CBOT_MINI:YM1!", "label": "Dow E-mini"},
}

# --- CME WebSocket API ---
# Add these to your .env file once you receive credentials from CME.
# CME_WS_URL     — WebSocket endpoint provided after subscription
# CME_USERNAME   — CME API username / client ID
# CME_PASSWORD   — CME API password / secret
CME_WS_URL  = os.getenv("CME_WS_URL",  "")
CME_USERNAME = os.getenv("CME_USERNAME", "")
CME_PASSWORD = os.getenv("CME_PASSWORD", "")

# Maps CME product codes (as sent in WebSocket messages) → internal symbols.
# ADAPT if CME uses different codes for the contracts you subscribe to
# (e.g. "MNQ" for micro contracts, or "NQM26" for a specific expiry).
CME_PRODUCT_CODES = {
    "NQ": "NQ",
    "ES": "ES",
    "YM": "YM",
}

# --- Checklist checkpoints (ET) ---
# These map to the 17-minute routine. Used for logging/validation, not
# for triggering anything by themselves (a scheduler or webhook does that).
CHECKPOINTS = {
    "levels_open": "09:13",
    "smt_check": "09:15",
    "overnight_levels": "09:18",
    "session_range_check": "09:20",
    "macro_check": "09:23",
    "bias_written": "09:26",
    "levels_identified": "09:28",
    "bell": "09:30",
}

# --- File paths ---
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"

LEVELS_FILE = DATA_DIR / "levels.json"          # PDH/PDL/ONH/ONL/current price per instrument
SESSIONS_FILE = DATA_DIR / "sessions.json"       # Asia/London range data
MACRO_FILE = DATA_DIR / "macro_calendar.json"    # upcoming releases
BIAS_FILE = DATA_DIR / "bias.json"               # final output: one-sentence bias + levels

# --- Macro calendar lookahead window (minutes) ---
MACRO_LOOKAHEAD_MINUTES = 90

# --- Webhook listener ---
WEBHOOK_HOST = "127.0.0.1"
WEBHOOK_PORT = 8731
