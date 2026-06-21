"""
fetch_macro_calendar.py

Pulls upcoming high/medium impact USD economic events within the next
MACRO_LOOKAHEAD_MINUTES (default 90, per config/settings.py).

DATA SOURCE:
Uses Forex Factory's "this week" JSON feed:
    https://cdn-nfs.faireconomy.media/ff_calendar_thisweek.json

This is the same feed Forex Factory's own embeddable calendar widget
pulls from. It is NOT an officially documented public API, no auth,
no SLA, no guarantee it stays at this URL forever. Worth knowing:
if this script starts failing, check whether the URL has moved before
assuming your code is broken.

DEGRADATION BEHAVIOR:
If the feed is unreachable or malformed, this script does NOT crash the
pipeline. It writes an empty event list with a "fetch_failed" flag, so
the Bias Writer agent can explicitly say "macro calendar unavailable,
treat with extra caution" rather than silently assuming a clean calendar.
"""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config.settings import MACRO_FILE, MACRO_LOOKAHEAD_MINUTES

FEED_URL = "https://cdn-nfs.faireconomy.media/ff_calendar_thisweek.json"
RELEVANT_IMPACTS = {"High", "Medium"}
RELEVANT_CURRENCY = "USD"  # NQ/ES/YM are all USD-denominated; widen if needed


def fetch_raw_events() -> list:
    req = Request(FEED_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(req, timeout=10) as response:
        return json.loads(response.read())


def parse_event_time(date_str: str) -> datetime:
    # Forex Factory feed times are ISO-8601 with timezone offset.
    return datetime.fromisoformat(date_str)


def main():
    now = datetime.now(timezone.utc)
    lookahead_end = now + timedelta(minutes=MACRO_LOOKAHEAD_MINUTES)

    output = {
        "checked_at": now.isoformat(),
        "lookahead_minutes": MACRO_LOOKAHEAD_MINUTES,
        "fetch_failed": False,
        "upcoming_events": [],
    }

    try:
        raw_events = fetch_raw_events()
    except (URLError, TimeoutError, json.JSONDecodeError) as e:
        print(f"WARNING: macro calendar fetch failed ({e}). "
              f"Writing empty result with fetch_failed=True.")
        output["fetch_failed"] = True
        MACRO_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(MACRO_FILE, "w") as f:
            json.dump(output, f, indent=2)
        sys.exit(0)  # don't crash the pipeline, downstream handles this flag

    for event in raw_events:
        try:
            event_time = parse_event_time(event.get("date", ""))
        except (ValueError, TypeError):
            continue

        if event.get("country") != RELEVANT_CURRENCY:
            continue
        if event.get("impact") not in RELEVANT_IMPACTS:
            continue
        if not (now <= event_time <= lookahead_end):
            continue

        output["upcoming_events"].append({
            "title": event.get("title"),
            "time": event_time.isoformat(),
            "impact": event.get("impact"),
            "forecast": event.get("forecast"),
            "previous": event.get("previous"),
        })

    MACRO_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(MACRO_FILE, "w") as f:
        json.dump(output, f, indent=2)

    print(f"Wrote {len(output['upcoming_events'])} upcoming event(s) to {MACRO_FILE}")
    for evt in output["upcoming_events"]:
        print(f"  {evt['time']}  [{evt['impact']}]  {evt['title']}")


if __name__ == "__main__":
    main()
