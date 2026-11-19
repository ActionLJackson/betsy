# AWS Guidance

- Prefer the AWS MCP Server for AWS interactions — it provides sandboxed
  execution, observability, and audit logging. If unavailable, use the
  AWS CLI directly.
- Before starting a task, check whether a relevant AWS skill is available.
  Load the skill with `retrieve_skill` and prefer its guidance over
  general knowledge.
- When uncertain about specific AWS details (API parameters, permissions,
  limits, error codes), verify against documentation rather than guessing.
  State uncertainty explicitly if you cannot confirm.
- When creating infrastructure, prefer infrastructure-as-code (AWS CDK or
  CloudFormation) over direct CLI commands.
- When working with infrastructure, follow AWS Well-Architected Framework
  principles.
- Do not use em dashes in AWS resource names or descriptions. Use
  hyphens instead.

## Secret Safety

- MUST load the `aws-secrets-manager` skill first for any secret,
  credential, API key, token, or password task. MUST NOT call
  `secretsmanager get-secret-value` or `batch-get-secret-value`, and MUST
  NOT hit the Secrets Manager Agent daemon directly. MUST use
  `{{resolve:secretsmanager:secret-id:SecretString:json-key}}` with
  `asm-exec` so the secret resolves at runtime without entering context.

# Execution Environments, Python Virtualenvs & PostgreSQL

## 1. Remote Host (`betsy` Lightsail Instance)
- **Virtualenv Path**: The dedicated virtual environment on `betsy` is **ALWAYS** at `/home/ubuntu/git/betsy/.venv/bin/python`.
- **CRITICAL**: **NEVER** run bare system `python3` or `/usr/bin/python3` on `betsy`! System Python lacks installed project dependencies (`psycopg2`, `requests`, `bs4`, `selenium`, etc.).
- When running commands via SSH on `betsy`:
  `ssh betsy "/home/ubuntu/git/betsy/.venv/bin/python /home/ubuntu/git/betsy/<script_name>.py ..."`
- Remote PostgreSQL runs locally on `betsy` at port 5432, database `sports`, user `postgres`.

## 2. Local Host (Mac Development Workspace)
- **Repo Directory**: `/Users/joe/git/betsy`
- **Python / DB Driver**: Uses Python 3 with `psycopg2` / `psycopg2-binary`.
- **Database Connection**: `SPORTS_DB_DSN="dbname='sports' user='postgres' host='localhost' port='5432'"`

---

# Betsy Operations & System Health Guidance

- When the user asks "How's betsy doing?", "Check betsy status", or asks about system health, performance, late alerts, or cron pipeline status:
  - Query the remote Betsy watchdog summary on Lightsail:
    - Via persistent SSH session: `ssh betsy "/home/ubuntu/git/betsy/.venv/bin/python /home/ubuntu/git/betsy/betsy_watchdog.py --summary"` (utilizes persistent multiplexed socket `~/.ssh/sockets/`).
    - Or via API: `curl -s http://127.0.0.1:8001/api/ops/status/`.
  - Present a clean, structured executive dashboard covering:
    1. **System Load & Capacity** (RAM, Swap, CPU load, Postgres connection count).
    2. **Model Pipeline & Late Alerts** (identifying any models taking >120s or alerts completing after kickoff).
    3. **Cron Loops & Services** (`betsy-web`, `betsy-autopull`, monitor script logs).
    4. **Web Endpoint Health & Latency**.
    5. **Actionable Recommendations** for any active bottlenecks.

---

# Orchestration Architecture & Cron Pipeline

`run_all.py` orchestrates Betsy's background processing:

