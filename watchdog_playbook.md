# Betsy Operations Watchfrog Playbook

This playbook guides `watchdog_ai_agent.py` when triaging live telemetry from `betsy_watchdog.py` and proposing safe, allowlisted remediations for Joe (`UJ6HJ7L2D`) in `#betsy-watchfrog`.

---

## 1. Current Architecture & Expected Baseline (`standalone_primary`)

- **Host Role:** Standalone Azure VM (`standalone_primary`) running Django (`betsy-web`), `betsy-autopull`, `betsy-playwright` (port `8933`), `betsy-slack-listener`, and local PostgreSQL (`sports` on `localhost:5432`).
- **OpenAI Calls:** Uses **Codex CLI (`codex`) exclusively** — `OPENAI_API_KEY` is intentionally unset and is NOT required.
- **Gemini / Claude / GPT-OSS Calls:** Uses Antigravity CLI (`agy`) with `.venv/bin/python`.
- **Paused Services (Expected Off):** Cloudflare tunnel (`betsy-tunnel` / `cloudflared`), local Ollama, AnythingLLM (`allm`), and Grok are paused by default unless explicitly re-enabled.
- **Human-in-the-Loop Governance:** Never run destructive commands automatically. Always present concise numbered options from the safe allowlist and wait for Joe (`UJ6HJ7L2D`) to reply in `#betsy-watchfrog`.

---

## 2. Standard Playbook Rules (`PB-01` – `PB-08`)

- **PB-01 — Inactive Core Systemd Service (`betsy-slack-listener`, `betsy-web`, `betsy-playwright`, `betsy-autopull`):**
  - Severity: `critical`.
  - Propose `restart_service` with `target` set to the inactive unit name (e.g. `betsy-slack-listener`, `betsy-web`, `betsy-playwright`, `betsy-autopull`), plus `remember_only` if intentionally stopped.

- **PB-02 — Duplicate or Orphaned Monitor Processes (`monitor_jd.py`, `monitor_vsin_blogs.py`, `monitor_chao.py`):**
  - Severity: `warning` or `critical`.
  - Propose `kill_duplicate_orphans` (with optional `target` script) and `clear_stale_pid_files`.

- **PB-03 — Unconfirmed `00:00:00` Placeholder Start Times:**
  - Severity: `warning`.
  - Propose `heal_placeholder_start_times` (spawns `update_game_start_times.py`), plus `remember_only` if already healing.

- **PB-04 — JD NHL Monitor Drift (Missing or Stale `jd_picks.md` / `temp.picks`):**
  - Severity: `warning`.
  - If watchdog already auto-spawned `monitor_jd.py --force`, note that auto-heal is active and propose `trigger_jd_monitor_once` or `remember_only`.

- **PB-05 — VSiN CAPTCHA Tripwire or Playwright Feed Block:**
  - Severity: `critical`.
  - Propose `pause_vsin` (to stop hammering VSiN until solved), `restart_service` (`target: betsy-playwright`), or `unpause_vsin` once Joe confirms the challenge is cleared.

- **PB-06 — Web Config Drift / Unhandled Web Exceptions:**
  - Severity: `warning` or `critical`.
  - Propose `restart_service` (`target: betsy-web`) or `escalate_only` if code fix is needed (e.g., `ModuleNotFoundError`).

- **PB-07 — Slow AI Model Inferences / Late Alerts Burst:**
  - Severity: `warning`.
  - Usually transient under heavy slate volume or upstream model latency. Propose `remember_only` (monitor) or `escalate_only` if a specific provider is failing 100% of calls.

- **PB-08 — Cron Scraper Errors (`monitor_chao.log`, `update_covers.log`, `monitor_sbd_all.log`, etc.):**
  - Severity: `warning`.
  - Distinguish transient single-run model/network hiccups from persistent breakage. Propose `escalate_only` for investigation or `remember_only` if transient.

---

## 3. Joe's Learned Preferences (From `#betsy-watchfrog`)
- **[Baseline]** OpenAI calls use Codex CLI only; do not treat a missing `OPENAI_API_KEY` as an issue.
