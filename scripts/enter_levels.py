"""
enter_levels.py

Manual replacement for webhook_listener.py. Walks you through entering
PDH, PDL, ONH, ONL, current price, and Asia/London session ranges for
each of NQ, ES, YM, then writes data/levels.json and data/sessions.json
in the exact shape the rest of the pipeline (fetch_sessions.py, the three
agents, run_pipeline.py) already expects.

This script does NOT touch fetch_sessions.py's logic, it just gives you
a way to populate the same downstream files without TradingView webhooks.
fetch_sessions.py still runs afterward (via run_pipeline.py) to compute
position_vs_london from what you type here.

USAGE:
    python scripts/enter_levels.py

Press Enter on any prompt to skip a value (stored as null) if you don't
have it yet, e.g. running this at 9:15 before ONH/ONL are finalized.
Re-run anytime before 9:30 to fill in values you skipped earlier, it
will show your previous entries as defaults.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config.settings import LEVELS_FILE, INSTRUMENTS

FIELDS = [
    ("PDH", "Previous Day High"),
    ("PDL", "Previous Day Low"),
    ("ONH", "Overnight High"),
    ("ONL", "Overnight Low"),
    ("PRICE_SNAPSHOT", "Current price right now"),
    ("ASIA_HIGH", "Asia session high"),
    ("ASIA_LOW", "Asia session low"),
    ("LONDON_HIGH", "London session high"),
    ("LONDON_LOW", "London session low"),
]


def load_existing() -> dict:
    if LEVELS_FILE.exists():
        with open(LEVELS_FILE, "r") as f:
            return json.load(f)
    return {}


def prompt_float(label: str, default) -> float | None:
    default_str = f" [{default}]" if default is not None else " [skip]"
    raw = input(f"  {label}{default_str}: ").strip()
    if raw == "":
        return default  # keep whatever was there before, possibly None
    try:
        return float(raw)
    except ValueError:
        print("    Not a number, leave blank to skip. Try again.")
        return prompt_float(label, default)


def main():
    existing = load_existing()
    output = {}

    print("Manual level entry. Press Enter to skip or keep previous value.\n")

    for symbol, meta in INSTRUMENTS.items():
        print(f"--- {symbol} ({meta['label']}) ---")
        existing_symbol = existing.get(symbol, {})
        output[symbol] = {}

        for key, label in FIELDS:
            default = existing_symbol.get(key)
            value = prompt_float(label, default)
            if value is not None:
                output[symbol][key] = value

        # Carry over PDH_TAKEN / PDL_TAKEN flags if this instrument's
        # current price has actually crossed PDH/PDL, since the SMT
        # divergence agent checks for presence of these keys.
        pdh = output[symbol].get("PDH")
        pdl = output[symbol].get("PDL")
        price = output[symbol].get("PRICE_SNAPSHOT")
        onh = output[symbol].get("ONH")
        onl = output[symbol].get("ONL")

        # PDH/PDL "taken" should reflect whether the overnight session
        # (ONH/ONL) reached past the prior day's level, not just current
        # price, since current price could have pulled back since.
        if pdh is not None and onh is not None and onh >= pdh:
            output[symbol]["PDH_TAKEN"] = 1
        if pdl is not None and onl is not None and onl <= pdl:
            output[symbol]["PDL_TAKEN"] = 1

        print()

    LEVELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LEVELS_FILE, "w") as f:
        json.dump(output, f, indent=2)

    print(f"Saved to {LEVELS_FILE}\n")

    # Quick summary so you can sanity-check before running the pipeline
    print("Summary:")
    for symbol in INSTRUMENTS:
        data = output[symbol]
        pdh_taken = "TAKEN" if data.get("PDH_TAKEN") else "not taken"
        pdl_taken = "TAKEN" if data.get("PDL_TAKEN") else "not taken"
        print(f"  {symbol}: PDH {pdh_taken}, PDL {pdl_taken}")


if __name__ == "__main__":
    main()