## 1. Morning Seeding Routine (7:00 AM - 7:15 AM EST or `--force-morning`)
- `update_covers.py --days 2`: First choice at 7:00 AM to seed `sports.data` with canonical team names and verified match start times (`start_time_confirmed = TRUE`) across `NHL`, `NBA`, `CBB`, `NFL`, `CFB`, `MLB`, and `WNBA` from `https://www.covers.com/sports/<league>/matchups`, plus pre-game Normal & Top 10% consensus splits from `https://contests.covers.com/consensus`.
- `bootstrap_dk_circa_tabs.py`: Refreshes main DK & Circa browser tabs, seeds games from view=all Other Leagues, Soccer, Tennis.
- `pikkit_get_today.py`: Pulls today's Pikkit events and links them.
- Morning housekeeping: `pikkit_backfill_search.py`, `archive_unlinked_tennis.py`, `archive_splits.py`.
- Morning scoring finalization & grading: `update_live_scores.py --yesterday`.
- Morning alerts recap: `morning_alert_summary.py`.

## 2. 15-Minute Periodic Tasks (Run Concurrently in Parallel)
- `update_covers.py --days 2`: Updates Covers pre-game Normal & Top 10% consensus % and raw pick counts (`tickets_covers*`, `top10_covers*`, `picks_covers*`, `top10_picks_covers*`), live game clock/period (`live_clock`), and live `"Trending to"` total projections (`trending_to`, `trending_total`).
- `update_game_start_times.py`: Syncs start times from primary book feeds.
- `update_dk_circa_browser.py`: Canonical DK & Circa handle and ticket percentages.
- `monitor_sbd_all.py`: SportsBettingDime consensus splits and SBD IDs.
- `update_playerprops_splits.py --days 3`: PlayerProps.ai public splits and 12:00 AM start time resolver.
- `update_sicscore_gametime.py`: Team health grades and SICScore injury metrics.
- `update_live_scores.py --only-started`: Live scores, statuses, Covers live `"Trending to"`, and live in-play betting alerts.
- `monitor_jd.py`: JD consensus signal monitoring.
- Background asynchronous jobs: `pikkit_refresh_event.py`, `get_rxforum.py`.

## 3. End-of-Cycle
- `check_starting_soon_alerts.py`: Evaluates model predictions and decision trees for upcoming games (<45 min to kickoff).

---

# Start Date Rules & 12:00 AM (`00:00:00`) Placeholder Resolution

1. **12:00 AM is a Placeholder, Not a Real Kickoff**:
   - When games are initially ingested from DraftKings or VSiN before official match times are announced, `date` is set to `YYYY-MM-DD 00:00:00` (12:00 AM midnight) and `start_time_confirmed = FALSE`.
   - Professional and college matches virtually never start at midnight Eastern. Any match with `date::time = '00:00:00'` or `start_time_confirmed IS NOT TRUE` is considered to have a **missing/unconfirmed start time**.
2. **Auto-Resolution by Data Ingestion Pipelines**:
   - Any pipeline (`update_playerprops_splits.py`, `update_game_start_times.py`, `update_live_scores.py`, `pikkit_probe_event_range.py`) that matches a game and receives a verified non-midnight start time (`game_time::time != '00:00:00'`) **MUST**:
     1. Update `date = verified_game_time`.
     2. Set `start_time_confirmed = TRUE`.
   - Never overwrite an already confirmed, non-midnight start time (`start_time_confirmed IS TRUE`) unless explicitly instructed or handling official schedule delays.

## Golden Ingestion Rule
1. **Single Source of Truth for New Games**:
   - `update_dk_circa_browser.py` is the **ONLY** script permitted to `INSERT` / `UPSERT` new games into `sports.data`.
   - New game entries on the board are always seeded from DraftKings and Circa Sports.
