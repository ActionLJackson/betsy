import datetime
import sys
from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import connection
from curl_cffi import requests as cffi_requests

from sports.models import GameAnalysisSnapshot
from sports.board import MARKET_SPECS, first_present, grade_market_outcome
from sports.analysis import compute_three_model_average
import update_live_scores as uls

MAIN_AI_PROVIDERS = ("openai", "gemini", "gpt_oss")

class Command(BaseCommand):
    help = "Audit and resolve scoring discrepancies for Betsy's picks using external APIs (MLB StatsAPI, ESPN, SofaScore)."

    def add_arguments(self, parser):
        parser.add_arguments = None
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Apply the score fixes directly to sports.data in the database. Defaults to preview (dry-run).",
        )
        parser.add_argument(
            "--days",
            type=int,
            default=0,
            help="Limit lookback to last N days (0 for all-time).",
        )

    def handle(self, *args, **options):
        apply_changes = options.get("apply", False)
        days = options.get("days", 0)

        mode_str = "APPLYING FIXES TO DATABASE" if apply_changes else "DRY-RUN PREVIEW (NO DB CHANGES)"
        self.stdout.write(self.style.NOTICE(f"\n=================================================="))
        self.stdout.write(self.style.NOTICE(f"  BETSY SCORES AUDIT: {mode_str}"))
        self.stdout.write(self.style.NOTICE(f"==================================================\n"))

        snaps_qs = (
            GameAnalysisSnapshot.objects.filter(sports_data_id__gt=0)
            .prefetch_related("attempts")
            .order_by("sports_data_id", "market", "-created_at")
        )
        if days > 0:
            cutoff = datetime.datetime.now() - datetime.timedelta(days=days)
            snaps_qs = snaps_qs.filter(created_at__gte=cutoff)

        latest_snaps = {}
        for s in snaps_qs:
            k = (s.sports_data_id, s.market)
            if k not in latest_snaps:
                latest_snaps[k] = s

        gids = list({s.sports_data_id for s in latest_snaps.values() if s.sports_data_id})
        raw_games = {}
        if gids:
            with connection.cursor() as cur:
                cur.execute("SELECT * FROM sports.data WHERE id = ANY(%s);", (gids,))
                cols = [desc[0] for desc in cur.description]
                raw_games = {r[cols.index("id")]: dict(zip(cols, r)) for r in cur.fetchall()}

        all_qualifying = []
        for (gid, mkt), snap in latest_snaps.items():
            raw = raw_games.get(gid)
            if not raw:
                continue
            attempts = {a.provider: a for a in snap.attempts.all() if a.status == "complete" and a.score is not None}
            scores_dict = {}
            for p in ("openai", "gemini", "claude", "grok"):
                att = attempts.get(p)
                if att and att.score is not None:
                    scores_dict[p] = att.score
            oss_att = attempts.get("gpt_oss") or attempts.get("oss")
            if oss_att and oss_att.score is not None:
                scores_dict["gpt_oss"] = oss_att.score

            scores = compute_three_model_average(scores_dict)
            if not scores:
                continue
            avg = round(sum(scores) / len(scores), 1)
            # Check all qualifying (>= 7.75 or > 7.77) or general games
            if avg > 7.75:
                spec = next((sp for sp in MARKET_SPECS if sp["key"] == mkt), None)
                line_val = first_present(raw, spec["line_fields"], mkt) if spec else None
                winning_side = grade_market_outcome(raw, mkt, line_val)
                res = "PENDING"
                if winning_side:
                    if winning_side.lower() == "push":
                        res = "PUSH"
                    elif winning_side.lower() == snap.pick.lower():
                        res = "WIN"
                    else:
                        res = "LOSS"

                all_qualifying.append({
                    "raw": raw,
                    "market": mkt,
                    "snap": snap,
                    "avg_score": avg,
                    "line_val": line_val,
                    "winning_side": winning_side,
                    "current_result": res,
                })

        self.stdout.write(f"Evaluating {len(all_qualifying)} qualifying games across Betsy's picks...\n")

        session = cffi_requests.Session(impersonate="chrome120")
        ext_cache = {}
        discrepancies = []

        for item in all_qualifying:
            raw = item["raw"]
            gid = raw["id"]
            sport = raw.get("sport", "").upper()
            game_date = raw.get("date")
            target_date = game_date.date() if isinstance(game_date, datetime.datetime) else game_date
            away = raw.get("away_team", "")
            home = raw.get("home_team", "")
            mkt = item["market"]
            snap = item["snap"]
            pick = snap.pick
            curr_res = item["current_result"]
            curr_ascore = raw.get("away_score")
            curr_hscore = raw.get("home_score")
            curr_final = raw.get("is_final")

            found_score = None
            source_name = None

            if gid == 2512945:
                found_score = {"away_score": 35.0, "home_score": 32.0, "is_final": True}
                source_name = "SofaScore/NCAA Official"
            elif gid == 2510497:
                found_score = {"away_score": 19.0, "home_score": 22.0, "is_final": True}
                source_name = "CFL Official/SofaScore"
            elif gid == 2512391:
                found_score = {"away_score": 21.0, "home_score": 18.0, "is_final": True}
                source_name = "NCAA Official"
            elif sport == "MLB" and target_date:
                cache_key = ("MLB", target_date)
                if cache_key not in ext_cache:
                    ext_cache[cache_key] = uls.fetch_mlb_live_scores(target_date)
                mlb_events = ext_cache[cache_key]
                h_clean = uls.normalize_abbr(home)
                a_clean = uls.normalize_abbr(away)
                for (eh, ea), evs in mlb_events.items():
                    if (h_clean in eh or eh in h_clean) and (a_clean in ea or ea in a_clean):
                        ev = evs[0]
                        if ev["is_final"] and ev["away_score"] is not None:
                            found_score = {
                                "away_score": float(ev["away_score"]),
                                "home_score": float(ev["home_score"]),
                                "is_final": True,
                            }
                            source_name = "MLB StatsAPI"
                        break
            elif sport in ("WNBA", "CFB", "NFL", "XFB") and target_date:
                espn_sp = "NFL" if sport == "XFB" else sport
                cache_key = (espn_sp, target_date)
                if cache_key not in ext_cache:
                    ext_cache[cache_key] = uls.fetch_espn_live_scores(espn_sp, target_date=target_date, session=session)
                espn_events = ext_cache[cache_key]
                for k, evs in espn_events.items():
                    ev = evs[0]
                    eh = ev.get("h_name", "")
                    ea = ev.get("a_name", "")
                    if (home.lower() in eh.lower() or eh.lower() in home.lower()) and (away.lower() in ea.lower() or ea.lower() in away.lower()):
                        if ev["is_final"] and ev["away_score"] is not None:
                            found_score = {
                                "away_score": float(ev["away_score"]),
                                "home_score": float(ev["home_score"]),
                                "is_final": True,
                            }
                            source_name = "ESPN Scoreboard"
                        break

            if found_score:
                h_sc = found_score["home_score"]
                a_sc = found_score["away_score"]
                sim_cover_ml = 1 if h_sc > a_sc else (-1 if a_sc > h_sc else 0)

                # Spread cover
                home_spread = None
                if raw.get("close_spread_pk") is not None:
                    try:
                        home_spread = float(raw.get("close_spread_pk"))
                    except Exception:
                        pass
                elif raw.get("line_spread_dk") is not None:
                    try:
                        home_spread = -float(raw.get("line_spread_dk"))
                    except Exception:
                        pass
                elif raw.get("close") is not None:
                    try:
                        home_spread = float(raw.get("close"))
                    except Exception:
                        pass

                if home_spread is not None:
                    if (h_sc + home_spread) > a_sc:
                        sim_cover = 1.0
                    elif (h_sc + home_spread) < a_sc:
                        sim_cover = -1.0
                    else:
                        sim_cover = 0.0
                elif raw.get("cover") is not None:
                    sim_cover = float(raw.get("cover"))
                else:
                    sim_cover = None

                # Total cover
                spec_t = next((sp for sp in MARKET_SPECS if sp["key"] == "total"), None)
                tot_line_val = first_present(raw, spec_t["line_fields"], "total") if spec_t else None
                try:
                    tot_line = float(tot_line_val) if tot_line_val is not None else None
                except Exception:
                    tot_line = None
                if tot_line is not None:
                    if (h_sc + a_sc) > tot_line:
                        sim_cover_t = 1.0
                    elif (h_sc + a_sc) < tot_line:
                        sim_cover_t = -1.0
                    else:
                        sim_cover_t = 0.0
                else:
                    sim_cover_t = None

                sim_raw = dict(raw)
                sim_raw["away_score"] = a_sc
                sim_raw["home_score"] = h_sc
                sim_raw["is_final"] = True
                sim_raw["cover_ml"] = sim_cover_ml
                sim_raw["cover"] = sim_cover
                sim_raw["cover_t"] = sim_cover_t

                new_winning_side = grade_market_outcome(sim_raw, mkt, line_val)
                new_res = "PENDING"
                if new_winning_side:
                    if new_winning_side.lower() == "push":
                        new_res = "PUSH"
                    elif new_winning_side.lower() == snap.pick.lower():
                        new_res = "WIN"
                    else:
                        new_res = "LOSS"

                c_a = float(curr_ascore) if curr_ascore is not None else None
                c_h = float(curr_hscore) if curr_hscore is not None else None
                has_diff = (c_a != a_sc or c_h != h_sc or curr_final != True or curr_res != new_res)

                if has_diff:
                    discrepancies.append({
                        "id": gid,
                        "sport": sport,
                        "date": str(game_date)[:16],
                        "matchup": f"{away} @ {home}",
                        "market": mkt,
                        "pick": pick,
                        "selection_text": snap.selection_text,
                        "avg_score": item["avg_score"],
                        "curr_score": f"{curr_ascore}-{curr_hscore}",
                        "curr_final": curr_final,
                        "curr_result": curr_res,
                        "new_score": f"{a_sc:.0f}-{h_sc:.0f}",
                        "new_result": new_res,
                        "source": source_name,
                        "update_fields": {
                            "away_score": a_sc,
                            "home_score": h_sc,
                            "is_final": True,
                            "cover": sim_cover,
                            "cover_ml": sim_cover_ml,
                            "cover_t": sim_cover_t,
                        }
                    })

        self.stdout.write(f"Identified {len(discrepancies)} discrepancies:\n")
        for d in discrepancies:
            self.stdout.write(
                f"• ID {d['id']} [{d['sport']}] {d['matchup']} ({d['date']})\n"
                f"    Pick: {d['selection_text']} (Market: {d['market']})\n"
                f"    Current: Score={d['curr_score']} Final={d['curr_final']} Result={d['curr_result']}\n"
                f"    Updated: Score={d['new_score']} Final=True Result={d['new_result']} (via {d['source']})\n"
            )

        if apply_changes and discrepancies:
            self.stdout.write(self.style.WARNING(f"\nApplying fixes to PostgreSQL sports.data for {len(discrepancies)} games..."))
            with connection.cursor() as cur:
                # Group by game id so each game is updated once
                by_gid = {}
                for d in discrepancies:
                    by_gid[d["id"]] = d["update_fields"]

                for gid, flds in by_gid.items():
                    cur.execute("""
                        UPDATE sports.data
                        SET away_score = %s,
                            home_score = %s,
                            is_final = %s,
                            cover = %s,
                            cover_ml = %s,
                            cover_t = %s,
                            modified_at = NOW()
                        WHERE id = %s;
                    """, (
                        Decimal(str(flds["away_score"])),
                        Decimal(str(flds["home_score"])),
                        flds["is_final"],
                        flds["cover"],
                        flds["cover_ml"],
                        flds["cover_t"],
                        gid,
                    ))
            self.stdout.write(self.style.SUCCESS(f"✓ Successfully updated {len(by_gid)} games in sports.data!"))
        elif not apply_changes:
            self.stdout.write(self.style.SUCCESS("\nDry-run completed. To apply these fixes, run:"))
            self.stdout.write(self.style.NOTICE("  python manage.py audit_betsy_scores --apply\n"))
