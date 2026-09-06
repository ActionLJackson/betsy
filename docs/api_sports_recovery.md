# API-Sports score recovery

`update_live_scores.py` uses API-Sports as a conservative fallback when the
existing MLB/ESPN/SBD/SofaScore sources cannot identify a game. It can also be
run as the only provider:

```bash
API_SPORTS_KEY=... ./update_live_scores.py --date=2026-09-05 --api-sports
```

`--api-sports` and `--pikkit` are mutually exclusive. Both are recovery modes;
neither changes the normal database selection, dry-run, force, soccer, grading,
or savepoint behavior. Add `--dry-run` to inspect matches without writes.

## Coverage

The adapter covers repository leagues that API-Sports exposes as score-based
team competitions:

- American football: NFL, NCAA/CFB, XFL/UFL aliases
- Basketball: NBA, WNBA (provider league `NBA W`), NCAA/CBB aliases
- Baseball: MLB, KBO, NPB, CPBL and college aliases
- Hockey: NHL and generic hockey
- Soccer: generic soccer plus MLS, EPL, UCL, UEL and World Cup aliases

API-Sports does not publish a tennis product. MMA/UFC provides bout outcomes,
not the complete numeric score pairs required by `sports.data`. Tennis, MMA,
UFC and boxing are therefore intentionally not scored by this adapter.

## Safety and quota behavior

- The key is read only from `API_SPORTS_KEY` and sent as `x-apisports-key`.
- Scores are fetched fresh. League and team discovery metadata is cached for
  seven days under the OS cache directory.
- `--api-sports-no-cache` bypasses metadata caches. It does not make score
  payloads any fresher because they are never cached.
- `--api-sports-budget N` caps provider requests for one invocation (default
  30). Schedules are loaded once per product and relevant local/UTC date, not
  once per database row or once per possible league.
- HTTP 401, 403 and 429 responses stop that product for the run. Quota,
  subscription, access, plan and key errors returned inside HTTP 200 payloads
  do the same. Requests use bounded timeouts.
- Product plans can expose current date-wide schedules while rejecting a
  league/season-scoped request. The adapter uses the date-wide batch first and
  performs scoped league/season discovery only when the endpoint requires it.

## Matching and score rules

Candidates must match both opponents, the repository sport/league, the event
date and kickoff window. Saved team translations are considered. Reversed
home/away events are accepted and scores are reoriented. A doubleheader is used
only when kickoff selects a unique candidate; ties and weak/ambiguous matches
are skipped.

Final status is never returned without a complete non-negative integer score
pair. Scheduled, postponed and cancelled events cannot leak provider placeholder
scores. Regulation and overtime values are emitted only when the product payload
explicitly supports them. Existing soccer eligibility rules still reject live
soccer updates and finals with an unconfirmed midnight start time.

## Normal source precedence

Normal runs keep the existing order: official MLB StatsAPI, ESPN, SBD, and
SofaScore (including translation retry), followed by API-Sports recovery when
`API_SPORTS_KEY` is configured. `--api-sports` bypasses those earlier sources.