2. **SharpAPI is UPDATE Only (BetMGM Splits, Juice & Live Lines)**:
   - **NEVER** use `INSERT` with SharpAPI.
   - **Do NOT update DraftKings or Circa splits from SharpAPI** — the VSiN browser feed via `update_dk_circa_browser.py` is the canonical source for DK/Circa handle and ticket percentages.
   - SharpAPI scripts (`update_sharpapi_splits.py`) strictly:
     - Update **BetMGM splits** (`tickets_mgm`, `cash_mgm`, `tickets_mgm_ml`, `cash_mgm_ml`, `tickets_mgm_t`, `cash_mgm_t`, `line_spread_mgm`, `line_moneyline_mgm`, `line_total_mgm`).
     - Enrich **juice for sides and totals** (`juice_spread_dk`, `juice_total_dk`, `juice_spread_mgm`, `juice_total_mgm`, and generic `juice_spread`, `juice_total`, `juice_moneyline`).
     - Populate **real-time live in-play lines** (`live_spread`, `live_spread_juice`, `live_total`, `live_total_juice`, `live_moneyline`, `live_odds_book`) via `/api/v1/odds?is_live=true`.
     - Record `sharpapi_id` to link matches.
   - **Live scoring** is handled by `update_live_scores.py` (MLB StatsAPI, ESPN Scoreboard API, SBD, SofaScore), as the SharpAPI account Pro tier does not include the Game State add-on.
3. **All Other Scrapers & Monitors are UPDATE Only**:
   - `pikkit_get_today.py` and `pikkit_refresh_event.py` must only `UPDATE` existing rows (no `--upsert` game seeding).
   - `update_live_scores.py`, `monitor_sbd_all.py`, and `update_sicscore_gametime.py` must strictly `UPDATE` existing games.
   - Tennis without `pk_id` is moved to `sports.tennis` via UPSERT on `(home_team, away_team, date)`.
   - Exception (restore, not seeding): when `pikkit_get_today.py` or `pikkit_splits/import_to_pgsql.py` (via `pikkit_get_league.py`) finds a Pikkit tennis event matching an archived `sports.tennis` row, it moves that row back into `sports.data` (`archive_unlinked_tennis.restore_archived_tennis_game`) and then UPDATEs `pk_id`/splits. Pikkit still never creates brand-new games, except:
   - Exception (NBA preseason seeding): DraftKings/VSiN never list NBA preseason games, so `pikkit_get_today.py` INSERTs unmatched NBA games dated inside `NBA_PRESEASON_START` .. `NBA_REGULAR_SEASON_START` (env-overridable; 2026: Oct 1 - Oct 19) using board nicknames (`pikkit_get_today.is_nba_preseason`, `apply_board_team_nicknames`). Re-runs match by `pk_id`, so this never duplicates.

---

## Schema Reference: `sports` and `temp` Databases

### 1. `sports.data` (Primary Board & Market Intelligence Table)
Stores all scheduled, live, and final matches along with betting splits, odds, juice, scores, and status.

* **Primary Key & Unique Constraints**:
  - `id`: `integer` (Primary Key, sequence `sports.data_id_seq`)
  - `(home_team, away_team, date)`: `UNIQUE` constraint
  - `(rot, date)`: `UNIQUE` constraint (when rot is not null)
* **Core Match Identifiers & Metadata**:
  - `id` (int PK), `rot` (int), `sport` (text: MLB, CFB, NFL, NBA, NHL, WNBA, CBB, TEN, SOC, UFC)
  - `date` (timestamp without tz, Eastern Time / EST)
  - `home_team` (text), `away_team` (text)
  - `status` (text: 'upcoming', 'notstarted', 'inprogress', 'halftime', 'finished', 'closed')
  - `status_updated_at` (timestamptz)
  - `start_time_confirmed` (boolean default false)
  - `is_final` (boolean default false), `is_overtime` (boolean default false)
  - `home_score` (numeric(6,2)), `away_score` (numeric(6,2))
  - `home_reg_score` (int), `away_reg_score` (int)
  - `created_at` (timestamptz default CURRENT_TIMESTAMP), `modified_at` (timestamptz default CURRENT_TIMESTAMP)
* **Bookmaker External Identifiers**:
  - `dk_id` (text: DraftKings event code, e.g. `20260927NFL00038`)
  - `pk_id` (text: Pikkit event hex ID, e.g. `6a3df951814e5aaec5fd8b2f`)
  - `sbd_id` (text: SportsBettingDime event ID)
  - `sharpapi_id` (varchar(128): SharpAPI event ID, e.g. `nfl_bengals_steelers_2026-09-27_b2`)
  - `sr_id` (text: Sportradar event ID)
  - `pg_game_id` (int: Pointspreads.com game ID)
