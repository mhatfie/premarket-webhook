"""
run_pipeline.py

Orchestrates the full pre-market checklist:
1. Loads levels — either from the Heroku webhook listener (if WEBHOOK_BASE_URL
   is set in .env) or from the local data/levels.json file.
2. Runs fetch_sessions.py and fetch_macro_calendar.py.
3. Calls the SMT Divergence agent.
4. Calls the Session Context agent.
5. Calls the Bias Writer agent with both outputs + macro calendar.
6. Prints and saves the final bias to data/bias.json.

USAGE (TradingView → Heroku webhook → run this locally each morning):
    python scripts/run_pipeline.py

REQUIRES in .env:
    ANTHROPIC_API_KEY    — Claude API key
    WEBHOOK_BASE_URL     — Heroku app URL, e.g. https://my-app.herokuapp.com
                           (omit to read from local data/levels.json instead)
"""

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import anthropic

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config.settings import LEVELS_FILE, SESSIONS_FILE, MACRO_FILE, BIAS_FILE, BASE_DIR

AGENTS_DIR = BASE_DIR / "agents"
MODEL = "claude-sonnet-4-6"


def run_fetch_scripts():
    scripts_dir = BASE_DIR / "scripts"
    for script_name in ["fetch_sessions.py", "fetch_macro_calendar.py"]:
        result = subprocess.run(
            [sys.executable, str(scripts_dir / script_name)],
            capture_output=True, text=True
        )
        print(result.stdout)
        if result.returncode != 0:
            print(f"WARNING: {script_name} exited with code {result.returncode}")
            print(result.stderr)


def load_json(path: Path, default=None):
    if not path.exists():
        return default if default is not None else {}
    with open(path, "r") as f:
        return json.load(f)


def call_agent(client: anthropic.Anthropic, agent_prompt_file: str, input_data: dict) -> dict:
    system_prompt = (AGENTS_DIR / agent_prompt_file).read_text()

    response = client.messages.create(
        model=MODEL,
        max_tokens=1000,
        system=system_prompt,
        messages=[{
            "role": "user",
            "content": json.dumps(input_data, indent=2)
        }]
    )

    text = "".join(block.text for block in response.content if block.type == "text")

    # Agents are instructed to return JSON only, but strip code fences defensively.
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("```")[1]
        if cleaned.startswith("json"):
            cleaned = cleaned[4:]
    cleaned = cleaned.strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        print(f"WARNING: {agent_prompt_file} did not return valid JSON. Raw output:")
        print(text)
        return {"error": "invalid_json_from_agent", "raw_output": text}


def load_dotenv_if_present():
    """Minimal .env loader, no external dependency. Looks for a .env file
    in the project root and sets any KEY=VALUE pairs into os.environ if
    not already set there. Lines starting with # are ignored."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def main():
    load_dotenv_if_present()

    print("=== Step 1: Refreshing session and macro data ===")
    run_fetch_scripts()

    webhook_base_url = os.environ.get("WEBHOOK_BASE_URL", "").rstrip("/")
    if webhook_base_url:
        print(f"Fetching levels from {webhook_base_url}/levels …")
        try:
            with urllib.request.urlopen(f"{webhook_base_url}/levels", timeout=10) as resp:
                levels = json.loads(resp.read())
        except Exception as exc:
            print(f"WARNING: Could not fetch remote levels ({exc}). Falling back to local file.")
            levels = load_json(LEVELS_FILE, default={})
    else:
        levels = load_json(LEVELS_FILE, default={})

    sessions = load_json(SESSIONS_FILE, default={})
    macro = load_json(MACRO_FILE, default={"fetch_failed": True, "upcoming_events": []})

    if not levels:
        print("\nNo levels data yet. Run scripts/enter_levels.py first to "
              "enter PDH/PDL/ONH/ONL and session range values.")
        sys.exit(1)

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from environment

    print("\n=== Step 2: SMT Divergence Agent ===")
    smt_result = call_agent(client, "smt_divergence_agent.md", levels)
    print(json.dumps(smt_result, indent=2))

    print("\n=== Step 3: Session Context Agent ===")
    session_input = {**sessions, "smt_divergence": smt_result}
    session_result = call_agent(client, "session_context_agent.md", session_input)
    print(json.dumps(session_result, indent=2))

    print("\n=== Step 4: Bias Writer Agent ===")
    bias_input = {
        "smt_divergence": smt_result,
        "session_context": session_result,
        "macro_calendar": macro,
        "levels": levels,
    }
    bias_result = call_agent(client, "bias_writer_agent.md", bias_input)
    print(json.dumps(bias_result, indent=2))

    BIAS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(BIAS_FILE, "w") as f:
        json.dump(bias_result, f, indent=2)

    print(f"\n=== Saved final bias to {BIAS_FILE} ===")

    status = bias_result.get("status")
    if status == "bias_written":
        print(f"\nBIAS: {bias_result.get('bias_sentence')}")
        print(f"Confirmation level: {bias_result.get('confirmation_level')}")
        print(f"Invalidation level: {bias_result.get('invalidation_level')}")
    elif status == "no_setup":
        print(f"\nNO SETUP: {bias_result.get('explanation')}")
    elif status == "macro_caution":
        print(f"\nMACRO CAUTION: {bias_result.get('macro_event_flagged')}")
        print(f"{bias_result.get('explanation')}")
    else:
        print("\nPipeline did not produce a recognized status. Check agent output above.")


if __name__ == "__main__":
    main()
