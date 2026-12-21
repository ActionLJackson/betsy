# Betsy on Modal — Zero-Internet-Exposure Workers + Private Tailscale Django Portal

This package deploys Betsy onto Modal (`joeyi711`) with **ZERO public internet exposure**:
* Every daily routine feed & alert scanner runs in its own isolated serverless container and posts alerts to Slack.
* **No `@modal.web_server`, no `@modal.fastapi_endpoint`, no Cloudflare, no public `.modal.run` URL, and no public DNS.**
* When you want to dig deeper into the Django site, Betsy runs Gunicorn bound strictly to `127.0.0.1:8001` inside Modal and publishes it **exclusively to your private Tailscale tailnet** via `tailscale serve` (never `funnel`).

---

## 1. Architecture Overview

| Layer | Modal Primitive | Schedule / Exposure | Responsibility |
|---|---|---|---|
| **Morning Seeding** | `cron_morning_seeding` | `7:00 AM ET` daily · **Private** | Fans out `job_covers_morning`, `job_action_network_morning`, `job_pikkit_today`, `job_morning_grading`, `job_morning_housekeeping`, then `job_morning_reports` |
| **15-Min Data Feeds** | `cron_periodic_feeds` | `*/15 * * * *` ET · **Private** | Fans out 10 isolated workers (`job_live_scores`, `job_covers_periodic`, `job_action_network_periodic`, `job_sbd_monitor`, `job_playerprops`, `job_sicscore`, `job_covers_referees`, `job_dk_props`, `job_pikkit_refresh`, `job_chao_monitor`) |
| **15-Min Scanners** | `cron_periodic_scanners` | `:04, :19, :34, :49` ET · **Private** | Fans out `job_starting_soon_alerts`, `job_prop_and_ref_scanners`, `job_live_edge_scanners` after feeds finish |
| **Hourly Backfill** | `cron_hourly_maintenance` | `:30` every hour ET · **Private** | Runs `job_pikkit_backfill` for unlinked upcoming games |
| **On-Demand Django + Git Portal** | `job_tailscale_portal` | On-demand CLI · **Tailnet-Only ($0 idle)** | Spins up loopback Gunicorn (`:8001` -> Tailnet `:443`) + Private Git Smart HTTP (`:8002` -> Tailnet `:8443`), then logs out cleanly |
| **Always-On Django + Git Portal** | `TailscalePortal` (`@app.cls`) | Optional `MODAL_TAILSCALE_ALWAYS_ON=1` · **Tailnet-Only** | Keeps 1 private Tailnet container warm (`0.5 CPU / 1 GiB`, fits inside Modal's $30/mo Starter free credits) serving both Django and Private Git |
| **Private Modal Git Server** | `betsy-git-repos` Volume + `job_git_receive_bundle` + `job_git_server` | Persistent Volume (`/vol/git/betsy.git`) · **Private** | Stores your bare `master3` repo on Modal; every worker reloads `/vol/git/betsy.git` automatically before running |

> **Why zero internet exposure?**
> * Zero public Modal HTTP endpoints (`modal app info betsy-daily-routine` shows **0 Web Functions**).
> * Gunicorn binds strictly to `127.0.0.1:8001`.
> * `tailscaled` runs in `--tun=userspace-networking --state=mem:` with `--ssh=false --accept-routes=false`.
> * `tailscale serve` (never `funnel`) encrypts all traffic over WireGuard and only allows devices authenticated to your Tailnet.

---

## 2. One-Time Tailscale Setup (2 Minutes)

1. **Install Tailscale** on your Mac (`brew install --cask tailscale` or App Store) and iPhone (App Store) and sign in.
2. **Enable MagicDNS + HTTPS Certificates** (for clean `https://betsy-modal.<your-tailnet>.ts.net` URLs):
   * Open Tailscale Admin Console -> **DNS** -> enable **MagicDNS** and **HTTPS Certificates**.
3. **Create a Reusable + Ephemeral Auth Key**:
   * Open Tailscale Admin Console -> **Settings -> Keys -> Generate auth key**.
   * Check **Reusable** and **Ephemeral** (ephemeral auto-cleans the node when the container stops).
   * Copy the `tskey-auth-...` key.
4. **Add `TAILSCALE_AUTHKEY` (and Slack tokens) to `.env.modal` and sync `betsy-secrets`**:
   ```bash
   # In .env.modal (git-ignored, chmod 600):
   TAILSCALE_AUTHKEY="tskey-auth-..."
   TAILSCALE_HOSTNAME="betsy-modal"
   # Optional: point Slack alert links to your private MagicDNS URL:
   # BETSY_BASE_URL="https://betsy-modal.<your-tailnet>.ts.net"
   # PICKALERTS_SLACK_TOKEN="xoxb-..."

   bash modal_betsy/create_secret.sh .env.modal
   ```

---

## 3. Deploy & Use (`joeyi711`)

### Deploy workers with ZERO public endpoints (on-demand portal = $0 idle):
```bash
modal deploy modal_betsy/app.py --profile joeyi711
```

### Open the private Django portal on demand (after a Slack alert):
```bash
MODAL_PROFILE=joeyi711 .venv/bin/modal run modal_betsy/app.py --job portal --minutes 120
```
Modal prints your private URL (e.g. `https://betsy-modal.<your-tailnet>.ts.net/betsy/`). Open it from your Mac or iPhone while Tailscale is on; press `Ctrl-C` (or let the timer expire) to tear it down and log out of Tailscale.

### Optional: Always-On Private Tailscale Portal (1-tap Slack links on Mac & iPhone):
```bash
MODAL_TAILSCALE_ALWAYS_ON=1 modal deploy modal_betsy/app.py --profile joeyi711

# Check portal status & MagicDNS URL anytime:
MODAL_PROFILE=joeyi711 .venv/bin/modal run modal_betsy/app.py --job portal_status
```

### Push Code to Your Private Modal Git Server (Auto-Syncs All Workers!)
Every Modal worker mounts `betsy-git-repos` at `/vol/git` and checks out the latest `master3` from `/vol/git/betsy.git` automatically before running — no GitHub, no Azure DevOps, and no image rebuild required for code-only updates.

**Option A — Push via Modal CLI (works immediately, even without Tailscale):**
```bash
bash modal_betsy/push_to_modal_git.sh master3
# Check remote HEAD on Modal:
MODAL_PROFILE=joeyi711 .venv/bin/modal run modal_betsy/app.py --job git_status
```

**Option B — Standard `git push` over Private Tailscale (`git-http-backend`):**
When `TailscalePortal` (or `--job git_server`) is running on your Tailnet:
```bash
git remote add modal https://betsy:<BETSY_GIT_TOKEN>@betsy-modal.<your-tailnet>.ts.net:8443/betsy.git
git push modal master3
```
*(Set `BETSY_GIT_TOKEN` in `.env.modal` and run `bash modal_betsy/create_secret.sh .env.modal` to require HTTP Basic Auth on top of Tailscale WireGuard.)*

### Verify Zero Public Exposure Anytime:
```bash
modal app info betsy-daily-routine --profile joeyi711
# Confirm NO function says "Web Function" or shows a *.modal.run URL.
```
