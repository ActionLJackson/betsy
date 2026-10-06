"""
One-time migration: sports.data lm_*_change_pk -> ORIENTED PERCENT (+ = toward home / over).

Phases (run on betsy):
  --snapshot          copy current LM values to temp.lm_migration (run BEFORE deploying new writers)
  --migrate [--commit] rewrite rows still equal to their snapshot (rows rewritten by new code are skipped)

Per row:
  1. cached Pikkit response for pk_id -> pikkit_lm.oriented_line_movement_pct, flipped if Pikkit's home
     team is the board's away team.                                              (method 'cache')
  2. otherwise convert the stored value: non-integer => raw fraction (x100), integer => already percent,
     then orient with the underdog rule from the board's closing lines:
       spread: home dog (close_spread_pk > 0) => tracked home => negate; away dog => keep
       moneyline: home dog (close_ml_pk > 0)  => negate; else keep
       total: tracked over => negate                                             (method 'heuristic')
     A market whose dog side can't be determined is set NULL.
"""
import os, sys, json
sys.path.insert(0, "/home/ubuntu/git/betsy")
os.chdir("/home/ubuntu/git/betsy")
import psycopg2, psycopg2.extras

conn = psycopg2.connect(dbname="sports", user="postgres", host="localhost")
cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
COLS = ("lm_spread_change_pk", "lm_total_change_pk", "lm_ml_change_pk")

if "--snapshot" in sys.argv:
    cur.execute("SELECT to_regclass('temp.lm_migration') AS t")
    if cur.fetchone()["t"]:
        sys.exit("temp.lm_migration already exists; refusing to re-snapshot")
    cur.execute(f"""
        CREATE TABLE temp.lm_migration AS
        SELECT id, {', '.join(f'{c} AS old_{c}' for c in COLS)},
               NULL::double precision AS new_lm_spread_change_pk,
               NULL::double precision AS new_lm_total_change_pk,
               NULL::double precision AS new_lm_ml_change_pk,
               NULL::text AS method, now() AS snapshot_at, NULL::timestamptz AS migrated_at
        FROM sports.data
        WHERE {' OR '.join(f'{c} IS NOT NULL' for c in COLS)}""")
    cur.execute("ALTER TABLE temp.lm_migration ADD PRIMARY KEY (id)")
    conn.commit()
    cur.execute("SELECT count(*) n FROM temp.lm_migration")
    print("snapshot rows:", cur.fetchone()["n"])
    sys.exit(0)

if "--migrate" not in sys.argv:
    sys.exit(__doc__)

COMMIT = "--commit" in sys.argv
from pikkit_cache import find_cached_response
from pikkit_lm import oriented_line_movement_pct
from pikkit_probe_event_range import team_match_score


def f(x):
    return None if x is None else float(x)


def to_pct(v):
    if v is None:
        return None
    return round(v * 100.0, 1) if v != round(v) else float(v)


def heuristic(r):
    sp, tot, ml = (to_pct(f(r[c])) for c in COLS)
    cs, cm = f(r["close_spread_pk"]), f(r["close_ml_pk"])
    home_dog = (cs > 0) if cs not in (None, 0.0) else ((cm > 0) if cm not in (None, 0.0) else None)
    ml_home_dog = (cm > 0) if cm not in (None, 0.0) else home_dog
    if sp is not None:
        sp = None if home_dog is None else (-sp if home_dog else sp)
    if ml is not None:
        ml = None if ml_home_dog is None else (-ml if ml_home_dog else ml)
    if tot is not None:
        tot = -tot
    return sp, tot, ml


VALIDATE = "--validate" in sys.argv
agree = {"sp": [0, 0], "tot": [0, 0], "ml": [0, 0]}


cur.execute(f"""
    SELECT d.id, d.sport, d.home_team, d.away_team, d.pk_id, d.close_spread_pk, d.close_ml_pk,
           {', '.join(f'd.{c}' for c in COLS)}
    FROM sports.data d JOIN temp.lm_migration m ON m.id = d.id
    WHERE m.migrated_at IS NULL
      AND {' AND '.join(f'd.{c} IS NOT DISTINCT FROM m.old_{c}' for c in COLS)}""")
rows = cur.fetchall()
print("rows to migrate:", len(rows))

stats = {"cache": 0, "cache_flipped": 0, "heuristic": 0, "nulled_markets": 0}
updates = []
for r in rows:
    new, method = None, None
    data = None
    if r["pk_id"]:
        try:
            data, _ = find_cached_response(r["pk_id"], check_archives=False)
        except Exception:
            data = None
    if isinstance(data, dict) and data.get("line_movement"):
        sp, tot, ml = oriented_line_movement_pct(data)
        ev = (data.get("info") or {}).get("event_info") or {}
        pk_home = (ev.get("home") or {}).get("full") or ""
        pk_away = (ev.get("away") or {}).get("full") or ""
        same = team_match_score(r["home_team"] or "", pk_home) + team_match_score(r["away_team"] or "", pk_away)
        swapped = team_match_score(r["home_team"] or "", pk_away) + team_match_score(r["away_team"] or "", pk_home)
        if swapped > same:
            sp = -sp if sp is not None else None
            ml = -ml if ml is not None else None
            stats["cache_flipped"] += 1
        if any(v is not None for v in (sp, tot, ml)):
            new, method = (sp, tot, ml), "cache"
            stats["cache"] += 1
            if VALIDATE:
                for k, a, b in zip(("sp", "tot", "ml"), (sp, tot, ml), heuristic(r)):
                    if a is not None and b is not None and abs(a) >= 1 and abs(b) >= 1:
                        agree[k][0 if (a > 0) == (b > 0) else 1] += 1
    if new is None:
        new, method = heuristic(r), "heuristic"
        stats["nulled_markets"] += sum(1 for c, v in zip(COLS, new) if v is None and r[c] is not None)
        stats["heuristic"] += 1
    new = tuple((v + 0.0) if v is not None else None for v in new)  # avoid -0.0
    updates.append((r["id"], *new, method))

print(stats)
if VALIDATE:
    print("heuristic vs cache sign agreement (|lm|>=1):", {k: f"{a}/{a + d} ({a / (a + d):.1%})" if a + d else "-" for k, (a, d) in agree.items()})
for u in updates[:12]:
    print("  sample", u)

if COMMIT:
    w = conn.cursor()
    psycopg2.extras.execute_batch(w, f"""
        UPDATE sports.data SET lm_spread_change_pk = %s, lm_total_change_pk = %s, lm_ml_change_pk = %s
        WHERE id = %s""", [(a, b, c, i) for i, a, b, c, _ in updates], page_size=1000)
    psycopg2.extras.execute_batch(w, """
        UPDATE temp.lm_migration SET new_lm_spread_change_pk = %s, new_lm_total_change_pk = %s,
               new_lm_ml_change_pk = %s, method = %s, migrated_at = now() WHERE id = %s""",
        [(a, b, c, m, i) for i, a, b, c, m in updates], page_size=1000)
    conn.commit()
    print("committed", len(updates))
else:
    print("dry run (pass --commit)")
