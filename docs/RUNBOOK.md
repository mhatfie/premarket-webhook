# Setup & Operations Runbook

## One-time setup

### Python environment
```
cd premarket-research
python3 -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### API key
Copy `.env.example` to `.env` and fill in your real key:
```
cp .env.example .env
```
Then edit `.env` and set `ANTHROPIC_API_KEY=sk-ant-...`. Never commit `.env`,
it's already in `.gitignore`.

---

## Daily Routine (run BEFORE 9:30 AM ET)

This workflow is fully manual on the data side, no webhooks, no tunnels.
You read the numbers off your TradingView chart (which has live CME data
via your add-on) and type them in.

### Step 1: Enter levels (9:13-9:20 ET, can run multiple times)
```
python scripts/enter_levels.py
```
You'll be walked through each instrument (NQ, ES, YM) and asked for:
- Previous Day High / Low (PDH / PDL)
- Overnight High / Low (ONH / ONL)
- Current price
- Asia session high / low
- London session high / low

Press Enter on any prompt to skip it (stored as null) if you don't have
that number yet, e.g. running this at 9:15 before the overnight session
has fully closed. Re-run the script later in the window and it will show
your previous entries as defaults, fill in what was missing, hit Enter
to keep the rest.

PDH_TAKEN / PDL_TAKEN flags are computed automatically from whether your
entered ONH/ONL crossed PDH/PDL, you don't type those in directly.

### Step 2: Run the pipeline (9:23+ ET, after levels are in)
```
python scripts/run_pipeline.py
```
This refreshes session-range classification and the macro calendar, then
runs the three agents in sequence. Output (one-sentence bias + confirmation/
invalidation levels, or "no setup" / "macro caution") prints to the
terminal and saves to `data/bias.json`.

You can re-run this as many times as you want before 9:30, it just re-reads
whatever is currently in `data/levels.json`.

### Step 3: Read the output, walk away from the screen if no setup
The pipeline will say either:
- A one-sentence bias + two levels (confirmation/invalidation), or
- "No SMT divergence detected" / "Macro event invalidates clean read" -
  in which case the playbook says don't force a trade.

---

## Known limitations

1. **You are the data source now.** Accuracy depends entirely on reading
   your TradingView chart correctly and typing the right numbers. There's
   no automated cross-check against a second feed.
2. **Macro calendar source is best-effort.** scripts/fetch_macro_calendar.py
   pulls from Forex Factory's internal JSON feed (undocumented, could
   change). If it fails, the pipeline still runs but flags
   macro_caution_unverified so the Bias Writer is appropriately cautious.
3. **This is not trade execution.** Nothing here places orders. It produces
   a written bias and two price levels for you to act on manually.
4. **Retired: webhook/tunnel automation.** An earlier version of this
   project used TradingView alert webhooks via a cloudflared tunnel to
   populate levels.json automatically. That approach is archived in
   `archive/` (webhook_listener.py.bak and the Pine Script) in case you
   want to revisit full automation later. The data file shape it produced
   is identical to what enter_levels.py produces now, so reviving it
   later wouldn't require changing fetch_sessions.py, the agents, or
   run_pipeline.py at all.