* **DraftKings Splits, Lines & Juice**:
  - Spread: `tickets_dk` (int %), `cash_dk` (int %), `line_spread_dk` (float), `juice_spread_dk` (int)
  - Moneyline: `tickets_dk_ml` (int %), `cash_dk_ml` (int %), `line_moneyline_dk` (float)
  - Total: `tickets_dk_t` (int %), `cash_dk_t` (int %), `line_total_dk` (float), `juice_total_dk` (int)
* **Circa Sports Splits, Lines & Juice**:
  - Spread: `tickets_circa` (numeric %), `cash_circa` (numeric %), `juice_spread_circa` (int)
  - Moneyline: `tickets_circa_ml` (numeric %), `cash_circa_ml` (numeric %)
  - Total: `tickets_circa_t` (numeric %), `cash_circa_t` (numeric %), `juice_total_circa` (int)
* **BetMGM Splits, Lines & Juice**:
  - Spread: `tickets_mgm` (int %), `cash_mgm` (int %), `line_spread_mgm` (float), `juice_spread_mgm` (int)
  - Moneyline: `tickets_mgm_ml` (int %), `cash_mgm_ml` (int %), `line_moneyline_mgm` (float), `juice_moneyline_mgm` (int)
  - Total: `tickets_mgm_t` (int %), `cash_mgm_t` (int %), `line_total_mgm` (float), `juice_total_mgm` (int)
* **Pikkit Public Handle, Bets & Line Movement**:
  - Splits: `tickets_pk` (int %), `cash_pk` (int %), `tickets_pk_ml` (int %), `cash_pk_ml` (int %), `tickets_pk_t` (int %), `cash_pk_t` (int %)
  - Volume: `total_wagered_pk` (float, USD handle), `num_bets_pk` (int, bet slip count)
  - Closing Lines: `close_spread_pk` (float), `close_ml_pk` (float), `close_total_pk` (float)
  - Line Movement: `lm_spread_change_pk` (float), `lm_ml_change_pk` (float), `lm_total_change_pk` (float)
    - Stored as ORIENTED PERCENT, 1 decimal: spread/ML `+` = moved toward HOME, `-` = toward AWAY; total `+` = toward OVER, `-` = toward UNDER (e.g. `24.3`).
    - Pikkit's raw `line_movement.<market>.change` is a fraction of the tracked (underdog / Over) outcome's price, so its sign is side-dependent. Every writer MUST go through `pikkit_lm.oriented_line_movement_pct` (or `oriented_line_movement_fractions` for CSVs, which importers multiply by 100). Migrated 2026-10-06 (`migrations/migrate_lm_oriented_pct.py`, audit table `temp.lm_migration`).
* **SportsBettingDime Splits**:
  - `tickets_sbd` (numeric %), `cash_sbd` (numeric %)
  - `tickets_sbd_ml` (numeric %), `cash_sbd_ml` (numeric %)
  - `tickets_sbd_t` (numeric %), `cash_sbd_t` (numeric %)
* **PlayerProps.ai Splits & Start Time Resolver**:
  - Populated every 15 min via `update_playerprops_splits.py --days 3`.
  - Splits: `tickets_pp` (int %), `cash_pp` (int %), `tickets_pp_ml` (int %), `cash_pp_ml` (int %), `tickets_pp_t` (int %), `cash_pp_t` (int %)
  - Auto-resolves unconfirmed `12:00 AM` (`00:00:00`) start dates to verified match times (`date = verified_time`, `start_time_confirmed = TRUE`).
