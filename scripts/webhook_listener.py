"""
webhook_listener.py

Runs an HTTP server that receives TradingView alert webhooks and stores
structured level data. Designed to run on Heroku (Redis-backed, PORT env var)
but also works locally (file-backed fallback).

ENDPOINTS:
  POST /webhook  — receives TradingView alert JSON payloads
  GET  /levels   — returns current levels as JSON (consumed by run_pipeline.py)
  GET  /health   — basic liveness check

ENVIRONMENT VARIABLES:
  PORT          — port to listen on (set automatically by Heroku; defaults to WEBHOOK_PORT)
  REDIS_URL     — Redis connection URL (set automatically by Heroku Key-Value Store add-on)
                  If absent, falls back to local data/levels.json

TRADINGVIEW ALERT PAYLOAD FORMAT:
  {"instrument": "NQ", "level_type": "PDH", "price": 21450.25}
"""

import json
import os
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config.settings import LEVELS_FILE, WEBHOOK_HOST, WEBHOOK_PORT, INSTRUMENTS

VALID_LEVEL_TYPES = {
    "PDH_TAKEN", "PDL_TAKEN", "ONH", "ONL", "PRICE_SNAPSHOT", "PDH", "PDL",
    "ASIA_HIGH", "ASIA_LOW", "LONDON_HIGH", "LONDON_LOW",
}

REDIS_KEY = "premarket:levels"

# ---------------------------------------------------------------------------
# Storage backend — Redis if REDIS_URL is set, local file otherwise
# ---------------------------------------------------------------------------

def _get_redis():
    """Return a Redis client if REDIS_URL is configured, else None."""
    redis_url = os.environ.get("REDIS_URL")
    if not redis_url:
        return None
    try:
        import redis
        client = redis.from_url(redis_url, decode_responses=True)
        client.ping()
        return client
    except Exception as exc:
        print(f"[storage] Redis unavailable ({exc}), falling back to local file.")
        return None


_redis_client = None
_redis_checked = False


def get_redis():
    global _redis_client, _redis_checked
    if not _redis_checked:
        _redis_client = _get_redis()
        _redis_checked = True
        if _redis_client:
            print("[storage] Using Redis for level storage.")
        else:
            print(f"[storage] Using local file: {LEVELS_FILE}")
    return _redis_client


def load_levels() -> dict:
    r = get_redis()
    if r:
        raw = r.get(REDIS_KEY)
        if raw:
            return json.loads(raw)
        return {sym: {} for sym in INSTRUMENTS}
    # File fallback
    if LEVELS_FILE.exists():
        with open(LEVELS_FILE, "r") as f:
            return json.load(f)
    return {sym: {} for sym in INSTRUMENTS}


def save_levels(data: dict) -> None:
    r = get_redis()
    if r:
        r.set(REDIS_KEY, json.dumps(data))
        return
    # File fallback
    LEVELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LEVELS_FILE, "w") as f:
        json.dump(data, f, indent=2)


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class WebhookHandler(BaseHTTPRequestHandler):

    def do_POST(self):
        if self.path not in ("/webhook", "/"):
            self._respond(404, {"error": "not found"})
            return

        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            self._respond(400, {"error": "invalid JSON"})
            return

        instrument = payload.get("instrument")
        level_type = payload.get("level_type")
        price = payload.get("price")

        if instrument not in INSTRUMENTS:
            self._respond(400, {"error": f"unknown instrument '{instrument}'"})
            return
        if level_type not in VALID_LEVEL_TYPES:
            self._respond(400, {"error": f"unknown level_type '{level_type}'"})
            return
        if not isinstance(price, (int, float)):
            self._respond(400, {"error": "price must be numeric"})
            return

        levels = load_levels()
        levels.setdefault(instrument, {})
        levels[instrument][level_type] = price
        levels[instrument]["last_updated"] = datetime.now(timezone.utc).isoformat()
        save_levels(levels)

        print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] "
              f"{instrument} {level_type} = {price}")
        self._respond(200, {"status": "ok", "stored": {instrument: level_type}})

    def do_GET(self):
        if self.path == "/levels":
            levels = load_levels()
            self._respond(200, levels)
        elif self.path == "/health":
            self._respond(200, {"status": "ok"})
        else:
            self._respond(404, {"error": "not found"})

    def _respond(self, code: int, body: dict):
        encoded = json.dumps(body, indent=2).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format, *args):
        pass  # Suppress default request logging; we print our own above.


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    # Heroku sets PORT; fall back to settings.py value for local dev.
    port = int(os.environ.get("PORT", WEBHOOK_PORT))
    # Heroku requires 0.0.0.0; locally 127.0.0.1 is fine but 0.0.0.0 also works.
    host = "0.0.0.0"

    # Trigger storage backend detection at startup.
    get_redis()

    server = HTTPServer((host, port), WebhookHandler)
    print(f"Webhook listener on http://{host}:{port}")
    print(f"  POST /webhook — receive TradingView alerts")
    print(f"  GET  /levels  — fetch current levels")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.server_close()


if __name__ == "__main__":
    main()
