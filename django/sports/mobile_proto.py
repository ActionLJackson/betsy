#!/usr/bin/env python3
"""
BetsyGPT Mobile-First Prototype (`mobile.gpt-bet.com` & `/betsy/mobile/`).

Implements:
- Clean mobile top bar with only the `BetsyGPT` gradient badge + inline team/prop search.
- Single unified Sort Dropdown:
    * Sharpest: Sides, MLs, Totals, Team Total (4 options)
    * Most Stars Aligned
    * Highest Pre-AI Composite Score (B)
    * Highest CS Score Post-AI
- Highlighted games mobile card stream (plus toggle for All Games & Official AI Picks).
- Sticky 5-button mobile app bottom bar:
    1. Chao (Dr. Chao injury plays/props + top SIC Health Gap games)
    2. VSiN (Active VSiN expert consensus plays)
    3. IN-PLAY (Elevated center red button: Live games, NHL Period/Intermission & NBA Shot-Quality alerts,
       plus all Pre-Game Qualified plays with live W/L/Covering status & one-tap "Analyze: Jump Back In?")
    4. Betsy GPT (Highlighted pre-game board & AI-graded BetsyGPT picks)
    5. Golden Props (Pikkit prop slip data + DK/FD differentials, Over%/Under%, slips, 50/50 AI scores)
- Built-in 1-tap user feedback endpoint (`data/mobile_prototype_feedback.json`).
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .board import (
    DEFAULT_MIN_SOURCES,
    MARKET_SPECS,
    attach_composite_scores,
    attach_consensus,
    check_live_covering,
    extract_game_result_score,
    fetch_board_rows,
    filter_rows_by_min_sources,
    first_present,
    get_sport_composite_threshold,
    grade_market_outcome,
    is_decision_tree_game,
    normalize_board_row,
    parse_board_date,
    sanitize_board_row_for_public,
    scrub_book_names_on_row,
    search_active_week_games,
    sort_board_rows,
)
from .models import AutomatedPickAlert, GameAnalysisSnapshot, LiveInPlayAnalysis, VsinPick

EASTERN = ZoneInfo("America/New_York")

MOBILE_SORT_CHOICES = [
    ("stars_aligned", "⭐ Most Stars Aligned"),
    ("decision_tree", "🌳 Decision Trees"),
    ("pre_ai_cs", "[B] Highest Pre-AI Composite Score (B)"),
    ("post_ai_cs", "🤖 Highest CS Score Post-AI"),
    ("spread", "Sharpest: Sides (Spread)"),
    ("moneyline", "Sharpest: MLs (Moneyline)"),
    ("total", "Sharpest: Totals (Over/Under)"),
    ("team_total", "Sharpest: Team Total (Side + Total)"),
]

MOBILE_SPORT_META = [
    ("ALL", "ALL", "globe", "#60a5fa"),
    ("NFL", "NFL", "football", "#b45309"),
    ("CFB", "CFB", "cfb", "#d97706"),
    ("CFL", "CFL", "cfl", "#ca8a04"),
    ("NBA", "NBA", "nba", "#f59e0b"),
    ("CBB", "CBB", "cbb", "#2563eb"),
    ("EUR", "EUR", "eur", "#3b82f6"),
    ("WNBA", "WNBA", "wnba", "#a853f7"),
    ("MLB", "MLB", "baseball", "#e11d48"),
    ("NHL", "NHL", "hockey", "#38bdf8"),
    ("SOC", "SOCCER", "soccer", "#10b981"),
    ("TEN", "TENNIS", "tennis", "#84cc16"),
    ("UFC", "UFC", "ufc", "#ef4444"),
]


_MOBILE_UA_RE = re.compile(
    r"(iphone|ipod|android.*mobile|mobile.*firefox|windows phone|iemobile|opera mini|blackberry|bb10|webos)",
    re.IGNORECASE,
)


def is_mobile_proto_host(request) -> bool:
    if not request:
        return False
    if (request.GET.get("classic") or "").strip().lower() in ("1", "true", "yes"):
        return False
    host = (request.get_host() or "").lower().split(":")[0]
    return host.startswith("mobile.")


def is_mobile_board_request(request) -> bool:
    """
    Returns True when the homepage / board request should render the streamlined
    mobile web board (`mobile_prototype.html`) — either via `mobile.*` subdomain,
    explicit `?mobile=1`, or a mobile phone browser on the main homepage (unless
    opted into classic desktop view via `?classic=1` or `betsy_classic_board=1` cookie,
    or following a desktop-specific board filter link).
    """
    if not request:
        return False
    if (request.GET.get("classic") or "").strip().lower() in ("1", "true", "yes"):
        return False
    if (request.GET.get("mobile") or "").strip().lower() in ("1", "true", "yes"):
        return True
    if is_mobile_proto_host(request):
        return True
    if request.COOKIES.get("betsy_classic_board") == "1":
        return False
    # Preserve classic board when explicit desktop filter params are used
    desktop_only_params = ("filter", "date", "thresh", "ai_thresh", "min_sources", "preview")
    if any(request.GET.get(p) for p in desktop_only_params) and not request.GET.get("tab"):
        return False

    ch_mobile = (request.META.get("HTTP_SEC_CH_UA_MOBILE") or "").strip()
    if ch_mobile == "?1":
        return True
    ua = (request.META.get("HTTP_USER_AGENT") or "").strip()
    if ua and _MOBILE_UA_RE.search(ua) and "ipad" not in ua.lower():
        return True
    return False


def _feedback_file_path() -> Path:
    repo_dir = Path(settings.BASE_DIR).resolve().parent
    data_dir = repo_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "mobile_prototype_feedback.json"


def _load_feedback_summary(username: str = "") -> Dict[str, Any]:
    path = _feedback_file_path()
    votes: List[Dict[str, Any]] = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                votes = loaded
        except Exception:
            votes = []
    likes = sum(1 for v in votes if v.get("vote") == "better")
    classic = sum(1 for v in votes if v.get("vote") == "classic")
    user_vote = ""
    if username:
        for v in reversed(votes):
            if v.get("username") == username:
                user_vote = str(v.get("vote") or "")
                break
    total = likes + classic
    like_pct = round((likes / total) * 100) if total > 0 else None
    return {
        "likes": likes,
        "classic": classic,
        "total": total,
        "like_pct": like_pct,
        "user_vote": user_vote,
        "recent_notes": [v for v in reversed(votes) if v.get("note")][:6],
    }


def _canonical_sport_code(raw_sport: Any) -> str:
    sp = str(raw_sport or "").strip().upper()
    if sp in ("SOCCER", "MLS", "EPL", "UCL", "UEL", "LALIGA", "SERIEA", "BUNDESLIGA", "LIGUE1"):
        return "SOC"
    if sp in ("TENNIS", "ATP", "WTA"):
        return "TEN"
    if sp in ("XFB", "CFL"):
        return "CFL"
    if sp in ("EURO", "EUROLEAGUE", "EUR"):
        return "EUR"
    if sp in ("NCAAB", "NCAAM"):
        return "CBB"
    if sp in ("NCAAF", "NCAAFB"):
        return "CFB"
    if sp == "MMA":
        return "UFC"
    return sp


def _has_not_kicked_off(row: Dict[str, Any], now_est: datetime) -> bool:
    """Returns True if the game has NOT kicked off yet (unstarted)."""
    if row.get("is_final") or row.get("is_live"):
        return False
    raw = row.get("raw") or {}
    st = str(row.get("status") or raw.get("status") or "").strip().lower()
    if st in ("inprogress", "in_progress", "halftime", "live", "finished", "closed", "final"):
        return False
    if raw.get("live_clock"):
        return False

    dt_val = raw.get("date") or row.get("match_datetime")
    if isinstance(dt_val, datetime):
        dt_naive = dt_val.astimezone(EASTERN).replace(tzinfo=None) if dt_val.tzinfo else dt_val
        if dt_naive.hour == 0 and dt_naive.minute == 0 and not raw.get("start_time_confirmed"):
            return dt_naive.date() >= now_est.date()
        return dt_naive > now_est.replace(tzinfo=None)
    return True


def _decorate_board_row_for_mobile(row: Dict[str, Any], sort_key: str) -> bool:
    """
    Attaches `max_pre_ai_cs`, `max_post_ai_cs`, `is_dt_qualifying`, `highlighted_markets`,
    and returns True if the game qualifies as a Highlighted game on the board.
    """
    markets = row.get("markets") or []
    sport = (row.get("sport") or row.get("sport_prefix") or "").upper()
    max_pre = 0
    max_post = 0
    max_ai: Optional[float] = None
    highlighted_markets: List[Dict[str, Any]] = []
    dt_qualifies = bool(is_decision_tree_game(row, ruleset="default", min_sources=2))
    row["is_dt_qualifying"] = dt_qualifies

    for m in markets:
        m_key = m.get("key") or "spread"
        src_cnt = int(m.get("source_count") or len(m.get("sources") or []))
        pre_cs = int(m.get("pre_ai_composite_score") or 0)
        post_cs = int(m.get("composite_score") or 0)
        if pre_cs > max_pre:
            max_pre = pre_cs
        if post_cs > max_post:
            max_post = post_cs
        if m.get("ai_score") is not None:
            try:
                f_ai = float(m["ai_score"])
                if max_ai is None or f_ai > max_ai:
                    max_ai = f_ai
            except (ValueError, TypeError):
                pass

        sport_thresh, _ = get_sport_composite_threshold(sport, m_key)
        opts = m.get("pick_options") or []
        has_dt_opt = any(o.get("is_dt_pick") for o in opts) or bool(m.get("dt_leaf_badge"))
        has_opt_highlight = any(
            o.get("has_b_green_outline")
            or o.get("is_dt_pick")
            or o.get("is_combined_pick")
            or o.get("is_betsy_pick")
            for o in opts
        )
        is_mkt_high = bool(
            has_dt_opt
            or (
                src_cnt >= 2
                and (
                    has_opt_highlight
                    or m.get("combined_badge")
                    or m.get("is_combined_chosen")
                    or pre_cs >= sport_thresh
                    or (m.get("ai_score") is not None and float(m.get("ai_score") or 0) >= 7.0)
                )
            )
        )
        m["is_dt_market"] = has_dt_opt
        m["is_mobile_highlighted"] = is_mkt_high

        best_opt = None
        for o in opts:
            if o.get("is_dt_pick") or o.get("has_b_green_outline") or o.get("is_combined_pick") or o.get("is_betsy_pick"):
                best_opt = o
                break
        if not best_opt and opts:
            best_opt = max(opts, key=lambda x: int(x.get("b_score") or x.get("composite_score") or 0))
        m["mobile_best_option"] = best_opt
        if is_mkt_high:
            highlighted_markets.append(m)

    focus_key = {
        "spread": "spread",
        "moneyline": "moneyline",
        "total": "total",
    }.get(sort_key)

    def _mkt_rank(m_item: Dict[str, Any]):
        if sort_key == "decision_tree":
            return (0 if m_item.get("is_dt_market") else 1, -int(m_item.get("composite_score") or 0))
        if focus_key and m_item.get("key") == focus_key:
            return (0, -int(m_item.get("composite_score") or 0))
        if sort_key == "pre_ai_cs":
            return (1 if not m_item.get("is_mobile_highlighted") else 0, -int(m_item.get("pre_ai_composite_score") or 0))
        if sort_key == "post_ai_cs":
            has_ai = 0 if (m_item.get("ai_box_has_score") or m_item.get("ai_score") is not None) else 1
            return (has_ai, -int(m_item.get("composite_score") or 0))
        return (0 if m_item.get("is_mobile_highlighted") else 1, -int(m_item.get("composite_score") or 0))

    ordered_markets = sorted(markets, key=_mkt_rank)
    row["mobile_ordered_markets"] = ordered_markets
    row["mobile_highlighted_markets"] = highlighted_markets
    row["max_pre_ai_cs"] = max_pre
    row["max_post_ai_cs"] = max_post
    row["max_ai_score"] = round(max_ai, 1) if max_ai is not None else None
    is_game_highlighted = bool(highlighted_markets or dt_qualifies)
    row["is_mobile_highlighted"] = is_game_highlighted
    return is_game_highlighted


def _fetch_golden_pikkit_props(limit: int = 120, is_public_paid: bool = False) -> List[Dict[str, Any]]:
    """
    Fetches Pikkit prop slip data & DraftKings/FanDuel differentials for the Golden Props tab,
    enriched with linked VSiN/AI 50-50 scores and deep-links to Prop Analysis + Live Goal Meter.
    """
    if is_public_paid:
        return []
    items: List[Dict[str, Any]] = []
    try:
        repo_dir = Path(settings.BASE_DIR).resolve().parent
        if str(repo_dir) not in sys.path:
            sys.path.insert(0, str(repo_dir))
        from pikkit_props_store import STAT_SUFFIX_MAP  # noqa: F401
    except Exception:
        pass

    stat_pretty = {
        "points": "Points",
        "rebounds": "Rebounds",
        "assists": "Assists",
        "threes": "3PM",
        "pts_reb_ast": "PRA",
        "pts_reb": "Pts+Reb",
        "pts_ast": "Pts+Ast",
        "reb_ast": "Reb+Ast",
        "stl_blk": "Stl+Blk",
        "steals": "Steals",
        "blocks": "Blocks",
        "shots": "Shots on Goal",
        "goals": "Goals",
        "saves": "Saves",
        "passing_yards": "Pass Yds",
        "rushing_yards": "Rush Yds",
        "receiving_yards": "Rec Yds",
        "receptions": "Receptions",
        "rush_rec_yards": "Rush+Rec Yds",
        "touchdowns": "TDs",
        "pass_tds": "Pass TDs",
        "pitcher_strikeouts": "Pitcher Ks",
        "strikeouts": "Strikeouts",
        "hits_runs_rbi": "H+R+RBI",
        "total_bases": "Total Bases",
        "hits": "Hits",
    }

    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(
                """
                SELECT pm.id, pm.sports_data_id, pm.sport, pm.game_date,
                       pm.away_team, pm.home_team, pm.player_name, pm.stat_type,
                       pm.line_value, pm.over_picks, pm.under_picks,
                       COALESCE(pm.paired_picks, pm.market_total_picks, pm.pop_pick_count, 0) AS slips,
                       pm.over_pick_pct, pm.over_odds_am, pm.under_odds_am,
                       pm.dk_line, pm.dk_over_odds_am, pm.dk_under_odds_am, pm.fd_line,
                       pm.dk_line_diff, pm.dk_edge_pct, pm.linked_mid,
                       COALESCE(tp.score_50_50, pm.score_50_50) AS eff_50_50,
                       tp.score_openai, tp.score_claude,
                       d.status, d.is_final, d.live_clock
                FROM sports.pikkit_prop_markets pm
                LEFT JOIN temp.picks tp ON tp.mid = pm.linked_mid
                LEFT JOIN sports.data d ON d.id = pm.sports_data_id
                WHERE COALESCE(pm.game_date, pm.created_at::timestamp) >= CURRENT_DATE - INTERVAL '1 day'
                  AND COALESCE(d.is_final, FALSE) IS NOT TRUE
                  AND (pm.dk_edge_pct IS NOT NULL OR COALESCE(pm.paired_picks, pm.market_total_picks, pm.pop_pick_count, 0) >= 3)
                ORDER BY
                    CASE WHEN COALESCE(pm.dk_edge_pct, 0) >= 5.0 THEN 0 ELSE 1 END,
                    COALESCE(pm.paired_picks, pm.market_total_picks, pm.pop_pick_count, 0) DESC,
                    COALESCE(pm.dk_edge_pct, -99) DESC
                LIMIT %s;
                """,
                (int(limit),),
            )
            rows = cur.fetchall()

        # Fallback to recent 14 days if early morning before today's Pikkit props sync
        if not rows:
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT pm.id, pm.sports_data_id, pm.sport, pm.game_date,
                           pm.away_team, pm.home_team, pm.player_name, pm.stat_type,
                           pm.line_value, pm.over_picks, pm.under_picks,
                           COALESCE(pm.paired_picks, pm.market_total_picks, pm.pop_pick_count, 0) AS slips,
                           pm.over_pick_pct, pm.over_odds_am, pm.under_odds_am,
                           pm.dk_line, pm.dk_over_odds_am, pm.dk_under_odds_am, pm.fd_line,
                           pm.dk_line_diff, pm.dk_edge_pct, pm.linked_mid,
                           COALESCE(tp.score_50_50, pm.score_50_50) AS eff_50_50,
                           tp.score_openai, tp.score_claude,
                           d.status, d.is_final, d.live_clock
                    FROM sports.pikkit_prop_markets pm
                    LEFT JOIN temp.picks tp ON tp.mid = pm.linked_mid
                    LEFT JOIN sports.data d ON d.id = pm.sports_data_id
                    WHERE COALESCE(pm.game_date, pm.created_at::timestamp) >= CURRENT_DATE - INTERVAL '14 days'
                      AND (pm.dk_edge_pct IS NOT NULL OR COALESCE(pm.paired_picks, pm.market_total_picks, pm.pop_pick_count, 0) >= 5)
                    ORDER BY COALESCE(pm.game_date, pm.created_at::timestamp) DESC,
                             COALESCE(pm.paired_picks, pm.market_total_picks, pm.pop_pick_count, 0) DESC
                    LIMIT %s;
                    """,
                    (int(limit),),
                )
                rows = cur.fetchall()

        for r in rows:
            (
                pm_id, sd_id, sport, g_date, away, home, player, stat_t,
                line_v, o_picks, u_picks, slips, o_pct, o_am, u_am,
                dk_line, dk_o_am, dk_u_am, fd_line, dk_diff, dk_edge,
                linked_mid, s_50, s_oai, s_cl, d_status, d_final, d_clock,
            ) = r
            over_pct = round(float(o_pct), 1) if o_pct is not None else (
                round(float(o_picks) / max(1, (int(o_picks or 0) + int(u_picks or 0))) * 100.0, 1)
                if (o_picks is not None and u_picks is not None and (o_picks + u_picks) > 0)
                else 50.0
            )
            under_pct = round(max(0.0, 100.0 - over_pct), 1)
            crowd_delta = round(abs(over_pct - 50.0) * 2.0, 1)

            # Determine recommended angle (DK differential direction or Pikkit crowd fade / heavy lean)
            lean_dir = "OVER" if over_pct >= 50.0 else "UNDER"
            if dk_diff is not None and float(dk_diff) != 0:
                # If DK line is lower than consensus, OVER has cushion; if higher, UNDER has cushion
                lean_dir = "OVER" if float(dk_diff) < 0 else "UNDER"
            elif over_pct >= 78.0 and int(slips or 0) >= 12:
                lean_dir = "UNDER (Crowd Fade)"

            is_golden = bool(
                (dk_edge is not None and float(dk_edge) >= 5.0)
                or (s_50 is not None and float(s_50) >= 6.8)
                or (int(slips or 0) >= 20 and over_pct >= 78.0)
            )

            stat_lbl = stat_pretty.get(str(stat_t or "").lower(), str(stat_t or "Prop").replace("_", " ").title())
            analysis_url = reverse("vsin_prop_analysis_detail", args=[int(linked_mid)]) if linked_mid else (
                f"{reverse('props_board')}?game_id={sd_id}" if sd_id else reverse("props_board")
            )
            time_lbl = ""
            if isinstance(g_date, datetime):
                time_lbl = g_date.strftime("%b %d · %I:%M %p").replace(" 0", " ")

            items.append({
                "id": pm_id,
                "sports_data_id": sd_id,
                "sport": (sport or "PROP").upper(),
                "time_label": time_lbl,
                "matchup": f"{away} @ {home}" if away and home else "",
                "player_name": player or "Player",
                "stat_label": stat_lbl,
                "line_value": f"{float(line_v):g}" if line_v is not None else "-",
                "lean_dir": lean_dir,
                "slips": int(slips or 0),
                "over_picks": int(o_picks or 0),
                "under_picks": int(u_picks or 0),
                "over_pct": over_pct,
                "under_pct": under_pct,
                "crowd_delta": crowd_delta,
                "dk_line": f"{float(dk_line):g}" if dk_line is not None else None,
                "fd_line": f"{float(fd_line):g}" if fd_line is not None else None,
                "dk_diff": f"{float(dk_diff):+g}" if dk_diff is not None else None,
                "dk_edge_pct": round(float(dk_edge), 1) if dk_edge is not None else None,
                "score_50_50": round(float(s_50), 1) if s_50 is not None else None,
                "is_golden": is_golden,
                "is_live": bool(not d_final and (d_clock or str(d_status or "").lower() in ("inprogress", "halftime", "live"))),
                "live_clock": d_clock or "",
                "linked_mid": linked_mid,
                "analysis_url": analysis_url,
                "search_blob": f"{player or ''} {away or ''} {home or ''} {sport or ''} {stat_lbl}".lower(),
            })
    except Exception as exc:
        print(f"[mobile-proto] Warning loading golden pikkit props: {exc}")
    return items