* **Covers.com Consensus (Normal & Top 10%), Raw Picks & Live "Trending to" Telemetry**:
  - Populated via `update_covers.py` (stored in `sports.data` and `data_lake/covers/`; consensus splits are for the data lake and not displayed as a split source on the board, while `live_clock` and `trending_to` are displayed with the live score on the board).
  - Identifiers & Links: `covers_id` (text), `covers_contest_id` (text), `covers_matchup_url` (text)
  - Normal Consensus % (Away % for side/ML, Over % for total): `tickets_covers`, `tickets_covers_t`, `tickets_covers_ml` (int %)
  - Top 10% Consensus %: `top10_covers`, `top10_covers_t`, `top10_covers_ml` (int %)
  - Raw Pick Counts: `picks_covers`, `picks_covers_t`, `picks_covers_ml`, `top10_picks_covers`, `top10_picks_covers_t`, `top10_picks_covers_ml` (int)
  - Live In-Game Telemetry: `live_clock` (text, e.g. `'4th • 08:21'`), `trending_total` (float, e.g. `263.0`), `trending_to` (text, e.g. `'Trending to 263 (o236)'`), `covers_cover_by` (text)
* **Generic Juice & Live Odds**:
  - `juice_spread`, `juice_total`, `juice_moneyline` (int)
  - `live_spread` (float), `live_spread_juice` (int), `live_total` (float), `live_total_juice` (int), `live_moneyline` (float)
  - `live_odds_book` (text), `live_odds_updated_at` (timestamptz)

---

### 2. `sports.tennis` (Unlinked Tennis Archive Table)
Exact structural clone of `sports.data`.
* Purpose: Receives tennis matches from `sports.data` that lack `pk_id`, keeping the active board uncluttered.
* Insertion Rule: Handled via `archive_unlinked_tennis.py` with:
  ```sql
  INSERT INTO sports.tennis AS t ... ON CONFLICT (home_team, away_team, date) DO UPDATE SET ...
  ```

---

### 3. `sports.splits_features` (Microstructure Feature Store)
Populated by `sync_splits_lake_and_features.py` and `compute_splits_features.py` from DuckDB Parquet lake snapshots.
* **Primary Key**: `game_id` (references `sports.data.id`)
* **Columns**:
  - `game_id` (int PK), `sport` (varchar), `game_date` (timestamp)
  - `total_volume` (float), `log_volume` (float), `num_bets` (int), `avg_bet_size` (float), `sport_volume_decile` (int 1-10)
  - Line Velocities: `velocity_sp_gap_30m`, `velocity_sp_gap_2h`, `velocity_sp_gap_open_close` (float)
  - Moneyline Velocities: `velocity_ml_gap_30m`, `velocity_ml_gap_2h`, `velocity_ml_gap_open_close` (float)
  - Total Velocities: `velocity_tot_gap_30m`, `velocity_tot_gap_2h`, `velocity_tot_gap_open_close` (float)
  - Line Acceleration: `accel_sp_gap`, `accel_ml_gap` (float)
  - Sharp vs Public Divergences: `divergence_circa_dk_sp_cash`, `divergence_circa_dk_sp_tix`, `divergence_circa_dk_ml_cash`, `divergence_circa_dk_ml_tix`, `divergence_circa_mgm_sp_cash`, `divergence_circa_mgm_sp_tix` (float)
  - Reverse Line Movement: `rlm_force_sp`, `rlm_force_ml`, `rlm_force_tot` (float)
  - Indicators: `is_steam_move_sp` (int 0/1), `whale_flip_sp` (int 0/1), `whale_flip_ml` (int 0/1), `whale_flip_tot` (int 0/1)
  - `updated_at` (timestamp default CURRENT_TIMESTAMP)

---

### 4. `sports.team_translations` (Bookmaker Team Name Mapping)
Resolves team name variations (e.g., "Cincinnati Bengals" -> "Bengals", "SFO Giants" -> "SF Giants").
* **Primary Key**: `id` (int sequence)
* **Unique Constraint**: `(sport, raw_name)`
* **Columns**:
  - `sport` (text, e.g. 'NFL', 'CFB', 'MLB')
  - `raw_name` (text: bookmaker-specific string)
  - `translated_name` (text: canonical Betsy board team name)
  - `source` (text: 'pikkit', 'dk', 'sbd', 'sharpapi', 'agy')
  - `created_at`, `modified_at` (timestamptz)

---

