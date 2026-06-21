"""
fetch_sessions.py

Determines where current price sits relative to the Asia and London
session ranges, for the three tracked instruments.

DATA SOURCE NOTE:
Like levels.json, this currently expects session high/low data to have
been pushed in via the same webhook mechanism (level_type values like
"ASIA_HIGH", "ASIA_LOW", "LONDON_HIGH", "LONDON_LOW"). If you'd rather
compute these from raw OHLC bars instead of discrete alert pushes, that's
a reasonable v2: pull bars from whatever data source you land on and
compute the session high/low here directly, instead of relying on
TradingView alerts for it.

For now this script:
1. Reads data/levels.json (webhook output)
2. Reads current price from there too
3. Classifies current price as inside / above / below the London range
4. Writes data/sessions.json
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config.settings import LEVELS_FILE, SESSIONS_FILE, INSTRUMENTS

SESSION_LEVEL_KEYS = {
    "asia_high": "ASIA_HIGH",
    "asia_low": "ASIA_LOW",
    "london_high": "LONDON_HIGH",
    "london_low": "LONDON_LOW",
}


def classify_position(current_price: float, range_low: float, range_high: float) -> str:
    if current_price is None or range_low is None or range_high is None:
        return "unknown"
    if current_price > range_high:
        return "above_range"
    if current_price < range_low:
        return "below_range"
    return "inside_range"


def main():
    if not LEVELS_FILE.exists():
        print(f"No levels file found at {LEVELS_FILE}. Run webhook_listener.py and "
              f"wait for TradingView alerts to fire first.")
        sys.exit(1)

    with open(LEVELS_FILE, "r") as f:
        levels = json.load(f)

    sessions_output = {}

    for symbol in INSTRUMENTS:
        instrument_data = levels.get(symbol, {})
        current_price = instrument_data.get("PRICE_SNAPSHOT")

        asia_high = instrument_data.get("ASIA_HIGH")
        asia_low = instrument_data.get("ASIA_LOW")
        london_high = instrument_data.get("LONDON_HIGH")
        london_low = instrument_data.get("LONDON_LOW")

        sessions_output[symbol] = {
            "current_price": current_price,
            "asia_range": {"high": asia_high, "low": asia_low},
            "london_range": {"high": london_high, "low": london_low},
            "position_vs_london": classify_position(current_price, london_low, london_high),
        }

    SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(SESSIONS_FILE, "w") as f:
        json.dump(sessions_output, f, indent=2)

    print(f"Wrote session data to {SESSIONS_FILE}")
    for symbol, data in sessions_output.items():
        print(f"  {symbol}: {data['position_vs_london']} "
              f"(price={data['current_price']}, "
              f"london={data['london_range']})")


if __name__ == "__main__":
    main()
