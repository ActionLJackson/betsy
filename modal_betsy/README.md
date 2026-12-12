# Betsy on Modal — Modular Daily Routine + Hardened Gunicorn Web Server

This package deploys Betsy cleanly onto Modal (`joeyi711`) so **every part of the daily routine runs in its own isolated container** and the **Django + Gunicorn web server runs ephemerally with zero SSH attack surface**, full TLS, and multi-layer DDoS / SQLi / AI prompt-injection protection.

---

## 1. Incident Recovery Checklist (Compromised Azure VM)

Before cutting over DNS or uploading secrets to Modal:
1. **Do NOT reuse credentials that lived on the compromised Azure VM (`20.29.84.45`)**:
   - Rotate PostgreSQL password (and move/restore `sports` DB onto a clean managed PostgreSQL host like Neon, Supabase, or a fresh Azure Flexible Server / RDS with `sslmode=require`).
   - Rotate `DJANGO_SECRET_KEY` (handled automatically by `modal_betsy/create_secret.sh`).
   - Rotate Slack Bot Token, OpenAI/Gemini/Anthropic API keys, GitHub/Azure DevOps PATs, and Pikkit tokens.
   - Rotate all Betsy admin user passwords and clear active sessions (`python django/manage.py clearsessions`).
2. **Protect `master3` on GitHub**:
   - Enable Branch Protection on `master3` (disallow force-push / history rewrites, require signed commits or PRs).
   - Revoke any deploy keys or SSH keys that were on the Azure VM.

---

## 2. Architecture Overview

| Layer | Modal Primitive | Schedule / Concurrency | Responsibility |
|---|---|---|---|
| **Morning Seeding** | `cron_morning_seeding` | `7:00 AM ET` daily | Fans out `job_covers_morning`, `job_action_network_morning`, `job_pikkit_today`, `job_morning_grading`, `job_morning_housekeeping`, then `job_morning_reports` |
| **15-Min Data Feeds** | `cron_periodic_feeds` | `*/15 * * * *` ET | Fans out 10 isolated workers (`job_live_scores`, `job_covers_periodic`, `job_action_network_periodic`, `job_sbd_monitor`, `job_playerprops`, `job_sicscore`, `job_covers_referees`, `job_dk_props`, `job_pikkit_refresh`, `job_chao_monitor`) |
| **15-Min Scanners** | `cron_periodic_scanners` | `:04, :19, :34, :49` ET | Fans out `job_starting_soon_alerts`, `job_prop_and_ref_scanners`, `job_live_edge_scanners` after feeds finish |
| **Hourly Backfill** | `cron_hourly_maintenance` | `:30` every hour ET | Runs `job_pikkit_backfill` for unlinked upcoming games |
| **Web Hosting** | `web_server` (`@modal.web_server(8001)`) | 0–5 containers (set `MODAL_WEB_MIN_CONTAINERS=1` for zero cold start) | Hardened Gunicorn + Django (`DDoSProtectionMiddleware`, `WafSqlAndAiShieldMiddleware`, `IntelligentLoginBanMiddleware`, `django-axes`) |

> **Why 4 cron dispatchers?** Modal Starter limits accounts to 5 deployed cron jobs. Dispatchers fan out `.spawn()` calls so you still get **16 fully independent isolated workers** (own timeouts, retries, `max_containers=1` overlap guards, and per-job logs in Modal).

> **What still needs a residential/local Chrome browser (not Modal)?**
> VSiN/DK/Circa browser scraping (`bootstrap_dk_circa_tabs.py`, `update_dk_circa_browser.py`, `get_rxforum.py`) depends on a logged-in Chrome profile + CAPTCHA guard, and anything shelling out to local `agy` CLI stays on a clean local Mac Mini worker.

---

## 3. Deploy to Modal (`joeyi711`)

```bash
# 1. Authenticate Modal CLI locally (opens browser already logged into joeyi711)
pip install modal
modal token new

# 2. Create git-ignored .env.modal with freshly rotated secrets & TLS Postgres DSN
#    Then upload to Modal Secret `betsy-secrets`:
bash modal_betsy/create_secret.sh .env.modal

# 3. Deploy all 16 workers, 4 cron schedules, and the Gunicorn web server
modal deploy modal_betsy/app.py

# 4. Smoke-test one worker before cutover
modal run modal_betsy/app.py --job covers_periodic --dry-run
```

For zero cold starts on the web UI (keeps 1 warm container online):
```bash
MODAL_WEB_MIN_CONTAINERS=1 modal deploy modal_betsy/app.py
```

---

## 4. Point GoDaddy DNS (`betsy.gpt-bet.com`) to Modal Gunicorn

1. **Enable Custom Domain on deploy**:
   ```bash
   ENABLE_MODAL_CUSTOM_DOMAIN=1 MODAL_CUSTOM_DOMAINS=betsy.gpt-bet.com \
     MODAL_WEB_MIN_CONTAINERS=1 modal deploy modal_betsy/app.py
   ```
   Modal will output the exact CNAME target (and TXT ownership verification record, if required) for `betsy.gpt-bet.com`.

2. **Update GoDaddy DNS** (either automatically with `modal_betsy/godaddy_dns.py` or manually in GoDaddy DNS Manager):
   ```bash
   # Dry-run first (safe):
   python3 modal_betsy/godaddy_dns.py \
     --domain gpt-bet.com \
     --name betsy \
     --cname <modal-cname-target>

   # Apply live (removes any old A record pointing at 20.29.84.45 and sets CNAME):
   GODADDY_API_KEY=... GODADDY_API_SECRET=... \
   python3 modal_betsy/godaddy_dns.py \
     --domain gpt-bet.com \
     --name betsy \
     --cname <modal-cname-target> \
     --apply
   ```
   > **Recommended Extra Edge Layer**: If you want L3/L4 network DDoS + Managed WAF in front of Modal's Gunicorn, proxy `betsy.gpt-bet.com` through Cloudflare (Full Strict SSL) pointing CNAME -> Modal's endpoint.