### 5. `sports.health_grades_gametime` (SICScore Injury Metrics)
Gametime injury rating snapshots per team.
* **Primary Key**: `id` (int sequence)
* **Unique Constraint**: `(sport, season, season_type, week, team)`
* **Foreign Key**: `sports_data_id` -> `sports.data(id) ON DELETE SET NULL`
* **Columns**:
  - `sports_data_id` (int), `sport` (varchar default 'NFL'), `season` (int), `season_type` (int), `week` (int), `team` (varchar)
  - `team_overall` (numeric: 0-100 health score), `offense` (numeric), `defense` (numeric), `sic_edge` (numeric)
  - `run_offense`, `pass_offense`, `run_defense`, `pass_defense` (numeric)
  - `spread`, `moneyline`, `over_under`, `game_datetime` (varchar)
  - `alert_sent` (boolean default false)
  - `created_at`, `modified_at` (timestamptz)

---

### 6. `sports.health_grades` (Team Health Historical Season/Week Snapshots)
Historical weekly injury grades and unit health breakdown per team.
* **Primary Key**: `id` (int sequence)
* **Unique Constraint**: `(season, week, team)`
* **Foreign Key**: `sports_data_id` -> `sports.data(id) ON DELETE SET NULL`
* **Columns**:
  - `id` (int PK), `sports_data_id` (int FK)
  - `season` (int), `week` (int), `team` (varchar(10))
  - `team_overall`, `offense`, `defense` (numeric(5,2))
  - Unit breakdown: `run_offense`, `pass_catchers`, `pass_offense`, `oline_run`, `oline_pass` (numeric(5,2))
  - Defense breakdown: `pass_defense`, `run_defense`, `dline_run`, `dline_pass`, `linebackers_run`, `linebackers_pass`, `secondary_pass`, `cornerbacks` (numeric(5,2))
  - `created_at`, `modified_at` (timestamptz default now())

---

### 7. `sports.predictions` (AI & Algorithmic Game Predictions)
Stores model-level predictions, win probabilities, or projected spreads/totals for games.
* **Primary Key**: `id` (int sequence)
* **Unique Constraint**: `(game_id, model_id)`
* **Foreign Key / Link**: `game_id` corresponds to `sports.data.id`
* **Columns**:
  - `id` (int PK), `game_id` (int)
  - `prediction` (double precision: projected margin, score, or probability)
  - `model_name` (text), `model_type` (int), `model_id` (int), `model_class` (text)
  - `training_file` (text), `ai_summary` (text)

---

### 8. `temp.picks` (VSiN Active Expert Picks)
Scraped from VSiN active picks page (`refresh_vsin_picks_with_slack`) and enriched with multi-model AI evaluation scores.
* **Primary Key / Unique**: `mid` (int UNIQUE: VSiN pick market/bet ID)
* **Columns**:
  - `mid` (int UNIQUE), `vsingameid` (text), `sports_data_id` (int, linked to `sports.data.id`)
  - `sport` (text), `expert_name` (text), `pick_text` (text), `prop` (boolean), `result` (boolean)
  - `slack_message_id` (float, Slack message ts for thread replies)
  - Model Scores (0.0 to 10.0 float):
    - `score` (composite), `score_ai`, `average_score`
    - `score_openai`, `score_gemini`, `score_claude`, `score_grok`, `score_kimi`, `score_gpt_oss`
  - Model Analysis Text:
    - `prediction_openai_text`, `prediction_gemini_text`, `prediction_claude_text`
    - `prediction_grok_text`, `prediction_kimi_text`, `prediction_gpt_oss_text`
    - `ai_summary` (text)
  - `created_at`, `modified_at` (timestamptz)

---

### 9. `temp.rd` (Research & Decision Scoring Scratch Table)
Scratch table for rotation-level multi-signal aggregates (sharp action, systems, expert consensus).
* **Primary Key**: `rot` (int PK, sequence `temp.rd_rot_seq`)
* **Columns**:
  - `rot` (int PK)
  - `gap_a` (int), `sharp` (int), `bigmoney` (int), `prosystems` (int), `model` (int), `experts` (int)
  - `type` (int), `big_bet` (double precision)



