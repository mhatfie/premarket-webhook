"""
cme_ws_listener.py

Connects to the CME Real-Time Futures & Options Data WebSocket API and
populates data/levels.json with the same structure previously produced
by webhook_listener.py + TradingView Pine Script alerts.

Tracked instruments: NQ (E-mini Nasdaq), ES (E-mini S&P 500), YM (E-mini Dow)

REPLACES: scripts/webhook_listener.py + TradingView Pine Script approach.
The rest of the pipeline (fetch_sessions.py, run_pipeline.py, agents) is
unchanged — it reads the same data/levels.json format.

USAGE:
    python scripts/cme_ws_listener.py

REQUIRES (in .env):
    CME_WS_URL       WebSocket endpoint provided by CME after subscription
    CME_USERNAME     CME API username / client ID
    CME_PASSWORD     CME API password / secret

ADAPT THIS FILE when you have CME credentials:
    1. Confirm the authentication handshake in _authenticate() matches what
       CME specifies in their API guide (login message vs. HTTP header, etc.)
    2. Confirm the subscription message format in _subscribe() matches CME docs.
    3. Update parse_cme_message() to map CME's actual JSON field names to the
       internal (instrument, price) tuple this client expects.

NOTE ON SESSION LOGIC:
    All session boundaries mirror the Pine Script exactly:
      RTH        09:30 - 16:00 ET  (Previous Day High/Low source)
      Overnight  18:00 - 09:30 ET  (ONH / ONL source)
      Asia       19:00 - 03:00 ET
      London     03:00 - 07:30 ET
    PDH/PDL are set when the prior RTH session closes.
    ONH/ONL are set when the overnight session closes (09:30 ET).
    Asia/London ranges finalize when each session closes.
"""

