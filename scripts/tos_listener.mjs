/**
 * tos_listener.mjs
 *
 * Connects to ThinkorSwim's WebSocket API using the tos-wsjson-client library
 * and populates data/levels.json with the same structure the pipeline expects.
 *
 * REPLACES: scripts/webhook_listener.py + TradingView Pine Script approach.
 * Everything downstream (fetch_sessions.py, run_pipeline.py, agents) is
 * unchanged — it reads the same data/levels.json format.
 *
 * WHAT IT DOES:
 *   1. Authenticates with your ThinkorSwim / Schwab credentials.
 *   2. Fetches 2 days of 1-minute bars (extended hours) for /NQ, /ES, /YM.
 *   3. Computes PDH/PDL, ONH/ONL, Asia range, London range from those bars.
 *   4. Subscribes to real-time quotes and updates PRICE_SNAPSHOT on every tick.
 *   5. Writes data/levels.json after each update.
 *
 * USAGE:
 *   node scripts/tos_listener.mjs
 *
 * REQUIRES (in .env):
 *   TOS_ACCESS_TOKEN   — from a previous login (preferred; valid 24h)
 *   TOS_REFRESH_TOKEN  — from a previous login
 *   OR
 *   TOS_USERNAME       — ThinkorSwim username (triggers browser OAuth flow)
 *   TOS_PASSWORD       — ThinkorSwim password
 *
 *   On first run with username/password, the script opens a browser for OAuth
 *   and saves the resulting TOS_ACCESS_TOKEN and TOS_REFRESH_TOKEN to .env
 *   automatically so subsequent runs skip the browser step.
 *
 * SESSION BOUNDARIES (all ET):
 *   RTH        09:30 – 16:00  → PDH / PDL (prior completed session)
 *   Overnight  18:00 – 09:30  → ONH / ONL
 *   Asia       19:00 – 03:00
 *   London     03:00 – 07:30
 *
 * FUTURES SYMBOLS:
 *   ThinkorSwim uses a slash prefix for continuous futures contracts:
 *     /NQ  — Nasdaq 100 E-mini (CME)
 *     /ES  — S&P 500 E-mini (CME)
 *     /YM  — Dow E-mini (CBOT)
 *   Update SYMBOLS below if you trade micro contracts (/MNQ, /MES, /MYM).
 */

import { RealWsJsonClient } from "tos-wsjson-client";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------
const __dirname = dirname(fileURLToPath(import.meta.url));
const PROJECT_ROOT = join(__dirname, "..");
const LEVELS_FILE = join(PROJECT_ROOT, "data", "levels.json");
const ENV_FILE = join(PROJECT_ROOT, ".env");

// Internal symbol → TOS futures symbol
const SYMBOLS = {
  NQ: "/NQ",
  ES: "/ES",
  YM: "/YM",
};