def _fetch_chao_and_vsin_tabs(is_public_paid: bool = False) -> Dict[str, List[Dict[str, Any]]]:
    """Loads Dr. Chao injury plays/props and active VSiN expert consensus plays."""
    if is_public_paid:
        return {"chao": [], "vsin": []}

    from .views import merge_vsin_picks, load_vsin_markdown_stream

    chao_items: List[Dict[str, Any]] = []
    vsin_items: List[Dict[str, Any]] = []
    try:
        cutoff_dt = timezone.now() - timedelta(days=7)
        markdown_rows, _, _ = load_vsin_markdown_stream(limit=500)
        md_mids = [r.get("mid") for r in markdown_rows if r.get("mid")]
        with transaction.atomic():
            db_rows = list(
                VsinPick.objects.filter(Q(created_at__gte=cutoff_dt) | Q(mid__in=md_mids))
                .order_by("-created_at", "-mid")[:800]
            )
        sd_ids = {p.sports_data_id for p in db_rows if p.sports_data_id and p.sports_data_id > 0}
        for mr in markdown_rows:
            if mr.get("sports_data_id"):
                sd_ids.add(mr["sports_data_id"])

        games_map: Dict[int, Dict[str, Any]] = {}
        if sd_ids:
            cols = [
                "id", "home_team", "away_team", "sport", "date",
                "away_score", "home_score", "away_reg_score", "home_reg_score",
                "status", "is_final", "close", "close_t", "close_ml", "total",
                "line_spread_dk", "line_total_dk", "line_moneyline_dk",
                "close_spread_pk", "close_total_pk", "close_ml_pk",
                "cover", "cover_t", "cover_ml", "live_clock", "trending_to",
            ]
            with connection.cursor() as cur:
                cur.execute(f"SELECT {', '.join(cols)} FROM sports.data WHERE id = ANY(%s);", (list(sd_ids),))
                c_names = [d[0] for d in cur.description]
                for r in cur.fetchall():
                    d = dict(zip(c_names, r))
                    games_map[d["id"]] = d

        merged = merge_vsin_picks(markdown_rows, db_rows, games_map=games_map)
        today_iso = datetime.now(EASTERN).date().isoformat()
        yest_iso = (datetime.now(EASTERN).date() - timedelta(days=1)).isoformat()

        for item in merged:
            ev_dt = str(item.get("event_date") or "")[:10]
            gm = games_map.get(item.get("sports_data_id") or 0) or {}
            is_fin = bool(gm.get("is_final") or item.get("result_label") in ("WIN", "LOSS", "PUSH"))
            # Show today + upcoming + recent graded from today/yesterday
            if ev_dt and ev_dt < yest_iso:
                continue
            if is_fin and ev_dt < today_iso:
                continue

            exp = str(item.get("expert_name") or "").strip()
            p_src = str(item.get("prop_source") or "").lower()
            is_chao = ("chao" in exp.lower() or "sic" in exp.lower() or p_src == "chao")
            mid = item.get("mid")
            sd_id = item.get("sports_data_id")
            if item.get("is_prop") and mid:
                url = reverse("vsin_prop_analysis_detail", args=[int(mid)])
            elif item.get("analysis_url"):
                url = item["analysis_url"]
            elif sd_id and int(sd_id) > 0:
                url = reverse("game_default_analysis_redirect", args=[int(sd_id)])
            else:
                url = reverse("vsin_picks")

            eff_score = item.get("score_50_50") if item.get("is_prop") and item.get("score_50_50") is not None else item.get("average_score")
            card = {
                "mid": mid,
                "sports_data_id": sd_id,
                "sport": (item.get("sport") or gm.get("sport") or "PICK").upper(),
                "expert_name": exp or "VSiN Specialist",
                "pick_text": item.get("pick_text") or "",
                "matchup": f"{gm.get('away_team')} @ {gm.get('home_team')}" if gm.get("away_team") and gm.get("home_team") else (item.get("matchup_label") or ""),
                "is_prop": bool(item.get("is_prop")),
                "score": round(float(eff_score), 1) if eff_score is not None else None,
                "result_label": item.get("result_label") or "PENDING",
                "result_class": item.get("result_class") or "pending",
                "live_clock": gm.get("live_clock") or "",
                "score_str": f"{int(gm['away_score'])}-{int(gm['home_score'])}" if gm.get("away_score") is not None and gm.get("home_score") is not None and (gm.get("is_final") or gm.get("live_clock")) else "",
                "url": url,
                "search_blob": f"{exp} {item.get('pick_text') or ''} {gm.get('away_team') or ''} {gm.get('home_team') or ''} {item.get('sport') or ''}".lower(),
            }
            if is_chao:
                chao_items.append(card)
            else:
                vsin_items.append(card)
    except Exception as exc:
        print(f"[mobile-proto] Warning loading Chao/VSiN items: {exc}")

    chao_items.sort(key=lambda x: (0 if x["result_label"] == "PENDING" else 1, -(x["score"] or 0.0)))
    vsin_items.sort(key=lambda x: (0 if x["result_label"] == "PENDING" else 1, -(x["score"] or 0.0)))
    return {"chao": chao_items[:80], "vsin": vsin_items[:100]}


