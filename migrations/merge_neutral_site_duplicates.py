#!/usr/bin/env python3
"""
Finds and merges duplicate active games in `sports.data` caused by neutral-site
swapped Away/Home listings (e.g. 'George Washington Revolutionaries @ UAB' vs
'UAB @ George Washington') or school/mascot alias differences.

- Preserves the canonical DraftKings-seeded row (or earlier confirmed row).
- Re-orients directional splits/logos/scores (`100 - pct`, `-spread`, swapped logos)
  when merging an inverted neutral-site row into the keeper row.
- Sets `is_neutral_site = TRUE` on team-sport neutral-site games.
- Re-points any `sports_gameanalysissnapshot` or `temp.picks` foreign references.
"""
import os
import sys
from pathlib import Path
import psycopg2

REPO_DIR = Path(__file__).resolve().parent.parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from matchup_dedup_ai import check_matchup_orientation


def get_primary_dsn() -> str:
    return os.environ.get(
        "PRIMARY_SPORTS_DB_DSN",
        os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='127.0.0.1' port='15432'"),
    )


def _inv_pct(val):
    if val is None:
        return None
    return 100 - val


def merge_duplicates(dry_run: bool = False) -> int:
    conn = psycopg2.connect(get_primary_dsn())
    conn.autocommit = False
    cur = conn.cursor()

    cur.execute("""
        SELECT
            id, sport, date, away_team, home_team, is_neutral_site,
            dk_id, pk_id, covers_id, covers_contest_id, covers_matchup_url,
            sbd_id, sharpapi_id, circa_id,
            away_logo_url, home_logo_url,
            tickets_dk, cash_dk, tickets_dk_ml, cash_dk_ml, tickets_dk_t, cash_dk_t,
            line_spread_dk, line_total_dk, line_moneyline_dk,
            tickets_circa, cash_circa, tickets_circa_ml, cash_circa_ml, tickets_circa_t, cash_circa_t,
            tickets_pk, cash_pk, tickets_pk_ml, cash_pk_ml, tickets_pk_t, cash_pk_t,
            total_wagered_pk, num_bets_pk,
            tickets_sbd, cash_sbd, tickets_sbd_ml, cash_sbd_ml, tickets_sbd_t, cash_sbd_t,
            tickets_pp, cash_pp, tickets_pp_ml, cash_pp_ml, tickets_pp_t, cash_pp_t,
            tickets_mgm, cash_mgm, tickets_mgm_ml, cash_mgm_ml, tickets_mgm_t, cash_mgm_t,
            tickets_covers, tickets_covers_ml, tickets_covers_t,
            top10_covers, top10_covers_ml, top10_covers_t,
            picks_covers, picks_covers_ml, picks_covers_t,
            top10_picks_covers, top10_picks_covers_ml, top10_picks_covers_t,
            start_time_confirmed
        FROM sports.data
        WHERE date >= CURRENT_DATE - INTERVAL '2 days'
          AND date <  CURRENT_DATE + INTERVAL '10 days'
        ORDER BY sport, date, id;
    """)
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    by_sport_day = {}
    for r in rows:
        sp = (r["sport"] or "").strip().upper()
        d_key = (sp, r["date"].date())
        by_sport_day.setdefault(d_key, []).append(r)

    removed_ids = set()
    merged_count = 0

    for (sp, gday), grp in by_sport_day.items():
        for i in range(len(grp)):
            r1 = grp[i]
            if r1["id"] in removed_ids:
                continue
            for j in range(i + 1, len(grp)):
                r2 = grp[j]
                if r2["id"] in removed_ids:
                    continue

                # Check if same dk_id OR matching teams (same or swapped)
                ori = None
                if r1.get("dk_id") and r1.get("dk_id") == r2.get("dk_id"):
                    ori = False
                else:
                    ori = check_matchup_orientation(sp, r1["away_team"], r1["home_team"], r2["away_team"], r2["home_team"])

                if ori is None:
                    continue

                # Guard against legitimate doubleheaders (> 4 hours apart when both times are confirmed non-midnight)
                t1, t2 = r1["date"], r2["date"]
                if t1.hour != 0 and t2.hour != 0 and abs((t1 - t2).total_seconds()) > 4 * 3600:
                    if not (r1.get("dk_id") and r1.get("dk_id") == r2.get("dk_id")):
                        continue

                def _keeper_rank(row_d):
                    dk = str(row_d.get("dk_id") or "")
                    has_vsin_dk = bool(dk and (dk[:8].isdigit() or dk.startswith(("UFC", "SOC", "TEN"))))
                    non_midnight = (row_d["date"].hour != 0 or row_d["date"].minute != 0)
                    return (
                        1 if has_vsin_dk else 0,
                        1 if non_midnight else 0,
                        1 if row_d.get("tickets_dk") is not None else 0,
                        -row_d["id"],
                    )

                if _keeper_rank(r2) > _keeper_rank(r1):
                    keep, drop = r2, r1
                else:
                    keep, drop = r1, r2

                is_swapped = bool(ori is True)
                is_team_neutral = bool(
                    (is_swapped or keep.get("is_neutral_site") or drop.get("is_neutral_site"))
                    and sp not in ("TEN", "TENNIS", "UFC", "MMA", "BOX", "BOXING")
                )

                print(
                    f"[MERGE] {sp} {gday}: KEEP #{keep['id']} ({keep['away_team']} @ {keep['home_team']}, dk={keep.get('dk_id')}) "
                    f"<-- DROP #{drop['id']} ({drop['away_team']} @ {drop['home_team']}, dk={drop.get('dk_id')}, covers={drop.get('covers_id')}) "
                    f"[swapped={is_swapped}, neutral={is_team_neutral}]"
                )

                if dry_run:
                    removed_ids.add(drop["id"])
                    merged_count += 1
                    continue

                # Re-point references
                cur.execute(
                    """
                    UPDATE public.sports_gameanalysissnapshot
                    SET sports_data_id = %s,
                        pick = CASE
                            WHEN %s AND market IN ('spread', 'moneyline') AND pick = 'home' THEN 'away'
                            WHEN %s AND market IN ('spread', 'moneyline') AND pick = 'away' THEN 'home'
                            ELSE pick
                        END
                    WHERE sports_data_id = %s;
                    """,
                    (keep["id"], is_swapped, is_swapped, drop["id"]),
                )
                cur.execute("UPDATE temp.picks SET sports_data_id = %s WHERE sports_data_id = %s;", (keep["id"], drop["id"]))
                cur.execute("DELETE FROM sports.pikkit_prop_markets WHERE sports_data_id = %s;", (drop["id"],))

                # Prepare oriented fallback values from drop -> keep
                d_away_logo = drop["home_logo_url"] if is_swapped else drop["away_logo_url"]
                d_home_logo = drop["away_logo_url"] if is_swapped else drop["home_logo_url"]
                d_tix_cov = _inv_pct(drop["tickets_covers"]) if is_swapped else drop["tickets_covers"]
                d_tix_cov_ml = _inv_pct(drop["tickets_covers_ml"]) if is_swapped else drop["tickets_covers_ml"]
                d_top10_cov = _inv_pct(drop["top10_covers"]) if is_swapped else drop["top10_covers"]
                d_top10_cov_ml = _inv_pct(drop["top10_covers_ml"]) if is_swapped else drop["top10_covers_ml"]
                d_tix_pk = _inv_pct(drop["tickets_pk"]) if is_swapped else drop["tickets_pk"]
                d_cash_pk = _inv_pct(drop["cash_pk"]) if is_swapped else drop["cash_pk"]
                d_tix_pk_ml = _inv_pct(drop["tickets_pk_ml"]) if is_swapped else drop["tickets_pk_ml"]
                d_cash_pk_ml = _inv_pct(drop["cash_pk_ml"]) if is_swapped else drop["cash_pk_ml"]
                d_tix_sbd = (100 - drop["tickets_sbd"]) if (is_swapped and drop["tickets_sbd"] is not None) else drop["tickets_sbd"]
                d_cash_sbd = (100 - drop["cash_sbd"]) if (is_swapped and drop["cash_sbd"] is not None) else drop["cash_sbd"]
                d_tix_sbd_ml = (100 - drop["tickets_sbd_ml"]) if (is_swapped and drop["tickets_sbd_ml"] is not None) else drop["tickets_sbd_ml"]
                d_cash_sbd_ml = (100 - drop["cash_sbd_ml"]) if (is_swapped and drop["cash_sbd_ml"] is not None) else drop["cash_sbd_ml"]
                d_tix_pp = _inv_pct(drop["tickets_pp"]) if is_swapped else drop["tickets_pp"]
                d_cash_pp = _inv_pct(drop["cash_pp"]) if is_swapped else drop["cash_pp"]
                d_tix_pp_ml = _inv_pct(drop["tickets_pp_ml"]) if is_swapped else drop["tickets_pp_ml"]
                d_cash_pp_ml = _inv_pct(drop["cash_pp_ml"]) if is_swapped else drop["cash_pp_ml"]

                # Delete drop first so any unique constraints don't collide, then enrich keep
                cur.execute("DELETE FROM sports.data WHERE id = %s;", (drop["id"],))
                cur.execute(
                    """
                    UPDATE sports.data
                    SET is_neutral_site = CASE WHEN %s THEN TRUE ELSE COALESCE(is_neutral_site, FALSE) END,
                        covers_id = COALESCE(covers_id, %s),
                        covers_contest_id = COALESCE(covers_contest_id, %s),
                        covers_matchup_url = COALESCE(covers_matchup_url, %s),
                        pk_id = COALESCE(pk_id, %s),
                        sbd_id = COALESCE(sbd_id, %s),
                        sharpapi_id = COALESCE(sharpapi_id, %s),
                        circa_id = COALESCE(circa_id, %s),
                        away_logo_url = COALESCE(away_logo_url, %s),
                        home_logo_url = COALESCE(home_logo_url, %s),
                        tickets_covers = COALESCE(tickets_covers, %s),
                        tickets_covers_ml = COALESCE(tickets_covers_ml, %s),
                        tickets_covers_t = COALESCE(tickets_covers_t, %s),
                        top10_covers = COALESCE(top10_covers, %s),
                        top10_covers_ml = COALESCE(top10_covers_ml, %s),
                        top10_covers_t = COALESCE(top10_covers_t, %s),
                        picks_covers = COALESCE(picks_covers, %s),
                        picks_covers_ml = COALESCE(picks_covers_ml, %s),
                        picks_covers_t = COALESCE(picks_covers_t, %s),
                        top10_picks_covers = COALESCE(top10_picks_covers, %s),
                        top10_picks_covers_ml = COALESCE(top10_picks_covers_ml, %s),
                        top10_picks_covers_t = COALESCE(top10_picks_covers_t, %s),
                        tickets_pk = COALESCE(tickets_pk, %s),
                        cash_pk = COALESCE(cash_pk, %s),
                        tickets_pk_ml = COALESCE(tickets_pk_ml, %s),
                        cash_pk_ml = COALESCE(cash_pk_ml, %s),
                        tickets_pk_t = COALESCE(tickets_pk_t, %s),
                        cash_pk_t = COALESCE(cash_pk_t, %s),
                        total_wagered_pk = COALESCE(total_wagered_pk, %s),
                        num_bets_pk = COALESCE(num_bets_pk, %s),
                        tickets_sbd = COALESCE(tickets_sbd, %s),
                        cash_sbd = COALESCE(cash_sbd, %s),
                        tickets_sbd_ml = COALESCE(tickets_sbd_ml, %s),
                        cash_sbd_ml = COALESCE(cash_sbd_ml, %s),
                        tickets_sbd_t = COALESCE(tickets_sbd_t, %s),
                        cash_sbd_t = COALESCE(cash_sbd_t, %s),
                        tickets_pp = COALESCE(tickets_pp, %s),
                        cash_pp = COALESCE(cash_pp, %s),
                        tickets_pp_ml = COALESCE(tickets_pp_ml, %s),
                        cash_pp_ml = COALESCE(cash_pp_ml, %s),
                        tickets_pp_t = COALESCE(tickets_pp_t, %s),
                        cash_pp_t = COALESCE(cash_pp_t, %s),
                        date = CASE
                            WHEN date::time = '00:00:00' AND %s::timestamp::time != '00:00:00' THEN %s::timestamp
                            ELSE date
                        END,
                        start_time_confirmed = CASE
                            WHEN %s IS TRUE THEN TRUE
                            ELSE start_time_confirmed
                        END,
                        modified_at = CURRENT_TIMESTAMP
                    WHERE id = %s;
                    """,
                    (
                        is_team_neutral,
                        drop["covers_id"], drop["covers_contest_id"], drop["covers_matchup_url"],
                        drop["pk_id"], drop["sbd_id"], drop["sharpapi_id"], drop["circa_id"],
                        d_away_logo, d_home_logo,
                        d_tix_cov, d_tix_cov_ml, drop["tickets_covers_t"],
                        d_top10_cov, d_top10_cov_ml, drop["top10_covers_t"],
                        drop["picks_covers"], drop["picks_covers_ml"], drop["picks_covers_t"],
                        drop["top10_picks_covers"], drop["top10_picks_covers_ml"], drop["top10_picks_covers_t"],
                        d_tix_pk, d_cash_pk, d_tix_pk_ml, d_cash_pk_ml, drop["tickets_pk_t"], drop["cash_pk_t"],
                        drop["total_wagered_pk"], drop["num_bets_pk"],
                        d_tix_sbd, d_cash_sbd, d_tix_sbd_ml, d_cash_sbd_ml, drop["tickets_sbd_t"], drop["cash_sbd_t"],
                        d_tix_pp, d_cash_pp, d_tix_pp_ml, d_cash_pp_ml, drop["tickets_pp_t"], drop["cash_pp_t"],
                        drop["date"], drop["date"],
                        bool(drop["start_time_confirmed"]),
                        keep["id"],
                    ),
                )

                removed_ids.add(drop["id"])
                merged_count += 1
                if keep["id"] == r2["id"]:
                    # r1 was dropped, break inner loop for r1
                    break

    conn.commit()
    cur.close()
    conn.close()
    print(f"Merged {merged_count} duplicate game pair(s).")
    return merged_count


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    merge_duplicates(dry_run=dry)