// ---------------------------------------------------------------------------
// .env loader (no external dependency)
// ---------------------------------------------------------------------------
function loadDotEnv() {
  if (!existsSync(ENV_FILE)) return;
  for (const line of readFileSync(ENV_FILE, "utf-8").split("\n")) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#") || !trimmed.includes("=")) continue;
    const [key, ...rest] = trimmed.split("=");
    process.env[key.trim()] ??= rest.join("=").trim().replace(/^['"]|['"]$/g, "");
  }
}

function saveTokensToDotEnv(accessToken, refreshToken) {
  let content = existsSync(ENV_FILE) ? readFileSync(ENV_FILE, "utf-8") : "";
  content = content
    .split("\n")
    .filter(
      (l) =>
        !l.startsWith("TOS_ACCESS_TOKEN=") && !l.startsWith("TOS_REFRESH_TOKEN=")
    )
    .join("\n")
    .trimEnd();
  content += `\nTOS_ACCESS_TOKEN=${accessToken}\nTOS_REFRESH_TOKEN=${refreshToken}\n`;
  writeFileSync(ENV_FILE, content);
  console.log("Saved TOS_ACCESS_TOKEN and TOS_REFRESH_TOKEN to .env");
}

// ---------------------------------------------------------------------------
// ET time helpers (no dependencies — uses Intl API)
// ---------------------------------------------------------------------------
function toET(date) {
  // Returns a plain Date whose local fields represent the ET equivalent
  return new Date(date.toLocaleString("en-US", { timeZone: "America/New_York" }));
}

function minutesOfDay(date) {
  const et = toET(date);
  return et.getHours() * 60 + et.getMinutes();
}

const T = (h, m) => h * 60 + m;

// Session windows in minutes-of-day (ET)
const RTH_START    = T(9, 30);
const RTH_END      = T(16, 0);
const ON_START     = T(18, 0);
const ON_END       = T(9, 30);   // next morning
const ASIA_START   = T(19, 0);
const ASIA_END     = T(3, 0);
const LONDON_START = T(3, 0);
const LONDON_END   = T(7, 30);

function inSession(mins, start, end) {
  if (start < end) return mins >= start && mins < end;
  return mins >= start || mins < end; // wraps midnight
}

// ---------------------------------------------------------------------------
// Session range computation from OHLC bars
//
// ADAPT: The bar shape below assumes the tos-wsjson-client chart() response
// includes { open, high, low, close, timestamp } per bar. Log a raw bar to
// console.log to confirm field names if levels come out wrong.
// ---------------------------------------------------------------------------
function computeLevelsFromBars(bars) {
  // Sort oldest → newest
  const sorted = [...bars].sort((a, b) => a.timestamp - b.timestamp);

  const now = new Date();
  const todayET = toET(now);
  todayET.setHours(0, 0, 0, 0);
  const yesterdayStart = new Date(todayET);
  yesterdayStart.setDate(yesterdayStart.getDate() - 1);

  let rthHigh = null, rthLow = null;
  let rthHighPrev = null, rthLowPrev = null; // yesterday's RTH → today's PDH/PDL
  let onHigh = null, onLow = null;
  let asiaHigh = null, asiaLow = null;
  let londonHigh = null, londonLow = null;

  let prevRTH = false;

  for (const bar of sorted) {
    const barDate = new Date(bar.timestamp);
    const mins = minutesOfDay(barDate);
    const barET = toET(barDate);

    const isToday = barET >= todayET;
    const isYesterday = barET >= yesterdayStart && barET < todayET;

    // Previous day RTH (yesterday 09:30-16:00) → PDH/PDL
    if (isYesterday && inSession(mins, RTH_START, RTH_END)) {
      rthHighPrev = rthHighPrev === null ? bar.high : Math.max(rthHighPrev, bar.high);
      rthLowPrev  = rthLowPrev  === null ? bar.low  : Math.min(rthLowPrev,  bar.low);
    }

    // Overnight session (crosses midnight: prev 18:00 → today 09:30)
    if (inSession(mins, ON_START, ON_END)) {
      onHigh = onHigh === null ? bar.high : Math.max(onHigh, bar.high);
      onLow  = onLow  === null ? bar.low  : Math.min(onLow,  bar.low);
    }

    // Asia session
    if (inSession(mins, ASIA_START, ASIA_END)) {
      asiaHigh = asiaHigh === null ? bar.high : Math.max(asiaHigh, bar.high);
      asiaLow  = asiaLow  === null ? bar.low  : Math.min(asiaLow,  bar.low);
    }

    // London session
    if (inSession(mins, LONDON_START, LONDON_END)) {
      londonHigh = londonHigh === null ? bar.high : Math.max(londonHigh, bar.high);
      londonLow  = londonLow  === null ? bar.low  : Math.min(londonLow,  bar.low);
    }
  }

  return {
    PDH:         rthHighPrev,
    PDL:         rthLowPrev,
    ONH:         onHigh,
    ONL:         onLow,
    ASIA_HIGH:   asiaHigh,
    ASIA_LOW:    asiaLow,
    LONDON_HIGH: londonHigh,
    LONDON_LOW:  londonLow,
  };
}

// ---------------------------------------------------------------------------
// Levels persistence
// ---------------------------------------------------------------------------
const levels = Object.fromEntries(Object.keys(SYMBOLS).map((sym) => [sym, {}]));

// ---------------------------------------------------------------------------
// MFA-aware OAuth flow
// Opens a browser, auto-fills username/password, then WAITS for you to
// complete MFA manually. Captures the OAuth code from the redirect URL.
// ---------------------------------------------------------------------------
async function getAuthCodeWithMfa(username, password) {
  const puppeteer = (await import("puppeteer-extra")).default;
  const { default: StealthPlugin } = await import("puppeteer-extra-plugin-stealth");
  puppeteer.use(StealthPlugin());

  const executablePath = process.env.PUPPETEER_EXECUTABLE_PATH || undefined;
  const browser = await puppeteer.launch({
    headless: false,
    executablePath,
    args: ["--no-sandbox", "--disable-setuid-sandbox"],
    userDataDir: "./puppeteer-data",
  });

  return new Promise(async (resolve, reject) => {
    const page = await browser.newPage();
    await page.setUserAgent(
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
    );
    await page.setViewport({ width: 800, height: 700 });
    await page.setRequestInterception(true);

    let oauthCode = null;

    page.on("request", async (request) => {
      const url = request.url();
      if (url.includes("trade.thinkorswim.com/oauth?code=")) {
        const urlObj = new URL(url);
        oauthCode = urlObj.searchParams.get("code");
        console.log("OAuth code captured — closing browser…");
        request.abort();
        await browser.close();
        resolve(oauthCode);
      } else {
        request.continue();
      }
    });

    browser.on("disconnected", () => {
      if (!oauthCode) reject(new Error("Browser closed before OAuth code was captured."));
    });

    console.log("Opening ThinkorSwim login…");
    await page.goto("https://trade.thinkorswim.com/", { waitUntil: "networkidle2" });
    await page.reload({ waitUntil: "networkidle2" });
    await new Promise((r) => setTimeout(r, 3000));

    // Auto-fill username
    const frames = page.frames();
    const loginFrame = frames.find((f) => f.url().includes("sws-gateway-nr.thinkorswim.com"));
    if (loginFrame) {
      const usernameInput = await loginFrame.$("#loginIdInput");
      if (usernameInput) {
        await usernameInput.type(username, { delay: 80 });
        await new Promise((r) => setTimeout(r, 1000));
        const continueBtn = await loginFrame.$("#continueBtn");
        if (continueBtn) await continueBtn.click();
        await new Promise((r) => setTimeout(r, 2000));

        // Auto-fill password
        const frames2 = page.frames();
        const passFrame = frames2.find((f) => f.url().includes("sws-gateway-nr.thinkorswim.com"));
        if (passFrame) {
          const passwordInput = await passFrame.$("#passwordInput");
          if (passwordInput) {
            await passwordInput.type(password, { delay: 80 });
            const continueBtn2 = await passFrame.$("#continueBtn");
            if (continueBtn2) await continueBtn2.click();
          }
        }
      }
    }

    console.log("⏳ Complete MFA in the browser window, then wait — the script will capture the token automatically.");
  });
}

function saveLevels() {
  mkdirSync(join(PROJECT_ROOT, "data"), { recursive: true });
  const output = {};
  for (const [sym, data] of Object.entries(levels)) {
    output[sym] = { ...data, last_updated: new Date().toISOString() };
  }
  writeFileSync(LEVELS_FILE, JSON.stringify(output, null, 2));
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------
async function run() {
  loadDotEnv();

  const accessToken  = process.env.TOS_ACCESS_TOKEN;
  const refreshToken = process.env.TOS_REFRESH_TOKEN;
  const username     = process.env.TOS_USERNAME;
  const password     = process.env.TOS_PASSWORD;

  if (!accessToken && !(username && password)) {
    console.error(
      "Add TOS_ACCESS_TOKEN + TOS_REFRESH_TOKEN (or TOS_USERNAME + TOS_PASSWORD) to .env"
    );
    process.exit(1);
  }

  const client = new RealWsJsonClient();

  if (accessToken && refreshToken) {
    console.log("Authenticating with saved token…");
    await client.authenticateWithAccessToken({ accessToken, refreshToken });
  } else {
    console.log("Authenticating via browser OAuth (opens browser)…");
    const authCode = await getAuthCodeWithMfa(username, password);
    console.log("Exchanging auth code with TOS WebSocket…");
    const timeout = new Promise((_, reject) =>
      setTimeout(() => reject(new Error("Auth code exchange timed out after 30s — code may have expired or WebSocket unreachable")), 30000)
    );
    await Promise.race([client.authenticateWithAuthCode(authCode), timeout]);
    console.log("Auth successful. Saving tokens…");
    saveTokensToDotEnv(client.accessToken, client.refreshToken);
  }

  console.log("Authenticated. Fetching historical bars…");

  // ---- Step 1: Fetch chart bars and compute session levels ---------------
  for (const [symbol, tosSymbol] of Object.entries(SYMBOLS)) {
    const bars = [];
    for await (const { body } of client.chart({
      symbol: tosSymbol,
      timeAggregation: "MINUTE",
      range: "DAY2",             // two days of 1-min bars
      includeExtendedHours: true,
    })) {
      // body may be a single bar or an array of bars depending on the response type.
      // ADAPT if the shape differs — log body here to inspect.
      if (Array.isArray(body)) {
        bars.push(...body);
      } else if (body?.candles) {
        bars.push(...body.candles);
      } else if (body?.open !== undefined) {
        bars.push(body);
      }
    }
    console.log(`  ${symbol}: got ${bars.length} bars`);
    Object.assign(levels[symbol], computeLevelsFromBars(bars));
  }

  saveLevels();
  console.log("Session levels written to data/levels.json");

  // ---- Step 2: Stream real-time quotes for PRICE_SNAPSHOT ----------------
  const tosSymbols = Object.values(SYMBOLS);
  const symbolReverse = Object.fromEntries(
    Object.entries(SYMBOLS).map(([k, v]) => [v, k])
  );

  console.log(`Streaming quotes for ${tosSymbols.join(", ")}…`);
  let tickCount = 0;

  for await (const { body } of client.quotes(tosSymbols)) {
    // body is an array of quote objects. Each has a 'symbol' and price fields.
    // ADAPT field names to match actual response — common TOS fields:
    //   body[n].symbol, body[n].lastPrice, body[n].last, body[n].mark
    const quotes = Array.isArray(body) ? body : [body];
    for (const quote of quotes) {
      const tosSymbol = quote.symbol;
      const symbol = symbolReverse[tosSymbol];
      if (!symbol) continue;

      // ADAPT: use whichever price field TOS sends (log quote to check)
      const price = quote.lastPrice ?? quote.last ?? quote.mark;
      if (price == null) continue;

      levels[symbol].PRICE_SNAPSHOT = price;

      // Check PDH/PDL taken
      if (levels[symbol].PDH != null && price >= levels[symbol].PDH && !levels[symbol].PDH_TAKEN) {
        levels[symbol].PDH_TAKEN = levels[symbol].PDH;
        console.log(`${symbol} PDH TAKEN at ${price}`);
      }
      if (levels[symbol].PDL != null && price <= levels[symbol].PDL && !levels[symbol].PDL_TAKEN) {
        levels[symbol].PDL_TAKEN = levels[symbol].PDL;
        console.log(`${symbol} PDL TAKEN at ${price}`);
      }
    }

    // Write every 10 ticks to avoid thrashing disk
    if (++tickCount % 10 === 0) {
      saveLevels();
    }
  }
}

run().catch((err) => {
  console.error("Fatal error:", err);
  process.exit(1);
});