def _fetch_in_play_hub_data(is_public_paid: bool = False) -> Dict[str, Any]:
    """
    Builds the Center Red `IN-PLAY` Hub:
    1. Live NHL Period / Intermission telemetry & scanner alerts (`nhl_live_scanner_state.json` + live NHL games).
    2. Live Shot-Quality / Opportunity Regression alerts (`sports.live_opportunity_alerts`).
    3. All Pre-Game Qualified Games (today & active overnight) with current status (`WIN` / `LOSS` / `COVERING` / `TRAILING`)
       and a 1-tap `Analyze: Should I Jump Back In?` trigger!
    4. All currently Live In-Progress games on the board.
    """
    today_est = datetime.now(EASTERN).date()
    yest_est = today_est - timedelta(days=1)

    # 1. Live games from board
    live_rows: List[Dict[str, Any]] = []
    nhl_period_games: List[Dict[str, Any]] = []
    try:
        with transaction.atomic():
            cand_rows = fetch_board_rows(
                sport="ALL",
                is_historical=False,
                board_dates=[yest_est, today_est],
                ai_model="moe",
            )
        live_rows = [r for r in cand_rows if r.get("is_live") and not r.get("is_final")]
        attach_composite_scores(live_rows)
        if is_public_paid:
            live_rows = [sanitize_board_row_for_public(r) for r in live_rows]
        for lr in live_rows:
            _decorate_board_row_for_mobile(lr, "starting_soon")
            if (lr.get("sport") or lr.get("sport_prefix") or "").upper() == "NHL":
                nhl_period_games.append(lr)
    except Exception as exc:
        print(f"[mobile-proto] Warning fetching live rows: {exc}")

    # 2. NHL Intermission state file + Live Opportunity DB alerts
    scanner_alerts: List[Dict[str, Any]] = []
    if not is_public_paid:
        try:
            repo_dir = Path(settings.BASE_DIR).resolve().parent
            nhl_state_path = repo_dir / "logs" / "nhl_live_scanner_state.json"
            if nhl_state_path.is_file():
                nhl_state = json.loads(nhl_state_path.read_text(encoding="utf-8"))
                if isinstance(nhl_state, dict):
                    for k, meta in list(nhl_state.items())[-12:]:
                        ts_s = str((meta or {}).get("timestamp") or "")
                        if ts_s[:10] >= yest_est.isoformat():
                            scanner_alerts.append({
                                "kind": "NHL INTERMISSION",
                                "sport": "NHL",
                                "badge": (meta or {}).get("leaf_code") or "NHL-LIVE",
                                "headline": (meta or {}).get("instruction") or k,
                                "details": f"Triggered {ts_s[11:16]} UTC",
                                "sports_data_id": None,
                            })
        except Exception:
            pass

        try:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT game_id, sport, away_team, home_team, fav_team, details, alerted_at
                    FROM sports.live_opportunity_alerts
                    WHERE alerted_at >= NOW() - INTERVAL '20 hours'
                    ORDER BY alerted_at DESC
                    LIMIT 15;
                    """
                )
                for gid, sp, aw, hm, fav, det, al_at in cur.fetchall():
                    clean_det = re.sub(r"[*_`]", "", str(det or "")).strip()
                    first_lines = [ln.strip() for ln in clean_det.splitlines() if ln.strip()][:3]
                    scanner_alerts.append({
                        "kind": "LIVE SHOT QUALITY" if "shot quality" in clean_det.lower() else "LIVE REGRESSION",
                        "sport": (sp or "LIVE").upper(),
                        "badge": f"{aw} @ {hm}",
                        "headline": first_lines[0] if first_lines else f"Live edge on {fav or hm}",
                        "details": " · ".join(first_lines[1:]) if len(first_lines) > 1 else "",
                        "sports_data_id": gid,
                        "analysis_url": f"/betsy/games/{gid}/spread/home/?live=1#live-in-play-section" if gid else "",
                    })
        except Exception:
            pass

    # 3. Pre-Game Qualified Games (from AutomatedAlert + GameAnalysisSnapshot + today's highlighted started/final games)
    qualified_games: List[Dict[str, Any]] = []
    try:
        cutoff_q = timezone.now() - timedelta(hours=24)
        qual_map: Dict[tuple, Dict[str, Any]] = {}

        # A) Automated pregame alerts
        for al in AutomatedPickAlert.objects.select_related("snapshot").filter(created_at__gte=cutoff_q).order_by("-created_at")[:80]:
            key = (al.sports_data_id, al.market)
            if key not in qual_map:
                qual_map[key] = {
                    "sports_data_id": al.sports_data_id,
                    "market": al.market,
                    "pick": al.pick,
                    "selection_text": al.snapshot.selection_text if al.snapshot else "",
                    "ai_score": round(float(al.average_score), 1) if al.average_score is not None else None,
                    "source_tag": f"Auto-Qualified ({al.source_count} books · Gap {al.combined_gap:+.0f}%)",
                    "snapshot_id": str(al.snapshot_id) if al.snapshot_id else "",
                }

        # B) Graded pregame GameAnalysisSnapshots
        snaps = (
            GameAnalysisSnapshot.objects.filter(created_at__gte=cutoff_q, sports_data_id__gt=0)
            .prefetch_related("attempts")
            .order_by("-created_at")[:120]
        )
        for sn in snaps:
            key = (sn.sports_data_id, sn.market)
            if key in qual_map:
                continue
            done_scores = [float(a.score) for a in sn.attempts.all() if a.status == "complete" and a.score is not None]
            if not done_scores:
                continue
            avg_s = round(sum(done_scores) / len(done_scores), 1)
            if avg_s < 6.0:
                continue
            qual_map[key] = {
                "sports_data_id": sn.sports_data_id,
                "market": sn.market,
                "pick": sn.pick,
                "selection_text": sn.selection_text or "",
                "ai_score": avg_s,
                "source_tag": f"BetsyGPT Pre-Game Qualified (AI {avg_s}/10)",
                "snapshot_id": str(sn.id),
            }

        # Batch fetch latest `sports.data` state for all qualified games + also check today's started games with high Pre-AI [B]
        q_gids = list({k[0] for k in qual_map.keys() if k[0]})
        db_games: Dict[int, Dict[str, Any]] = {}
        with transaction.atomic(), connection.cursor() as cur:
            if q_gids:
                cur.execute("SELECT * FROM sports.data WHERE id = ANY(%s);", (q_gids,))
                cols = [d[0] for d in cur.description]
                for r in cur.fetchall():
                    rd = dict(zip(cols, r))
                    db_games[rd["id"]] = rd

            # Also pull today's live or finished games that had strong pre-game splits so the list is rich even early/mid-day
            cur.execute(
                """
                SELECT * FROM sports.data
                WHERE date >= CURRENT_DATE - INTERVAL '14 hours'
                  AND date <= NOW() + INTERVAL '6 hours'
                  AND (is_final IS TRUE OR status IN ('inprogress', 'halftime', 'finished') OR live_clock IS NOT NULL)
                ORDER BY is_final ASC, date DESC
                LIMIT 60;
                """
            )
            cols2 = [d[0] for d in cur.description]
            for r in cur.fetchall():
                rd = dict(zip(cols2, r))
                gid = rd["id"]
                if gid not in db_games:
                    db_games[gid] = rd
                # Check if any market on this started/final game qualified pregame by [B] threshold
                norm = normalize_board_row(rd)
                attach_composite_scores([norm])
                sp_u = (norm.get("sport") or "").upper()
                for m in norm.get("markets") or []:
                    mk = m.get("key") or "spread"
                    if (gid, mk) in qual_map:
                        continue
                    thresh, _ = get_sport_composite_threshold(sp_u, mk)
                    pre_b = int(m.get("pre_ai_composite_score") or 0)
                    if pre_b >= thresh:
                        best_side = m.get("best_composite_side") or "home"
                        qual_map[(gid, mk)] = {
                            "sports_data_id": gid,
                            "market": mk,
                            "pick": best_side,
                            "selection_text": "",
                            "ai_score": None,
                            "pre_b": pre_b,
                            "source_tag": f"Pre-Game [B] {pre_b} Qualified (≥{thresh})",
                            "snapshot_id": "",
                        }

        # Decorate each qualified game with W/L or Live Covering/Trailing + "Analyze: Jump Back In?" action
        latest_inplay_by_gid: Dict[int, LiveInPlayAnalysis] = {}
        if db_games:
            for lip in LiveInPlayAnalysis.objects.filter(sports_data_id__in=list(db_games.keys()), status="complete").order_by("-created_at")[:60]:
                if lip.sports_data_id not in latest_inplay_by_gid:
                    latest_inplay_by_gid[lip.sports_data_id] = lip

        for (gid, mkt), qinfo in qual_map.items():
            raw = db_games.get(gid)
            if not raw:
                continue
            spec = next((sp for sp in MARKET_SPECS if sp["key"] == mkt), None)
            line_val = first_present(raw, spec["line_fields"], mkt) if spec else None
            pick_side = qinfo["pick"]
            away = raw.get("away_team") or "Away"
            home = raw.get("home_team") or "Home"

            if qinfo.get("selection_text"):
                sel_lbl = qinfo["selection_text"]
            elif mkt == "total":
                sel_lbl = f"{pick_side.upper()} {line_val:g}" if line_val is not None else pick_side.upper()
            elif mkt == "spread":
                team_lbl = home if pick_side == "home" else away
                signed_l = (float(line_val) if pick_side == "home" else -float(line_val)) if line_val is not None else None
                sel_lbl = f"{team_lbl} {signed_l:+g}" if signed_l is not None else f"{team_lbl} Spread"
            else:
                team_lbl = home if pick_side == "home" else away
                sel_lbl = f"{team_lbl} ML"

            is_final = bool(raw.get("is_final") or str(raw.get("status") or "").lower() in ("finished", "closed"))
            is_live = bool(not is_final and (raw.get("live_clock") or str(raw.get("status") or "").lower() in ("inprogress", "halftime", "live")))

            status_badge = "UPCOMING"
            status_tone = "upcoming"
            if is_final:
                win_side = grade_market_outcome(raw, mkt, line_val, pick=pick_side)
                if win_side and win_side.lower() == "push":
                    status_badge = "PUSH"
                    status_tone = "amber"
                elif win_side and win_side.lower() == pick_side.lower():
                    status_badge = "WIN ✅"
                    status_tone = "win"
                elif win_side:
                    status_badge = "LOSS ❌"
                    status_tone = "loss"
                else:
                    status_badge = "FINAL"
                    status_tone = "neutral"
            elif is_live:
                cov = check_live_covering(raw, mkt, pick_side, line_val)
                if cov == "covering":
                    status_badge = "LIVE · COVERING 🟢"
                    status_tone = "win"
                elif cov == "failing":
                    status_badge = "LIVE · TRAILING 🔴"
                    status_tone = "loss"
                else:
                    status_badge = "LIVE · IN-PLAY 🟡"
                    status_tone = "amber"

            score_str = extract_game_result_score(raw, mkt) or (
                f"{int(raw['away_score'])}-{int(raw['home_score'])}"
                if raw.get("away_score") is not None and raw.get("home_score") is not None and (is_live or is_final)
                else ""
            )
            live_line_summary = ""
            if is_live:
                l_parts = []
                if raw.get("live_spread") is not None:
                    l_parts.append(f"Live {home} {float(raw['live_spread']):+g}")
                if raw.get("live_total") is not None:
                    l_parts.append(f"Live O/U {float(raw['live_total']):g}")
                live_line_summary = " · ".join(l_parts)

            prev_lip = latest_inplay_by_gid.get(gid)
            qualified_games.append({
                "sports_data_id": gid,
                "sport": (raw.get("sport") or "").upper(),
                "matchup": f"{away} @ {home}",
                "market": mkt,
                "pick": pick_side,
                "selection_label": sel_lbl,
                "source_tag": qinfo["source_tag"],
                "ai_score": qinfo.get("ai_score"),
                "pre_b": qinfo.get("pre_b"),
                "is_live": is_live,
                "is_final": is_final,
                "status_badge": status_badge,
                "status_tone": status_tone,
                "score_str": score_str,
                "live_clock": raw.get("live_clock") or ("Final" if is_final else "Pre-Game"),
                "trending_to": raw.get("trending_to") or "",
                "live_line_summary": live_line_summary,
                "run_inplay_url": reverse("run_live_in_play_game", args=[gid]),
                "detail_url": f"{reverse('game_analysis_detail', args=[gid, mkt, pick_side])}?live=1#live-in-play-section",
                "latest_inplay_text": (prev_lip.analysis_text or "")[:600] if (prev_lip and not is_public_paid) else "",
                "latest_inplay_score": prev_lip.score if prev_lip else None,
                "sort_bucket": 0 if is_live else (1 if not is_final else 2),
                "search_blob": f"{away} {home} {raw.get('sport') or ''} {sel_lbl} {status_badge}".lower(),
            })

        qualified_games.sort(key=lambda x: (x["sort_bucket"], -(x["ai_score"] or 0.0), -(x["pre_b"] or 0)))
    except Exception as exc:
        print(f"[mobile-proto] Warning loading pregame qualified games: {exc}")

    live_wins = sum(1 for q in qualified_games if q["is_final"] and q["status_tone"] == "win")
    live_losses = sum(1 for q in qualified_games if q["is_final"] and q["status_tone"] == "loss")
    live_active_cnt = sum(1 for q in qualified_games if q["is_live"])

    return {
        "live_rows": live_rows,
        "nhl_period_games": nhl_period_games,
        "scanner_alerts": scanner_alerts,
        "qualified_games": qualified_games[:60],
        "qualified_record": f"{live_wins}-{live_losses}",
        "qualified_live_count": live_active_cnt,
    }


@login_required
def mobile_prototype(request):
    from .views import is_free_user, is_public_paid_request, is_vip_user, is_admin_user, load_consensus

    if is_free_user(request.user, request):
        return render(request, "sports/beta_access.html")

    is_public_paid = is_public_paid_request(request)
    is_vip = is_vip_user(request.user, request)
    is_admin = is_admin_user(request.user)
    scrub_books = bool(is_public_paid or not is_vip)

    raw_tab = (request.GET.get("tab") or "betsy_gpt").strip().lower()
    plays_subfilter = "all"
    if raw_tab == "chao":
        active_tab = "plays"
        plays_subfilter = "chao"
    elif raw_tab == "vsin":
        active_tab = "plays"
        plays_subfilter = "vsin"
    elif raw_tab in ("betsy_gpt", "board"):
        active_tab = "betsy_gpt"
    elif raw_tab in ("plays", "in_play", "golden_props"):
        active_tab = raw_tab
    else:
        active_tab = "betsy_gpt"

    selected_sort = (request.GET.get("sort") or "stars_aligned").strip().lower()
    valid_sorts = {k for k, _ in MOBILE_SORT_CHOICES}
    if selected_sort not in valid_sorts:
        selected_sort = "stars_aligned"

    selected_sport = (request.GET.get("sport") or "ALL").strip().upper()
    show_all_games = (request.GET.get("scope") or "").strip().lower() == "all"
    search_query = (request.GET.get("q") or "").strip()

    now_est = datetime.now(EASTERN)
    today_dt = now_est.date()
    raw_date = (request.GET.get("date") or "").strip()
    selected_date = parse_board_date(raw_date) if raw_date else today_dt
    norm_selected_sport = _canonical_sport_code(selected_sport) if selected_sport != "ALL" else "ALL"

    # 1. Fetch Full Active Board Slate across ALL sports so per-sport total & unstarted counts are exact
    #    and `Show All` (`scope=all`) truly displays every game on the slate (even 0/1-source games).
    all_slate_rows: List[Dict[str, Any]] = []
    board_rows: List[Dict[str, Any]] = []
    try:
        with transaction.atomic():
            if search_query:
                hits = search_active_week_games(query_str=search_query, sport="ALL", limit=80, include_finished=False)
                all_slate_rows = fetch_board_rows(
                    game_ids=[h["id"] for h in hits],
                    sport="ALL",
                    is_historical=False,
                    ai_model="moe",
                )
            else:
                all_slate_rows = fetch_board_rows(
                    board_date=selected_date,
                    sport="ALL",
                    is_historical=False,
                    ai_model="moe",
                )
                all_slate_rows = [r for r in all_slate_rows if not r.get("is_final")]
                if len([r for r in all_slate_rows if _has_not_kicked_off(r, now_est)]) < 4 and not raw_date:
                    tmr_rows = fetch_board_rows(
                        board_date=today_dt + timedelta(days=1),
                        sport="ALL",
                        is_historical=False,
                        ai_model="moe",
                    )
                    seen_ids = {r["id"] for r in all_slate_rows}
                    for tr in tmr_rows:
                        if tr["id"] not in seen_ids and not tr.get("is_final"):
                            all_slate_rows.append(tr)

            if norm_selected_sport == "ALL":
                board_rows = list(all_slate_rows)
            else:
                board_rows = [
                    r for r in all_slate_rows
                    if _canonical_sport_code(r.get("sport") or r.get("sport_prefix")) == norm_selected_sport
                ]

            user_preds, cnt_lookup, _ = load_consensus(board_rows, request.user)
            attach_consensus(
                board_rows,
                user_preds,
                cnt_lookup,
                active_filter="decision_tree" if selected_sort == "decision_tree" else None,
                min_sources=DEFAULT_MIN_SOURCES,
                model_type="moe",
            )
            eff_sort_key = "total_combined" if selected_sort == "decision_tree" else selected_sort
            board_rows = sort_board_rows(board_rows, eff_sort_key)
            if scrub_books:
                board_rows = [sanitize_board_row_for_public(r) for r in board_rows]
    except Exception as exc:
        print(f"[mobile-proto] Warning loading board rows: {exc}")

    # Build 2-row compact Sport Icon Cards (hiding 0-game sports & attaching unstarted game counts)
    sport_total_counts: Counter = Counter()
    sport_unstarted_counts: Counter = Counter()
    for r in all_slate_rows:
        sp_code = _canonical_sport_code(r.get("sport") or r.get("sport_prefix"))
        if not sp_code:
            continue
        sport_total_counts[sp_code] += 1
        sport_total_counts["ALL"] += 1
        if _has_not_kicked_off(r, now_est):
            sport_unstarted_counts[sp_code] += 1
            sport_unstarted_counts["ALL"] += 1

    sport_cards: List[Dict[str, Any]] = []
    for code, label, icon, icon_color in MOBILE_SPORT_META:
        tot_c = int(sport_total_counts.get(code, 0))
        unst_c = int(sport_unstarted_counts.get(code, 0))
        is_act = (code == norm_selected_sport)
        if code != "ALL" and tot_c == 0 and not is_act:
            continue
        sport_cards.append({
            "code": code,
            "label": label,
            "icon": icon,
            "icon_color": icon_color,
            "is_active": is_act,
            "total_count": tot_c,
            "unstarted_count": unst_c,
        })
    sport_grid_cols = math.ceil(len(sport_cards) / 2) if len(sport_cards) > 5 else max(1, len(sport_cards))

    highlighted_rows: List[Dict[str, Any]] = []
    dt_rows: List[Dict[str, Any]] = []
    chao_health_games: List[Dict[str, Any]] = []
    for r in board_rows:
        is_high = _decorate_board_row_for_mobile(r, selected_sort)
        if is_high:
            highlighted_rows.append(r)
        if r.get("is_dt_qualifying"):
            dt_rows.append(r)
        if r.get("health_diff") is not None and abs(float(r.get("health_diff") or 0.0)) >= 4.0:
            chao_health_games.append(r)

    if selected_sort == "decision_tree":
        board_rows.sort(key=lambda r: (0 if r.get("is_dt_qualifying") else 1))
        filtered_focus_rows = dt_rows
    else:
        filtered_focus_rows = highlighted_rows

    display_board_rows = board_rows if (show_all_games or search_query) else filtered_focus_rows

    # 2. Load Chao, VSiN, In-Play, and Golden Props tabs
    cv_tabs = _fetch_chao_and_vsin_tabs(is_public_paid=scrub_books)
    in_play_data = _fetch_in_play_hub_data(is_public_paid=scrub_books)
    golden_props = _fetch_golden_pikkit_props(limit=120, is_public_paid=scrub_books)

    feedback_summary = _load_feedback_summary(username=request.user.username if request.user.is_authenticated else "")

    context = {
        "is_mobile_prototype": True,
        "is_public_paid": is_public_paid,
        "is_vip": is_vip,
        "is_admin": is_admin,
        "scrub_books": scrub_books,
        "active_tab": active_tab,
        "plays_subfilter": plays_subfilter,
        "plays_badge_count": len(cv_tabs["chao"]) + len(cv_tabs["vsin"]),
        "selected_sort": selected_sort,
        "sort_choices": MOBILE_SORT_CHOICES,
        "selected_sport": norm_selected_sport,
        "sport_cards": sport_cards,
        "sport_grid_cols": sport_grid_cols,
        "show_all_games": show_all_games,
        "search_query": search_query,
        "board_rows": display_board_rows,
        "highlighted_count": len(filtered_focus_rows),
        "total_board_count": len(board_rows),
        "chao_picks": cv_tabs["chao"],
        "chao_health_games": chao_health_games[:25],
        "vsin_picks": cv_tabs["vsin"],
        "in_play": in_play_data,
        "golden_props": golden_props,
        "feedback": feedback_summary,
        "classic_site_url": "/betsy/?classic=1",
    }
    resp = render(request, "sports/mobile_prototype.html", context)
    if (request.GET.get("mobile") or "").strip().lower() in ("1", "true", "yes"):
        resp.delete_cookie("betsy_classic_board")
    return resp


@login_required
def mobile_inplay_status_api(request, analysis_id: int):
    lip = LiveInPlayAnalysis.objects.filter(pk=int(analysis_id)).first()
    if not lip:
        return JsonResponse({"ok": False, "error": "In-play analysis not found."}, status=404)
    return JsonResponse({
        "ok": True,
        "id": lip.id,
        "status": lip.status,
        "provider_label": lip.provider_label or lip.provider,
        "live_score": lip.live_score or "",
        "score": lip.score,
        "analysis_text": lip.analysis_text or "",
        "error_message": lip.error_message or "",
    })


@login_required
@require_POST
def mobile_feedback_api(request):
    try:
        payload = json.loads(request.body.decode("utf-8")) if request.body else {}
    except Exception:
        payload = {}
    vote = str(payload.get("vote") or "").strip().lower()
    note = str(payload.get("note") or "").strip()[:300]
    if vote not in ("better", "classic"):
        return JsonResponse({"ok": False, "error": "Invalid vote option."}, status=400)

    path = _feedback_file_path()
    votes: List[Dict[str, Any]] = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                votes = loaded
        except Exception:
            votes = []

    uname = request.user.username if request.user.is_authenticated else "anon"
    # Replace user's prior vote unless they added a new note
    votes = [v for v in votes if v.get("username") != uname]
    votes.append({
        "username": uname,
        "vote": vote,
        "note": note,
        "created_at": datetime.now(EASTERN).strftime("%Y-%m-%d %I:%M %p ET"),
    })
    path.write_text(json.dumps(votes, indent=2), encoding="utf-8")
    summary = _load_feedback_summary(username=uname)
    return JsonResponse({"ok": True, "summary": summary})
