# Second-half Gemini Deep Think worker

The one-minute worker refreshes ESPN status for NFL, NBA, and CFB, then uses OpticOdds
`status=half` only as a secondary trigger when ESPN has no matching game state. OpticOdds
matches require the same league, normalized home/away names, and kickoff within 15 minutes;
fixtures older than four hours are rejected. ESPN always wins a disagreement. Eligible games
must have `sports.data.status = halftime`, start within two hours, and lack an existing
`second_half_deep_think_text`. Claiming atomically changes the game status to
`processing_deep_think`, while a PostgreSQL advisory lock also prevents overlapping cron runs.

## One-time setup

1. Install `requirements.txt` into `/Users/joe/git/betsy/.venv` and apply Django migrations.

   ```sh
   /Users/joe/git/betsy/.venv/bin/pip install -r requirements.txt
   /Users/joe/git/betsy/.venv/bin/python django/manage.py migrate
   ```
2. Run `./launch_gemini_chrome_profiles.sh` once. By default it creates three dedicated Chrome
   data directories; sign them into Joe, Joey, and Joseph and keep those processes running.
   The Chrome profiles found on this host are:

   - Joe: `/Users/joe/Library/Application Support/Google/Chrome/Profile 1`
   - Joey: `/Users/joe/Library/Application Support/Google/Chrome/Profile 2`
   - Joseph: `/Users/joe/Library/Application Support/Google/Chrome/Default`

   Those profiles share Chrome's protected default user-data root, so Chrome 152 will not expose
   remote debugging from them. The launcher therefore uses these automation-safe directories:

   - `/Users/joe/.betsy-gemini-chrome/Joe`
   - `/Users/joe/.betsy-gemini-chrome/Joey`
   - `/Users/joe/.betsy-gemini-chrome/Joseph`

   Sign in once in each automation profile. If another already-signed-in, non-default Chrome
   user-data directory exists, point the launcher at it instead:

   ```sh
   GEMINI_JOE_USER_DATA_DIR='/path/to/joe-chrome-data' \
   GEMINI_JOE_PROFILE_DIRECTORY='Default' \
   GEMINI_JOEY_USER_DATA_DIR='/path/to/joey-chrome-data' \
   GEMINI_JOSEPH_USER_DATA_DIR='/path/to/joseph-chrome-data' \
   ./launch_gemini_chrome_profiles.sh
   ```

   The optional `*_PROFILE_DIRECTORY` value selects a profile such as `Default` or `Profile 1`
   inside that user data directory. If a configured debugging port is already serving Chrome,
   the launcher reuses it instead of starting another process.

   Chrome 136 and newer deliberately ignore `--remote-debugging-port` when
   `--user-data-dir` points at the normal everyday Chrome data directory, so that directory
   cannot be reused directly. Use a non-default, automation-safe data directory instead; this
   is a [Chrome security restriction](https://developer.chrome.com/blog/remote-debugging-port/),
   not a Selenium limitation.
## Prediction Methodology & Imputed Baselines

The halftime engine uses an unsupervised predictive modeling approach rather than waiting on third-party live odds feeds or web searches:

1. **Imputed Mathematical Baselines:** Pregame closing totals, spreads, and moneylines from the initial game snapshot are combined with first-half scoring progression (1H total points and score margin). Baseline expectations for the second half and live game benchmarks are imputed directly (e.g. baseline 2H total ~ 50% of pregame total adjusted for 1H pace).
2. **Unsupervised Gemini Deep Think:** Gemini analyzes the 1H box score, yards per play, third-down rates, turnover luck, coaching halftime adjustment tendencies, tempo changes (trailing hurry-up vs leading conservative clock bleed), and fatigue/depth disparities.
3. **Actionable Threshold Recommendations:** Recommends specific value lines that represent positive expected value (e.g., *"Take 2H Under 21.5 (-110) or higher"* / *"Take 2H Spread at +3.5 or better"*).
4. **0–10 Confidence Scale:** Outputs a confidence rating from 0 to 10 based on data quality and subtlety of the edge.
5. **Full Analysis Duration & Slack Alerts:** The worker does not drop or skip Slack alerts after 15 minutes; it runs until Deep Think completes or errors, tracks the exact analysis time elapsed, and includes it directly in the Slack alert header (e.g. `⏱️ Analysis Time: 8m 45s`).

4. Verify all profiles without submitting a query:

   ```sh
   /Users/joe/git/betsy/.venv/bin/python second_half_deep_think.py --preflight
   ```

5. Run the Halftime Deep Think Watcher:
   - Via Django Management Command:
     ```sh
     /Users/joe/git/betsy/.venv/bin/python django/manage.py watch_halftime_deep_think
     ```
   - Or via root watcher script:
     ```sh
     /Users/joe/git/betsy/.venv/bin/python second_half_deep_think.py --watch
     ```
   - Automatically executed alongside scheduled game monitoring via `update_sicscore_gametime.py` during standard `run_all.py` cycles.

   The runner checks for NFL, CFB, and NBA games today. If games have placeholder `00:00:00` start times, it pauses for 15 minutes to allow `update_start_times` to populate kickoff/tipoff times. Once valid start times are gathered, it schedules 30-second polling windows beginning safely 1 hour post-kickoff for games entering halftime.

The default browser pool is:

- `Joe=127.0.0.1:9225:1`
- `Joey=127.0.0.1:9223:1`
- `Joseph=127.0.0.1:9224:2`

Override it with `GEMINI_CHROME_PROFILES`. The final number is the per-profile tab capacity.
For example:

```sh
GEMINI_CHROME_PROFILES='Joe=127.0.0.1:9225:1,Joey=127.0.0.1:9223:1,Joseph=127.0.0.1:9224:2'
```

Gemini polling begins after three minutes, runs every 60 seconds through minute 10, every
30 seconds through minute 15, then returns to every 60 seconds. When completed, results are posted
to Slack immediately with elapsed analysis time, regardless of duration.

## Safe checks

Print eligible games and prompts without changing the database or browser:

```sh
/Users/joe/git/betsy/.venv/bin/python second_half_deep_think.py --dry-run
```

Run one known live game for browser validation without requiring halftime:

```sh
/Users/joe/git/betsy/.venv/bin/python second_half_deep_think.py \
  --game-id SPORTS_DATA_ID --allow-in-progress --no-slack
```

