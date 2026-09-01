# Second-half Gemini Deep Think worker

The one-minute worker refreshes ESPN status for NFL, NBA, and CFB, selects games whose
`sports.data.status` is exactly `halftime` and whose start is within two hours, and ignores
games that already have `second_half_deep_think_text`. A PostgreSQL advisory lock prevents
overlapping cron runs.

## One-time setup

1. Install `requirements.txt` into `/Users/joe/git/betsy/.venv` and apply Django migrations.

   ```sh
   /Users/joe/git/betsy/.venv/bin/pip install -r requirements.txt
   /Users/joe/git/betsy/.venv/bin/python django/manage.py migrate
   ```
2. Run `./launch_gemini_chrome_profiles.sh` once. By default it creates three dedicated Chrome
   data directories; sign them into Joe, Joey, and Joseph and keep those processes running.
   If you already have non-default Chrome data directories with those sessions, point the
   launcher at them instead:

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
3. Verify all profiles without submitting a query:

   ```sh
   /Users/joe/git/betsy/.venv/bin/python second_half_deep_think.py --preflight
   ```

4. Install `halftime-deep-think.cron` in the host crontab after the PR is merged into
   `/Users/joe/git/betsy`.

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
30 seconds through minute 15, then returns to every 60 seconds. Results completed more than
15 minutes after halftime was detected are saved but deliberately not posted to Slack.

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
