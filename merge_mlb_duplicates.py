#!/usr/bin/env python3
"""
merge_mlb_duplicates.py
Merges duplicate MLB game records in sports.data created by inconsistent team name strings:
1. Cleveland @ Kansas City: 2518845 -> 2518844
2. Arizona @ San Diego: 2518859 -> 2518855
3. Chicago Cubs @ Boston: 2518857, 2518861 -> 2518856
4. LA Dodgers @ SF Giants: 2518858 -> 2518854
5. Colorado @ Chicago White Sox: 2518862 -> 2518827
"""

import os
import sys

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
DJANGO_DIR = os.path.join(REPO_DIR, "django")
if DJANGO_DIR not in sys.path:
    sys.path.insert(0, DJANGO_DIR)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

import django
django.setup()

from django.db import connection, transaction


MERGE_PAIRS = [
    # (canonical_id, [duplicate_ids])
    (2518844, [2518845]),                  # CLE @ KAN
    (2518855, [2518859]),                  # ARI @ SDG
    (2518856, [2518857, 2518861]),         # CHC @ BOS
    (2518854, [2518858]),                  # LAD @ SFO
    (2518827, [2518862]),                  # COL @ CWS
    (2518701, [2518784]),                  # LAA @ SEA (from 2026-09-26)
]


def merge_game_records(cur, canonical_id, duplicate_ids):
    cur.execute("SELECT * FROM sports.data WHERE id = %s;", (canonical_id,))
    canon_row = cur.fetchone()
    if not canon_row:
        print(f"Error: Canonical game {canonical_id} not found in sports.data!")
        return

    cols = [c[0] for c in cur.description]
    canon = dict(zip(cols, canon_row))

    for dup_id in duplicate_ids:
        cur.execute("SELECT * FROM sports.data WHERE id = %s;", (dup_id,))
        dup_row = cur.fetchone()
        if not dup_row:
            print(f"Note: Duplicate game {dup_id} already merged/deleted.")
            continue
        dup = dict(zip(cols, dup_row))

        print(f"\nMerging #{dup_id} ({dup['away_team']} @ {dup['home_team']}) into canonical #{canonical_id} ({canon['away_team']} @ {canon['home_team']})...")

        # 1. Collect non-null and fresher data from duplicate into canonical
        merged_updates = {}
        for col in cols:
            if col in ('id', 'created_at', 'away_team', 'home_team', 'dk_id'):
                continue
            c_val = canon.get(col)
            d_val = dup.get(col)

            # If canonical is NULL and duplicate has value: copy it
            if c_val is None and d_val is not None:
                merged_updates[col] = d_val
            # If duplicate has BetMGM splits, live odds, or juice, enrich canonical with them
            elif d_val is not None and col in (
                'tickets_mgm', 'cash_mgm', 'tickets_mgm_ml', 'cash_mgm_ml', 'tickets_mgm_t', 'cash_mgm_t',
                'line_spread_mgm', 'line_total_mgm', 'line_moneyline_mgm',
                'juice_spread_dk', 'juice_total_dk', 'juice_spread_mgm', 'juice_total_mgm',
                'juice_spread', 'juice_total', 'juice_moneyline',
                'live_spread', 'live_spread_juice', 'live_total', 'live_total_juice', 'live_moneyline',
                'live_odds_book', 'live_odds_updated_at'
            ):
                merged_updates[col] = d_val
            # If duplicate has external IDs:
            elif col in ('pk_id', 'sharpapi_id', 'sbd_id') and not c_val and d_val:
                merged_updates[col] = d_val

        # Status & score updates if duplicate has fresher progress
        if canon.get('status') in ('upcoming', 'notstarted', None) and dup.get('status') in ('inprogress', 'halftime', 'finished', 'closed'):
            for sc_col in ('status', 'home_score', 'away_score', 'home_reg_score', 'away_reg_score', 'is_final', 'is_overtime', 'status_updated_at'):
                if dup.get(sc_col) is not None:
                    merged_updates[sc_col] = dup[sc_col]

        if merged_updates:
            set_clause = ", ".join(f"{k} = %({k})s" for k in merged_updates.keys())
            merged_updates["cid"] = canonical_id
            cur.execute(f"UPDATE sports.data SET {set_clause}, modified_at = CURRENT_TIMESTAMP WHERE id = %(cid)s;", merged_updates)
            print(f"  Enriched canonical #{canonical_id} with columns: {list(merged_updates.keys())}")
            for k, v in merged_updates.items():
                if k != "cid":
                    canon[k] = v

        # 2. Re-point GameAnalysisSnapshots
        cur.execute("UPDATE sports_gameanalysissnapshot SET sports_data_id = %s WHERE sports_data_id = %s;", (canonical_id, dup_id))
        snap_count = cur.rowcount
        if snap_count > 0:
            print(f"  Re-pointed {snap_count} GameAnalysisSnapshots to #{canonical_id}")

        # 3. Re-point GameDataRefresh
        cur.execute("UPDATE sports_gamedatarefresh SET sports_data_id = %s WHERE sports_data_id = %s;", (canonical_id, dup_id))
        ref_count = cur.rowcount
        if ref_count > 0:
            print(f"  Re-pointed {ref_count} GameDataRefreshes to #{canonical_id}")

        # 4. Re-point temp.picks
        cur.execute("UPDATE temp.picks SET sports_data_id = %s WHERE sports_data_id = %s;", (canonical_id, dup_id))
        picks_count = cur.rowcount
        if picks_count > 0:
            print(f"  Re-pointed {picks_count} temp.picks to #{canonical_id}")

        # 5. Handle sports.predictions (unique on game_id, model_id)
        cur.execute("""
            DELETE FROM sports.predictions
            WHERE game_id = %s
              AND model_id IN (SELECT model_id FROM sports.predictions WHERE game_id = %s);
        """, (dup_id, canonical_id))
        cur.execute("UPDATE sports.predictions SET game_id = %s WHERE game_id = %s;", (canonical_id, dup_id))

        # 6. Handle sports.splits_features (PK is game_id)
        cur.execute("DELETE FROM sports.splits_features WHERE game_id = %s;", (dup_id,))

        # 7. Re-point health grades
        cur.execute("UPDATE sports.health_grades_gametime SET sports_data_id = %s WHERE sports_data_id = %s;", (canonical_id, dup_id))
        cur.execute("UPDATE sports.health_grades SET sports_data_id = %s WHERE sports_data_id = %s;", (canonical_id, dup_id))

        # 8. Re-point alerts and live in-play models
        cur.execute("UPDATE public.sports_automatedpickalert SET sports_data_id = %s WHERE sports_data_id = %s;", (canonical_id, dup_id))
        cur.execute("UPDATE public.sports_consensusprediction SET sports_data_id = %s WHERE sports_data_id = %s;", (canonical_id, dup_id))
        cur.execute("UPDATE public.sports_liveinplayanalysis SET sports_data_id = %s WHERE sports_data_id = %s;", (canonical_id, dup_id))

        # 9. Delete duplicate row from sports.data
        cur.execute("DELETE FROM sports.data WHERE id = %s;", (dup_id,))
        print(f"  ✅ Deleted duplicate game #{dup_id} from sports.data")


def main():
    print("Starting MLB duplicate merger...")
    with transaction.atomic():
        with connection.cursor() as cur:
            for canonical_id, duplicate_ids in MERGE_PAIRS:
                merge_game_records(cur, canonical_id, duplicate_ids)
    print("\n✅ All MLB duplicate pairs merged successfully into canonical games!")


if __name__ == "__main__":
    main()