import asyncio
import json
import logging
import os
import sys
from datetime import datetime, time as dtime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    import websockets
except ImportError:
    sys.exit("Missing dependency: pip install websockets")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config.settings import (
    LEVELS_FILE, INSTRUMENTS, MARKET_TZ,
    CME_WS_URL, CME_USERNAME, CME_PASSWORD, CME_PRODUCT_CODES,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Session windows (ET)  — mirrors the Pine Script session inputs exactly
# ---------------------------------------------------------------------------
RTH_START       = dtime(9, 30)
RTH_END         = dtime(16, 0)
OVERNIGHT_START = dtime(18, 0)   # prior evening
OVERNIGHT_END   = dtime(9, 30)   # next morning
ASIA_START      = dtime(19, 0)
ASIA_END        = dtime(3, 0)
LONDON_START    = dtime(3, 0)
LONDON_END      = dtime(7, 30)


def _in_session(now_et: dtime, start: dtime, end: dtime) -> bool:
    """Return True if now_et falls within [start, end), handling overnight wrap."""
    if start < end:
        return start <= now_et < end
    # Wraps midnight (e.g. 18:00 → 09:30)
    return now_et >= start or now_et < end


# ---------------------------------------------------------------------------
# Per-instrument state
# ---------------------------------------------------------------------------
class InstrumentState:
    def __init__(self, symbol: str):
        self.symbol = symbol

        # Levels populated from live data
        self.PDH: float | None = None
        self.PDL: float | None = None
        self.ONH: float | None = None
        self.ONL: float | None = None
        self.ASIA_HIGH: float | None = None
        self.ASIA_LOW: float | None = None
        self.LONDON_HIGH: float | None = None
        self.LONDON_LOW: float | None = None
        self.PRICE_SNAPSHOT: float | None = None
        self.PDH_TAKEN: float | None = None
        self.PDL_TAKEN: float | None = None

        # Running accumulators per session
        self._rth_high: float | None = None
        self._rth_low: float | None = None
        self._on_high: float | None = None
        self._on_low: float | None = None
        self._asia_high: float | None = None
        self._asia_low: float | None = None
        self._london_high: float | None = None
        self._london_low: float | None = None

        # Previous bar session membership (for edge detection)
        self._was_rth = False
        self._was_overnight = False
        self._was_asia = False
        self._was_london = False

        self._pdh_taken_today = False
        self._pdl_taken_today = False

    def on_tick(self, price: float, ts: datetime) -> bool:
        """
        Process one price tick. Returns True if any level changed (triggers
        a write to levels.json).
        """
        changed = False
        now_et = ts.astimezone(MARKET_TZ).time()

        in_rth       = _in_session(now_et, RTH_START, RTH_END)
        in_overnight = _in_session(now_et, OVERNIGHT_START, OVERNIGHT_END)
        in_asia      = _in_session(now_et, ASIA_START, ASIA_END)
        in_london    = _in_session(now_et, LONDON_START, LONDON_END)

        # ---- RTH session ------------------------------------------------
        if in_rth and not self._was_rth:
            # New RTH session started — reset intraday taken flags
            self._rth_high = price
            self._rth_low  = price
            self._pdh_taken_today = False
            self._pdl_taken_today = False
        elif in_rth:
            self._rth_high = max(self._rth_high, price)
            self._rth_low  = min(self._rth_low,  price)

        if not in_rth and self._was_rth:
            # RTH just ended — freeze PDH/PDL
            if self._rth_high is not None:
                self.PDH = self._rth_high
                self.PDL = self._rth_low
                changed = True
                log.info("%s PDH=%.2f PDL=%.2f (RTH closed)", self.symbol, self.PDH, self.PDL)

        # ---- Overnight session ------------------------------------------
        if in_overnight and not self._was_overnight:
            self._on_high = price
            self._on_low  = price
        elif in_overnight:
            self._on_high = max(self._on_high, price)
            self._on_low  = min(self._on_low,  price)

        if not in_overnight and self._was_overnight:
            if self._on_high is not None:
                self.ONH = self._on_high
                self.ONL = self._on_low
                changed = True
                log.info("%s ONH=%.2f ONL=%.2f (overnight closed)", self.symbol, self.ONH, self.ONL)

        # ---- Asia session -----------------------------------------------
        if in_asia and not self._was_asia:
            self._asia_high = price
            self._asia_low  = price
        elif in_asia:
            self._asia_high = max(self._asia_high, price)
            self._asia_low  = min(self._asia_low,  price)

        if not in_asia and self._was_asia:
            if self._asia_high is not None:
                self.ASIA_HIGH = self._asia_high
                self.ASIA_LOW  = self._asia_low
                changed = True
                log.info("%s ASIA_HIGH=%.2f ASIA_LOW=%.2f", self.symbol, self.ASIA_HIGH, self.ASIA_LOW)

        # ---- London session ---------------------------------------------
        if in_london and not self._was_london:
            self._london_high = price
            self._london_low  = price
        elif in_london:
            self._london_high = max(self._london_high, price)
            self._london_low  = min(self._london_low,  price)

        if not in_london and self._was_london:
            if self._london_high is not None:
                self.LONDON_HIGH = self._london_high
                self.LONDON_LOW  = self._london_low
                changed = True
                log.info("%s LONDON_HIGH=%.2f LONDON_LOW=%.2f", self.symbol, self.LONDON_HIGH, self.LONDON_LOW)

        # ---- PDH / PDL taken detection ----------------------------------
        if self.PDH is not None and price >= self.PDH and not self._pdh_taken_today:
            self._pdh_taken_today = True
            self.PDH_TAKEN = self.PDH
            changed = True
            log.info("%s PDH TAKEN at %.2f", self.symbol, price)

        if self.PDL is not None and price <= self.PDL and not self._pdl_taken_today:
            self._pdl_taken_today = True
            self.PDL_TAKEN = self.PDL
            changed = True
            log.info("%s PDL TAKEN at %.2f", self.symbol, price)

        # ---- Price snapshot ---------------------------------------------
        self.PRICE_SNAPSHOT = price

        # ---- Carry forward session flags --------------------------------
        self._was_rth       = in_rth
        self._was_overnight = in_overnight
        self._was_asia      = in_asia
        self._was_london    = in_london

        return changed

    def to_dict(self) -> dict:
        return {
            k: v for k, v in {
                "PDH":            self.PDH,
                "PDL":            self.PDL,
                "PDH_TAKEN":      self.PDH_TAKEN,
                "PDL_TAKEN":      self.PDL_TAKEN,
                "ONH":            self.ONH,
                "ONL":            self.ONL,
                "ASIA_HIGH":      self.ASIA_HIGH,
                "ASIA_LOW":       self.ASIA_LOW,
                "LONDON_HIGH":    self.LONDON_HIGH,
                "LONDON_LOW":     self.LONDON_LOW,
                "PRICE_SNAPSHOT": self.PRICE_SNAPSHOT,
                "last_updated":   datetime.now(timezone.utc).isoformat(),
            }.items()
        }


# ---------------------------------------------------------------------------
# CME message parser  — ADAPT TO ACTUAL CME JSON FORMAT
# ---------------------------------------------------------------------------
def parse_cme_message(raw: str) -> tuple[str, float] | None:
    """
    Parse one raw CME WebSocket message and return (instrument_symbol, price)
    or None if the message is not a tradeable price update.

    CME's actual JSON field names are documented in the API guide you receive
    after subscribing. The structure below is a placeholder — update the field
    names to match what CME sends.

    Typical CME message shapes (update these to match your API guide):
      Trade tick:    {"msgType": "Trade",  "productCode": "NQ", "tradePrice": 21450.25, ...}
      Best bid/ask:  {"msgType": "Quote",  "productCode": "ES", "lastPrice":  5300.50,  ...}
      Stat update:   {"msgType": "Stats",  "productCode": "YM", "lastPrice":  42100.0,  ...}

    CME_PRODUCT_CODES in config/settings.py maps CME product codes → your symbols:
      {"NQ": "NQ", "ES": "ES", "YM": "YM"}
    Update if CME uses different codes (e.g. "MNQ" for micro contracts).
    """
    try:
        msg = json.loads(raw)
    except json.JSONDecodeError:
        return None

    msg_type = msg.get("msgType", "")

    # Skip non-price messages (heartbeats, login acks, subscription acks, etc.)
    if msg_type not in ("Trade", "Quote", "Stats"):
        return None

    # --- ADAPT THESE FIELD NAMES TO MATCH CME'S ACTUAL RESPONSE FORMAT ---
    product_code = msg.get("productCode")          # e.g. "NQ", "ES", "YM"
    price = msg.get("tradePrice") or msg.get("lastPrice")
    # ----------------------------------------------------------------------

    if product_code is None or price is None:
        return None

    symbol = CME_PRODUCT_CODES.get(product_code)
    if symbol is None:
        return None  # instrument we don't track

    return symbol, float(price)


# ---------------------------------------------------------------------------
# Levels persistence
# ---------------------------------------------------------------------------
def save_levels(states: dict[str, InstrumentState]) -> None:
    LEVELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    data = {sym: state.to_dict() for sym, state in states.items()}
    with open(LEVELS_FILE, "w") as f:
        json.dump(data, f, indent=2)


# ---------------------------------------------------------------------------
# WebSocket client
# ---------------------------------------------------------------------------
async def _authenticate(ws) -> None:
    """
    Send authentication credentials to CME.

    ADAPT: CME may use a JSON login message (shown below), HTTP headers on
    connect, or a token query param. Check your API guide.
    """
    login_msg = json.dumps({
        "action":   "login",
        "username": CME_USERNAME,
        "password": CME_PASSWORD,
    })
    await ws.send(login_msg)
    response = await ws.recv()
    log.info("Auth response: %s", response)


async def _subscribe(ws) -> None:
    """
    Subscribe to NQ, ES, and YM real-time data.

    ADAPT: field names and product identifiers to match CME's subscription
    format. Contract month codes (e.g. "NQM6") may be needed instead of
    generic product codes.
    """
    for cme_code in CME_PRODUCT_CODES:
        sub_msg = json.dumps({
            "action":      "subscribe",
            "productCode": cme_code,
            "dataTypes":   ["Trade", "Quote"],
        })
        await ws.send(sub_msg)
        log.info("Subscribed to %s", cme_code)


async def run() -> None:
    states = {sym: InstrumentState(sym) for sym in INSTRUMENTS}
    write_every = 10   # write levels.json at most every N ticks per instrument
    tick_counts: dict[str, int] = {sym: 0 for sym in INSTRUMENTS}

    log.info("Connecting to CME WebSocket: %s", CME_WS_URL)

    async for ws in websockets.connect(CME_WS_URL, ping_interval=20, ping_timeout=10):
        try:
            await _authenticate(ws)
            await _subscribe(ws)
            log.info("Listening for price data…")

            async for raw in ws:
                result = parse_cme_message(raw)
                if result is None:
                    continue

                symbol, price = result
                ts = datetime.now(timezone.utc)
                changed = states[symbol].on_tick(price, ts)

                tick_counts[symbol] += 1
                if changed or tick_counts[symbol] % write_every == 0:
                    save_levels(states)
                    tick_counts[symbol] = 0

        except websockets.ConnectionClosed as e:
            log.warning("Connection closed (%s) — reconnecting in 5s…", e)
            await asyncio.sleep(5)
        except Exception as e:
            log.error("Unexpected error: %s — reconnecting in 5s…", e)
            await asyncio.sleep(5)


def load_dotenv_if_present():
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


if __name__ == "__main__":
    load_dotenv_if_present()
    missing = [v for v in ("CME_WS_URL", "CME_USERNAME", "CME_PASSWORD") if not os.getenv(v)]
    if missing:
        sys.exit(f"Missing env vars: {', '.join(missing)}. Add them to .env")
    asyncio.run(run())
