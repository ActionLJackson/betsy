import re
import unicodedata
from collections import Counter
from datetime import date, datetime
from decimal import Decimal

from django.db import connection


SPORT_CHOICES = [
    "ALL",
    "MLB",
    "NBA",
    "NHL",
    "NFL",
    "CFB",
    "CBB",
    "XFB",
    "SOC",
    "TEN",
    "UFC",
    "WNBA",
    "WOR",
    "SNB",
]

SORT_CHOICES = [
    ("time", "Game time"),
    ("sides", "Largest combined side gap"),
    ("spread", "Largest spread gap"),
    ("moneyline", "Largest moneyline gap"),
    ("total", "Largest total gap"),
    ("cash_majority", "Combined cash majority vs 50%"),
    ("total_combined", "Team total combined gap"),
]

MIN_SOURCE_CHOICES = [1, 2, 3, 4]
DEFAULT_MIN_SOURCES = 2
MAJOR_SPORTS = {"WNBA", "NBA", "NHL", "MLB", "NFL", "CFB", "UFC", "MLS", "XFB"}

MARKET_PICK_OPTIONS = {
    "spread": ("away", "home", "pass"),
    "moneyline": ("away", "home", "pass"),
    "total": ("over", "under", "pass"),
}

PICK_LABELS = {
    "away": "Away",
    "home": "Home",
    "over": "Over",
    "under": "Under",
    "pass": "Pass",
}

MARKET_SPECS = [
    {
        "key": "spread",
        "label": "Spread",
        "line_fields": ("close_spread_pk", "line_spread_dk", "close"),
        "sources": [
            ("dk", "DK", "tickets_dk", "cash_dk", False),
            ("circa", "Circa", "tickets_circa", "cash_circa", False),
            ("pikkit", "Pikkit", "tickets_pk", "cash_pk", True),
            ("sbd", "SBD", "tickets_sbd", "cash_sbd", False),
        ],
    },
    {
        "key": "moneyline",
        "label": "Moneyline",
        "line_fields": ("close_ml_pk", "line_moneyline_dk", "close_ml"),
        "sources": [
            ("dk", "DK", "tickets_dk_ml", "cash_dk_ml", False),
            ("circa", "Circa", "tickets_circa_ml", "cash_circa_ml", False),
            ("pikkit", "Pikkit", "tickets_pk_ml", "cash_pk_ml", True),
            ("sbd", "SBD", "tickets_sbd_ml", "cash_sbd_ml", False),
        ],
    },
    {
        "key": "total",
        "label": "Total",
        "cash_minus_tickets": True,
        "line_fields": ("close_total_pk", "line_total_dk", "close_t", "total"),
        "sources": [
            ("dk", "DK", "tickets_dk_t", "cash_dk_t", False),
            ("circa", "Circa", "tickets_circa_t", "cash_circa_t", False),
            ("pikkit", "Pikkit", "tickets_pk_t", "cash_pk_t", False),
            ("sbd", "SBD", "tickets_sbd_t", "cash_sbd_t", False),
        ],
    },
]


BOARD_SQL = """
    SELECT
        d.id,
        d.date,
        d.sport,
        d.away_team,
        d.home_team,
        d.rot,
        d.dk_id,
        d.close,
        d.close_ml,
        d.close_t,
        d.total,
        d.wager_sum,
        d.wager_sum_ml,
        d.raw_tix_sum,
        d.tickets,
        d.cash,
        d.tickets_pg_ml,
        d.cash_pg_ml,
        d.tickets_t,
        d.cash_t,
        d.tickets_dk,
        d.cash_dk,
        d.tickets_dk_ml,
        d.cash_dk_ml,
        d.tickets_dk_t,
        d.cash_dk_t,
        d.tickets_circa,
        d.cash_circa,
        d.tickets_circa_ml,
        d.cash_circa_ml,
        d.tickets_circa_t,
        d.cash_circa_t,
        d.tickets_pk,
        d.cash_pk,
        d.tickets_pk_ml,
        d.cash_pk_ml,
        d.tickets_pk_t,
        d.cash_pk_t,
        d.tickets_sbd,
        d.cash_sbd,
        d.tickets_sbd_ml,
        d.cash_sbd_ml,
        d.tickets_sbd_t,
        d.cash_sbd_t,
        d.total_wagered_pk,
        d.num_bets_pk,
        d.lm_spread_change_pk,
        d.lm_total_change_pk,
        d.lm_ml_change_pk,
        d.close_spread_pk,
        d.close_total_pk,
        d.close_ml_pk,
        d.line_spread_dk,
        d.line_total_dk,
        d.line_moneyline_dk,
        d.is_final,
        d.is_overtime,
        d.away_score,
        d.home_score,
        d.cover,
        d.cover_ml,
        d.cover_t
    FROM sports.data d
    WHERE d.date::date = %s::date
      AND (
        d.dk_id IS NOT NULL
        OR d.tickets_dk IS NOT NULL
        OR d.tickets_dk_t IS NOT NULL
        OR d.tickets_dk_ml IS NOT NULL
      )
      AND UPPER(d.sport) NOT IN ('BOX', 'BOXING', 'CBASE')
      {sport_filter}
    ORDER BY left(d.sport, 3), d.date, d.away_team, d.home_team
"""


BOARD_RANGE_SQL = """
    SELECT
        d.id,
        d.date,
        d.sport,
        d.away_team,
        d.home_team,
        d.rot,
        d.dk_id,
        d.close,
        d.close_ml,
        d.close_t,
        d.total,
        d.wager_sum,
        d.wager_sum_ml,
        d.raw_tix_sum,
        d.tickets,
        d.cash,
        d.tickets_pg_ml,
        d.cash_pg_ml,
        d.tickets_t,
        d.cash_t,
        d.tickets_dk,
        d.cash_dk,
        d.tickets_dk_ml,
        d.cash_dk_ml,
        d.tickets_dk_t,
        d.cash_dk_t,
        d.tickets_circa,
        d.cash_circa,
        d.tickets_circa_ml,
        d.cash_circa_ml,
        d.tickets_circa_t,
        d.cash_circa_t,
        d.tickets_pk,
        d.cash_pk,
        d.tickets_pk_ml,
        d.cash_pk_ml,
        d.tickets_pk_t,
        d.cash_pk_t,
        d.tickets_sbd,
        d.cash_sbd,
        d.tickets_sbd_ml,
        d.cash_sbd_ml,
        d.tickets_sbd_t,
        d.cash_sbd_t,
        d.total_wagered_pk,
        d.num_bets_pk,
        d.lm_spread_change_pk,
        d.lm_total_change_pk,
        d.lm_ml_change_pk,
        d.close_spread_pk,
        d.close_total_pk,
        d.close_ml_pk,
        d.line_spread_dk,
        d.line_total_dk,
        d.line_moneyline_dk,
        d.is_final,
        d.is_overtime,
        d.away_score,
        d.home_score,
        d.cover,
        d.cover_ml,
        d.cover_t
    FROM sports.data d
    WHERE d.date::date >= %s::date AND d.date::date <= %s::date
      AND (
        d.dk_id IS NOT NULL
        OR d.tickets_dk IS NOT NULL
        OR d.tickets_dk_t IS NOT NULL
        OR d.tickets_dk_ml IS NOT NULL
      )
      AND UPPER(d.sport) NOT IN ('BOX', 'BOXING', 'CBASE')
      {sport_filter}
    ORDER BY d.date DESC, left(d.sport, 3), d.away_team, d.home_team
"""


def parse_board_date(value):
    if not value:
        return date.today()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return date.today()


def fetch_board_rows(board_date=None, sport="ALL", is_historical=False, start_date=None, end_date=None):
    sport = (sport or "ALL").upper()
    if is_historical and start_date and end_date:
        params = [start_date, end_date]
        sport_filter = ""
        if sport != "ALL":
            sport_filter = "AND left(d.sport, 3) = %s"
            params.append(sport[:3])
        sql = BOARD_RANGE_SQL.format(sport_filter=sport_filter)
    else:
        board_date = board_date or date.today()
        params = [board_date]
        sport_filter = ""
        if sport != "ALL":
            sport_filter = "AND left(d.sport, 3) = %s"
            params.append(sport[:3])
        sql = BOARD_SQL.format(sport_filter=sport_filter)

    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        columns = [col[0] for col in cursor.description]
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
    board_rows = [normalize_board_row(row) for row in rows]
    board_rows = [r for r in board_rows if (r.get("sport_prefix") or "").upper() not in ("BOX", "BOXING", "CBASE")]
    if is_historical:
        board_rows = [r for r in board_rows if r.get("is_final")]
    else:
        board_rows = [r for r in board_rows if not r.get("is_final")]
    attach_vsin_picks(board_rows)
    apply_vsin_consensus(board_rows)
    return board_rows


def clean_vsin_pick_text(text):
    if not text:
        return ""
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)
    text = re.sub(r'\(/propicks/game/\?[^)]+\)', '', text)
    return text.strip()


def attach_vsin_picks(rows):
    if not rows:
        return
    game_ids = [r["id"] for r in rows if r.get("id")]
    dk_ids = [r["dk_id"] for r in rows if r.get("dk_id")]

    if not game_ids:
        return

    sql = """
        SELECT d.id AS game_id,
               p.expert_name, p.pick_text, p.average_score, p.prop, p.mid, p.vsingameid
        FROM temp.picks p
        JOIN sports.data d ON (
            (
                p.sports_data_id = d.id
                OR (
                    p.sports_data_id IS NULL
                    AND p.vsingameid IS NOT NULL AND p.vsingameid != '' AND p.vsingameid = d.dk_id
                )
            )
            AND (
                CASE 
                    WHEN p.vsingameid ~ '^[0-9]{8}' THEN d.date::date = to_date(substring(p.vsingameid from 1 for 8), 'YYYYMMDD')
                    WHEN UPPER(d.sport) SIMILAR TO '%%(UFC|MMA|TEN|TENNIS|GOLF)%%' THEN true
                    WHEN p.created_at IS NOT NULL THEN d.date::date = p.created_at::date
                    ELSE true
                END
            )
        )
        WHERE d.id IN %s;
    """
    picks_by_game = {}
    with connection.cursor() as cursor:
        try:
            cursor.execute(sql, [tuple(game_ids)])
            seen_keys = set()
            for gid, expert, pick_text, avg_score, is_prop, mid, vsingameid in cursor.fetchall():
                if not gid:
                    continue
                if gid not in picks_by_game:
                    picks_by_game[gid] = []

                clean_text = clean_vsin_pick_text(pick_text)
                expert_clean = (expert or "VSiN Expert").strip()
                dedup_key = (gid, expert_clean.lower(), clean_text.lower())
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                is_prop_flag = is_derivative_or_prop(clean_text, is_prop)

                picks_by_game[gid].append({
                    "mid": mid,
                    "expert": expert_clean,
                    "text": clean_text or "",
                    "raw_text": pick_text or "",
                    "score": avg_score,
                    "is_prop": is_prop_flag,
                    "vsingameid": vsingameid or "",
                })
        except Exception:
            pass

    for r in rows:
        gid = r.get("id")
        picks = picks_by_game.get(gid, [])
        r["vsin_count"] = len(picks)
        r["vsin_picks"] = picks
        r["vsin_has_overlap"] = bool(picks)
        if picks:
            tooltip_lines = [f"{len(picks)} VSiN Expert Pick{'s' if len(picks) > 1 else ''}:"]
            for p in picks:
                score_str = f" [AI: {int(round(p['score']))}]" if p.get("score") is not None else ""
                prop_tag = " (Prop/1H)" if p.get("is_prop") else ""
                tooltip_lines.append(f"• {p['expert']}: {p['text']}{score_str}{prop_tag}")
            r["vsin_tooltip"] = "\n".join(tooltip_lines)
        else:
            r["vsin_tooltip"] = ""


def normalize_board_row(raw):
    markets = [build_market(raw, spec) for spec in MARKET_SPECS]
    source_badges = []
    for market in markets:
        for source in market["sources"]:
            if source["label"] not in source_badges:
                source_badges.append(source["label"])

    row_date = raw.get("date")
    if hasattr(row_date, "date"):
        date_value = row_date.date()
    elif isinstance(row_date, date):
        date_value = row_date
    else:
        date_value = row_date

    raw_away_score = raw.get("away_score")
    raw_home_score = raw.get("home_score")
    is_final = bool(raw.get("is_final"))
    has_scores = raw_away_score is not None and raw_home_score is not None
    is_live = has_scores and not is_final

    return {
        "id": raw.get("id"),
        "date": date_value,
        "raw_date": row_date,
        "date_label": date_value.strftime("%b %-d") if hasattr(date_value, "strftime") else date_value,
        "time_label": row_date.strftime("%-I:%M %p") if hasattr(row_date, "strftime") else "",
        "sport": raw.get("sport") or "",
        "sport_prefix": (raw.get("sport") or "")[:3].upper(),
        "away_team": raw.get("away_team") or "Away",
        "home_team": raw.get("home_team") or "Home",
        "rot": raw.get("rot"),
        "dk_id": raw.get("dk_id"),
        "markets": markets,
        "source_badges": source_badges,
        "total_wagered_pk": _format_money(raw.get("total_wagered_pk")),
        "num_bets_pk": _format_count(raw.get("num_bets_pk")),
        "best_signal": best_signal(markets),
        "is_final": is_final,
        "is_overtime": bool(raw.get("is_overtime")),
        "is_live": is_live,
        "has_scores": has_scores,
        "away_score": raw_away_score,
        "home_score": raw_home_score,
        "cover": raw.get("cover"),
        "cover_ml": raw.get("cover_ml"),
        "cover_t": raw.get("cover_t"),
    }


def build_market(raw, spec):
    sources = []
    gaps = []
    for key, label, tickets_field, cash_field, invert in spec["sources"]:
        tickets = normalize_percentage(raw.get(tickets_field), invert)
        cash = normalize_percentage(raw.get(cash_field), invert)
        if tickets is None and cash is None:
            continue
        gap = compute_gap(
            tickets,
            cash,
            cash_minus_tickets=spec.get("cash_minus_tickets", False),
        )
        if gap is not None:
            gaps.append(gap)
        sources.append(
            {
                "key": key,
                "label": label,
                "tickets": tickets,
                "tickets_label": _format_percent(tickets),
                "cash": cash,
                "cash_label": _format_percent(cash),
                "gap": gap,
                "bar_width": bar_width(gap),
                "bar_color": bar_color(gap),
                "gap_label": _format_gap(gap),
                "level": signal_level(gap),
            }
        )

    combined_gap = _clean_number(sum(gaps)) if gaps else None
    avg_gap = round(combined_gap / len(gaps), 1) if gaps else None
    line_value = first_present(raw, spec["line_fields"], spec.get("key"))
    sharp_pick = sharp_pick_for_market(spec["key"], combined_gap)
    winning_side = grade_market_outcome(raw, spec["key"], line_value)

    return {
        "key": spec["key"],
        "label": spec["label"],
        "sources": sources,
        "source_count": len(sources),
        "combined_gap": combined_gap,
        "combined_gap_label": _format_gap(combined_gap),
        "avg_gap": avg_gap,
        "avg_gap_label": _format_gap(avg_gap),
        "level": signal_level(combined_gap),
        "pressure_label": pressure_label(
            combined_gap,
            cash_minus_tickets=spec.get("cash_minus_tickets", False),
        ),
        "sharp_pick": sharp_pick,
        "sharp_pick_label": sharp_pick_label(sharp_pick, raw),
        "sharp_reason": sharp_reason(spec["key"], combined_gap),
        "line": line_value,
        "line_label": _format_line(line_value, market_key=spec["key"]),
        "winning_side": winning_side,
        "prediction": "",
        "consensus_label": "No picks",
        "pick_options": [],
    }


def grade_market_outcome(raw, market_key, line_val):
    is_final = bool(raw.get("is_final"))
    if not is_final:
        return None

    away_score = raw.get("away_score")
    home_score = raw.get("home_score")

    if away_score is None or home_score is None:
        return None

    try:
        away_score = float(away_score)
        home_score = float(home_score)
    except (ValueError, TypeError):
        return None

    if market_key == "moneyline":
        cover_ml = raw.get("cover_ml")
        if cover_ml is not None:
            if cover_ml > 0:
                return "home"
            elif cover_ml < 0:
                return "away"
        if home_score > away_score:
            return "home"
        elif away_score > home_score:
            return "away"
        return None

    elif market_key == "total":
        cover_t = raw.get("cover_t")
        if cover_t is not None:
            if cover_t > 0:
                return "over"
            elif cover_t < 0:
                return "under"
        total_pts = away_score + home_score
        try:
            line_total = float(line_val) if line_val is not None else None
        except (ValueError, TypeError):
            line_total = None
        if line_total is not None:
            if total_pts > line_total:
                return "over"
            elif total_pts < line_total:
                return "under"
        return None

    elif market_key == "spread":
        cover = raw.get("cover")
        if cover is not None:
            if cover > 0:
                return "home"
            elif cover < 0:
                return "away"
        try:
            spread_line = float(line_val) if line_val is not None else 0.0
        except (ValueError, TypeError):
            spread_line = 0.0

        if (home_score + spread_line) > away_score:
            return "home"
        elif (away_score - spread_line) > home_score:
            return "away"
        return None

    return None


def compute_gap(tickets, cash, cash_minus_tickets=False):
    if tickets is None or cash is None:
        return None
    gap = cash - tickets if cash_minus_tickets else tickets - cash
    return _clean_number(gap)


def normalize_percentage(value, invert=False):
    value = _to_number(value)
    if value is None or value < 0 or value > 100:
        return None
    return _clean_number(100 - value) if invert else value


def sharp_pick_for_market(market, gap):
    if gap is None or gap == 0:
        return ""
    if market == "total":
        return "under" if gap < 0 else "over"
    return "away" if gap < 0 else "home"


def sharp_pick_label(pick, row):
    if pick == "away":
        return row.get("away_team") or "Away"
    if pick == "home":
        return row.get("home_team") or "Home"
    return PICK_LABELS.get(pick, "")


def sharp_reason(market, gap):
    if gap is None or gap == 0:
        return "No directional lean"
    if market == "total":
        return "Negative favors Under" if gap < 0 else "Positive favors Over"
    return "Negative favors road" if gap < 0 else "Positive favors home"


def filter_rows_by_min_sources(rows, min_sources):
    return [row for row in rows if len(row["source_badges"]) >= min_sources]


def sort_board_rows(rows, sort_key):
    if sort_key == "time":
        def time_sort_value(row):
            raw_dt = row.get("raw_date") or row.get("date")
            if raw_dt is None:
                dt_obj = datetime.max
            elif isinstance(raw_dt, datetime):
                dt_obj = raw_dt
            elif isinstance(raw_dt, date):
                dt_obj = datetime.combine(raw_dt, datetime.min.time())
            else:
                dt_obj = datetime.max

            is_missing = (dt_obj == datetime.max or dt_obj.time() == datetime.min.time())
            return (is_missing, dt_obj, row.get("sport") or "", row.get("away_team") or "")

        return sorted(rows, key=time_sort_value)

    if sort_key == "sides":
        def combined_side_sort_value(row):
            gaps = [row["markets"][index]["combined_gap"] for index in (0, 1)]
            populated = [gap for gap in gaps if gap is not None]
            combined_gap = sum(populated) if populated else 0
            return (not populated, -abs(float(combined_gap)))

        return sorted(rows, key=combined_side_sort_value)

    if sort_key == "cash_majority":
        def cash_majority_sort_value(row):
            raw_diffs = []
            moneyline_market = row["markets"][1]
            for source in moneyline_market["sources"]:
                cash_val = source.get("cash")
                if cash_val is not None:
                    raw_diffs.append(float(cash_val) - 50.0)
            if not raw_diffs:
                return (True, 0.0)
            combined_diff_sum = sum(raw_diffs)
            return (False, -abs(combined_diff_sum))

        return sorted(rows, key=cash_majority_sort_value)

    if sort_key == "total_combined":
        def total_combined_sort_value(row):
            side_raw_gaps = [
                source["gap"]
                for market in row["markets"][:2]
                for source in market["sources"]
                if source.get("gap") is not None
            ]
            side_sum = sum(side_raw_gaps) if side_raw_gaps else None

            total_raw_gaps = [
                source["gap"]
                for source in row["markets"][2]["sources"]
                if source.get("gap") is not None
            ]
            total_sum = sum(total_raw_gaps) if total_raw_gaps else None

            if side_sum is None and total_sum is None:
                return (True, 0.0)

            total_combined_gap = abs(float(side_sum or 0.0)) + abs(float(total_sum or 0.0))
            return (False, -total_combined_gap)

        return sorted(rows, key=total_combined_sort_value)

    market_indexes = {"spread": 0, "moneyline": 1, "total": 2}
    market_index = market_indexes.get(sort_key)
    if market_index is None:
        return rows

    def sort_value(row):
        gap = row["markets"][market_index]["combined_gap"]
        return (gap is None, -abs(float(gap or 0)))

    return sorted(rows, key=sort_value)


def signal_level(gap):
    if gap is None:
        return "missing"
    magnitude = abs(float(gap))
    if magnitude >= 60:
        return "strong"
    if magnitude >= 30:
        return "watch"
    return "quiet"


def pressure_label(gap, cash_minus_tickets=False):
    if gap is None:
        return "No split"
    if gap > 0:
        return "Cash" if cash_minus_tickets else "Tickets"
    if gap < 0:
        return "Tickets" if cash_minus_tickets else "Cash"
    return "Even"


def bar_width(gap):
    if gap is None:
        return 1
    return max(1, min(100, int(round(abs(float(gap))))))


def bar_color(gap):
    if gap is None or gap == 0:
        return "var(--muted)"
    return "var(--amber)" if gap > 0 else "var(--green)"


def first_present(raw, fields, market_key=None):
    # First pass: look for valid non-zero line values
    for field in fields:
        value = raw.get(field)
        if value is None or value == "":
            continue
        try:
            num = float(value)
            if num != 0.0:
                return value
        except (ValueError, TypeError):
            return value

    # Second pass: if market is spread and all non-zero checks failed, allow 0.0 (Pick'em) if present
    if market_key == "spread":
        for field in fields:
            value = raw.get(field)
            if value is not None and value != "":
                return value

    return None


def best_signal(markets):
    visible = [market for market in markets if market["combined_gap"] is not None]
    if not visible:
        return {"label": "No signal", "level": "missing", "value": None}
    market = max(visible, key=lambda item: abs(item["combined_gap"]))
    return {
        "label": market["label"],
        "level": market["level"],
        "value": market["combined_gap"],
        "value_label": market["combined_gap_label"],
    }


def format_top_signal_display(row, market, pick_override=None):
    away = row.get("away_team") or "Away"
    home = row.get("home_team") or "Home"
    key = market.get("key")
    gap = market.get("combined_gap")
    line_raw = market.get("line")

    side = pick_override
    if not side:
        if gap is not None and gap != 0:
            if key == "total":
                side = "over" if gap > 0 else "under"
            else:
                side = "home" if gap > 0 else "away"
        else:
            side = market.get("sharp_pick") or market.get("betsy_side") or market.get("vsin_consensus_side") or "home"

    if key == "total":
        line_str = str(line_raw) if line_raw is not None else ""
        side_upper = (side or "over").upper()
        display_game = f"{away} @ {home} {side_upper} {line_str}".strip()
        display_market = f"Total {side_upper} {line_str}".strip()

    elif key == "spread":
        try:
            line_val = float(line_raw) if line_raw is not None else 0.0
        except (ValueError, TypeError):
            line_val = 0.0

        if side == "home":
            spread_str = f"+{line_val:g}" if line_val > 0 else f"{line_val:g}"
            display_game = f"{away} @ {home} {spread_str}".strip()
            display_market = f"Spread {home} {spread_str}".strip()
        else:
            away_line = -line_val
            spread_str = f"+{away_line:g}" if away_line > 0 else f"{away_line:g}"
            display_game = f"{away} {spread_str} @ {home}".strip()
            display_market = f"Spread {away} {spread_str}".strip()

    elif key == "moneyline":
        try:
            line_val = float(line_raw) if line_raw is not None else 0.0
        except (ValueError, TypeError):
            line_val = 0.0

        ml_str = f"+{int(line_val)}" if line_val > 0 else f"{int(line_val)}" if line_val < 0 else "ML"

        if side == "away":
            display_game = f"{away} ML {ml_str} @ {home}".strip()
            display_market = f"Moneyline {away} {ml_str}".strip()
        else:
            display_game = f"{away} @ {home} ML {ml_str}".strip()
            display_market = f"Moneyline {home} {ml_str}".strip()
    else:
        display_game = f"{away} @ {home}"
        display_market = market.get("label", "")

    return display_game, display_market


class GameSummaryRef(str):
    def __new__(cls, label, game_id):
        obj = super().__new__(cls, label)
        obj.label = label
        obj.game_id = game_id
        obj.anchor = f"game-{game_id}"
        return obj


def summarize_rows(rows, min_side_gap=75, min_combined_side_gap=125, min_tt_gap=150):
    market_count = 0
    source_count = 0
    strong_count = 0
    watch_count = 0
    top_signal = None

    actionable_games = set()
    actionable_games_list = []
    seen_actionable = set()

    ai_graded_games = set()
    ai_graded_games_list = []
    seen_ai_graded = set()

    ai_picks_gt7_count = 0

    # Top signals (threshold configurable)
    top_signals_candidates = []
    seen_top_signal_labels = set()

    for row in rows:
        game_id = row.get("id")
        has_ai_grade = False

        # Check vsin_picks on row if attached
        if row.get("vsin_picks"):
            for p in row["vsin_picks"]:
                score = p.get("score")
                if score is not None and score != "-":
                    try:
                        f_score = float(score)
                        if f_score > 0:
                            has_ai_grade = True
                        if f_score >= 7.5:
                            ai_picks_gt7_count += 1
                    except (ValueError, TypeError):
                        pass

        # Index markets for this row
        spread_m = None
        ml_m = None
        total_m = None

        for market in row["markets"]:
            betsy_score = market.get("betsy_ai_score")
            vsin_score = market.get("vsin_ai_score")
            ai_score = betsy_score if betsy_score is not None else vsin_score

            if ai_score is not None:
                has_ai_grade = True
                try:
                    score_val = float(ai_score)
                    if score_val >= 7.5:
                        ai_picks_gt7_count += 1
                        side_override = market.get("betsy_side") or market.get("vsin_consensus_side")
                        disp_g, _ = format_top_signal_display(row, market, pick_override=side_override)
                        display_str = f"{disp_g} [AI: {score_val}]"
                        if display_str not in seen_ai_graded:
                            seen_ai_graded.add(display_str)
                            ai_graded_games_list.append(GameSummaryRef(display_str, game_id))
                except (ValueError, TypeError):
                    pass

            if market.get("key") == "spread":
                spread_m = market
            elif market.get("key") == "moneyline":
                ml_m = market
            elif market.get("key") == "total":
                total_m = market

            if market["combined_gap"] is None:
                continue
            market_count += 1
            source_count += market["source_count"]
            if market["level"] == "strong":
                strong_count += 1
            elif market["level"] == "watch":
                watch_count += 1

            gap_magnitude = abs(market["combined_gap"])
            if top_signal is None or gap_magnitude > abs(top_signal["combined_gap"]):
                display_game, display_market = format_top_signal_display(row, market)
                top_signal = {
                    **market,
                    "game": display_game,
                    "display_market": display_market,
                }

            # Single market top signal check (Spread, Moneyline, or Game Total >= min_side_gap, e.g. >=75)
            if gap_magnitude >= min_side_gap:
                disp_g, disp_m = format_top_signal_display(row, market)
                label_str = f"{disp_g} (Gap: {gap_magnitude:g})"
                if label_str not in seen_top_signal_labels:
                    seen_top_signal_labels.add(label_str)
                    top_signals_candidates.append((gap_magnitude, GameSummaryRef(label_str, game_id)))

            # Check actionable games: VSiN pick is on the SAME side as Betsy sharp lean (gap >= 30)
            sharp_side = (market.get("sharp_pick") or market.get("betsy_side") or "").lower()
            vsin_side = (market.get("vsin_consensus_side") or "").lower()
            if not vsin_side:
                v_opt = next((opt for opt in market.get("pick_options", []) if opt.get("is_vsin_consensus")), None)
                if v_opt:
                    vsin_side = (v_opt.get("value") or "").lower()

            is_same_side = bool(sharp_side and vsin_side and (sharp_side == vsin_side))
            gap_val = abs(market.get("combined_gap") or 0)
            if is_same_side and gap_val >= 30:
                actionable_games.add(game_id)
                disp_g, _ = format_top_signal_display(row, market, pick_override=sharp_side)
                if disp_g not in seen_actionable:
                    seen_actionable.add(disp_g)
                    actionable_games_list.append(GameSummaryRef(disp_g, game_id))

        if has_ai_grade:
            ai_graded_games.add(game_id)
            if not ai_graded_games_list and row.get("markets"):
                m0 = row["markets"][0]
                disp_g, _ = format_top_signal_display(row, m0)
                if disp_g not in seen_ai_graded:
                    seen_ai_graded.add(disp_g)
                    ai_graded_games_list.append(GameSummaryRef(disp_g, game_id))

        # Check Combined Side (Spread + ML) Gap
        sp_gap = spread_m.get("combined_gap") if spread_m else None
        ml_gap = ml_m.get("combined_gap") if ml_m else None
        tot_gap = total_m.get("combined_gap") if total_m else None

        combined_side_gap = None
        if sp_gap is not None and ml_gap is not None:
            combined_side_gap = sp_gap + ml_gap
            side_mag = abs(combined_side_gap)
            if side_mag >= min_combined_side_gap:
                side_team = row["home_team"] if combined_side_gap > 0 else row["away_team"]
                label_str = f"{row['away_team']} @ {row['home_team']} -> {side_team} Side Gap: +{side_mag:g} (Spread+ML)"
                if label_str not in seen_top_signal_labels:
                    seen_top_signal_labels.add(label_str)
                    top_signals_candidates.append((side_mag, GameSummaryRef(label_str, game_id)))

        # Check Implied Team Total Recommendation Signal
        if combined_side_gap is not None and tot_gap is not None:
            tt_magnitude = abs(combined_side_gap) + abs(tot_gap)
            if tt_magnitude >= min_tt_gap:
                # Direction alignment
                # combined_side_gap > 0 => Home lean; < 0 => Road lean
                # tot_gap > 0 => Over lean; < 0 => Under lean
                if combined_side_gap < 0 and tot_gap > 0:
                    rec_team = row["away_team"]
                    rec_dir = "OVER"
                    is_home_team = False
                elif combined_side_gap < 0 and tot_gap < 0:
                    rec_team = row["home_team"]
                    rec_dir = "UNDER"
                    is_home_team = True
                elif combined_side_gap > 0 and tot_gap > 0:
                    rec_team = row["home_team"]
                    rec_dir = "OVER"
                    is_home_team = True
                else: # combined_side_gap > 0 and tot_gap < 0
                    rec_team = row["away_team"]
                    rec_dir = "UNDER"
                    is_home_team = False

                # Extract game total line T and home spread line S
                def parse_line_val(m_obj):
                    if not m_obj:
                        return 0.0
                    l_val = m_obj.get("line_label") or m_obj.get("line_value") or ""
                    try:
                        return float(l_val)
                    except (ValueError, TypeError):
                        return 0.0

                game_tot = parse_line_val(total_m)
                home_sp = parse_line_val(spread_m)

                implied_home_tt = (game_tot - home_sp) / 2.0
                implied_away_tt = (game_tot + home_sp) / 2.0

                target_tt_line = implied_home_tt if is_home_team else implied_away_tt
                line_fmt = f"{target_tt_line:g}" if target_tt_line > 0 else ""

                label_str = f"{rec_team} Team Total {rec_dir} {line_fmt} (Gap: {tt_magnitude:g})".strip()
                if label_str not in seen_top_signal_labels:
                    seen_top_signal_labels.add(label_str)
                    top_signals_candidates.append((tt_magnitude, GameSummaryRef(label_str, game_id)))

    # Sort top signals by magnitude descending
    top_signals_candidates.sort(key=lambda x: x[0], reverse=True)
    top_signals_list = [item[1] for item in top_signals_candidates]

    # If single market top_signal exists and qualifies, use top candidate
    if top_signals_list and top_signal is None:
        first_ref = top_signals_list[0]
        top_signal = {
            "game": first_ref.label,
            "label": "Top Signal",
            "combined_gap_label": str(first_ref.label),
        }

    return {
        "game_count": len(rows),
        "market_count": market_count,
        "strong_count": strong_count,
        "watch_count": watch_count,
        "avg_sources": round(source_count / market_count, 1) if market_count else 0,
        "top_signal": top_signal,
        "top_signals_list": top_signals_list,
        "top_signal_count": len(top_signals_list),
        "min_side_gap": min_side_gap,
        "min_combined_side_gap": min_combined_side_gap,
        "min_tt_gap": min_tt_gap,
        "actionable_game_count": len(actionable_games),
        "actionable_games_list": actionable_games_list,
        "ai_graded_game_count": len(ai_graded_games),
        "ai_graded_games_list": ai_graded_games_list,
        "ai_high_consensus_count": ai_picks_gt7_count,
    }


def attach_consensus(rows, user_predictions, count_lookup):
    for row in rows:
        for market in row["markets"]:
            key = (row["id"], market["key"])
            prediction = user_predictions.get(key)
            counts = count_lookup.get(key, Counter())
            market["prediction"] = prediction.pick if prediction else ""
            market["consensus_label"] = consensus_label(counts)
            market["pick_options"] = pick_options_for_market(
                market["key"], row, market["sharp_pick"]
            )
            if market.get("vsin_consensus_side"):
                side = market["vsin_consensus_side"]
                for opt in market["pick_options"]:
                    if opt["value"] == side:
                        opt["is_vsin_consensus"] = True
    return rows


def pick_options_for_market(market, row, sharp_pick=""):
    labels = {
        "away": row["away_team"],
        "home": row["home_team"],
        "over": "Over",
        "under": "Under",
        "pass": "Pass",
    }
    return [
        {"value": pick, "label": labels[pick], "is_sharp": pick == sharp_pick}
        for pick in MARKET_PICK_OPTIONS[market]
    ]


def consensus_label(counts):
    if not counts:
        return "No picks"
    counter = Counter(counts)
    pick, count = counter.most_common(1)[0]
    total = sum(counter.values())
    return f"{PICK_LABELS.get(pick, pick.title())} {count}/{total}"


def _to_number(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        value = float(value)
    try:
        return _clean_number(float(value))
    except (TypeError, ValueError):
        return None


def _clean_number(value):
    value = round(float(value), 2)
    return int(value) if value.is_integer() else value


def _format_percent(value):
    if value is None:
        return "-"
    return f"{value:g}%" if isinstance(value, float) else f"{value}%"


def _format_gap(value):
    if value is None:
        return "-"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:+.1f}"
    return f"{int(value):+d}"


def _format_line(value, market_key=None):
    if value is None:
        return "-"
    if isinstance(value, Decimal):
        value = float(value)

    if market_key == "moneyline":
        try:
            ival = int(round(float(value)))
            return f"{ival:+d}" if ival != 0 else "0"
        except (ValueError, TypeError):
            return str(value)
    elif market_key == "spread":
        try:
            fval = float(value)
            if fval.is_integer():
                ival = int(fval)
                return f"{ival:+d}" if ival != 0 else "0"
            return f"{fval:+.1f}"
        except (ValueError, TypeError):
            return str(value)
    elif market_key == "total":
        try:
            fval = float(value)
            return f"{fval:.1f}"
        except (ValueError, TypeError):
            return str(value)
    else:
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)


def _format_money(value):
    if value is None:
        return "-"
    return f"${float(value):,.0f}"


def _format_count(value):
    if value is None:
        return "-"
    return f"{int(value):,}"


MLB_MAP = {
    'NYM': 'New York Mets', 'ATL': 'Atlanta Braves', 'PHI': 'Philadelphia Phillies',
    'WSH': 'Washington Nationals', 'WAS': 'Washington Nationals', 'MIA': 'Miami Marlins',
    'CHC': 'Chicago Cubs', 'MIL': 'Milwaukee Brewers', 'STL': 'St. Louis Cardinals',
    'CIN': 'Cincinnati Reds', 'PIT': 'Pittsburgh Pirates', 'LAD': 'Los Angeles Dodgers',
    'SD': 'San Diego Padres', 'SDP': 'San Diego Padres', 'SF': 'San Francisco Giants',
    'SFG': 'San Francisco Giants', 'ARI': 'Arizona Diamondbacks', 'AZ': 'Arizona Diamondbacks',
    'COL': 'Colorado Rockies', 'NYY': 'New York Yankees', 'BAL': 'Baltimore Orioles',
    'BOS': 'Boston Red Sox', 'TB': 'Tampa Bay Rays', 'TAM': 'Tampa Bay Rays',
    'TBR': 'Tampa Bay Rays', 'TOR': 'Toronto Blue Jays', 'CLE': 'Cleveland Guardians',
    'MIN': 'Minnesota Twins', 'DET': 'Detroit Tigers', 'CWS': 'Chicago White Sox',
    'CHW': 'Chicago White Sox', 'KC': 'Kansas City Royals', 'KCR': 'Kansas City Royals',
    'HOU': 'Houston Astros', 'TEX': 'Texas Rangers', 'SEA': 'Seattle Mariners',
    'OAK': 'Oakland Athletics', 'ATH': 'Oakland Athletics', 'LAA': 'Los Angeles Angels'
}


def remove_accents(s):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFKD', s or '') if not unicodedata.combining(c))


def norm_team(t):
    if not t:
        return ''
    if t.upper() in MLB_MAP:
        t = MLB_MAP[t.upper()]
    t = re.sub(r'\[.*?\]', '', t)
    return re.sub(r'[^a-z0-9]', '', remove_accents(t).lower())


def get_team_keywords(t_name):
    if not t_name:
        return []
    full_name = MLB_MAP.get(t_name.upper(), t_name)
    words = [w.lower() for w in re.findall(r'[A-Za-z0-9]+', full_name) if len(w) > 2 and w.lower() not in ('the', 'and', 'for', 'city', 'state', 'st')]
    keywords = [full_name.lower()]
    if len(words) >= 2:
        keywords.append(' '.join(words[-2:]))
    for w in words:
        if w not in ('new', 'york', 'los', 'angeles', 'san', 'diego', 'francisco', 'bay', 'kansas', 'st', 'louis'):
            keywords.append(w)
    return list(set(keywords))


def team_matches_text(team_name, text):
    txt_lower = (text or "").lower()
    for kw in get_team_keywords(team_name):
        if kw in txt_lower:
            return True
    return False


def is_derivative_or_prop(text, is_prop_db=False):
    if not text:
        return False
    txt = text.upper()
    prop_keywords = [
        "TEAM TOTAL", "TEAM TT", "TT", "F5", "FIRST 5", "FIRST FIVE", "1ST 5", "1ST FIVE",
        "1H", "1ST HALF", "FIRST HALF", "HALF", "1Q", "2Q", "3Q", "4Q", "1P", "2P", "3P",
        "STRIKEOUTS", "REBOUNDS", "ASSISTS", "POINTS", "OUTS", "H+R+RBI", "TOTAL BASES",
        "EARNED RUNS", "HOME RUNS", "ANYTIME TOUCHDOWN", "PASSING YARDS", "RUSHING YARDS"
    ]
    for kw in prop_keywords:
        if re.search(r'\b' + re.escape(kw) + r'\b', txt) or f"[{kw}]" in txt:
            return True

    # Standard game total or game side (e.g. "Yankees at Cubs - UNDER (6.5) (-115)")
    if re.search(r'\b(OVER|UNDER)\s*\(\d+(?:\.\d+)?\)', txt) or re.search(r'MONEY\s*LINE|RUN\s*LINE', txt):
        return False

    return bool(is_prop_db)


def categorize_vsin_pick(pick_text, away_team, home_team):
    if not pick_text:
        return None, None
    if is_derivative_or_prop(pick_text):
        return None, None
    txt = pick_text.upper()

    # 1. Total Market
    if 'OVER' in txt or 'UNDER' in txt or 'TOTAL' in txt:
        if 'OVER' in txt:
            return 'total', 'over'
        elif 'UNDER' in txt:
            return 'total', 'under'

    away_match = team_matches_text(away_team, pick_text)
    home_match = team_matches_text(home_team, pick_text)

    side = None
    if away_match and not home_match:
        side = 'away'
    elif home_match and not away_match:
        side = 'home'
    elif away_match and home_match:
        m_team = re.search(r'(?:Run Line|Money Line|ML|Line)\s*-\s*([A-Za-z0-9\s]+?)(?:\(|\d|\+|-|vs|at)', pick_text, re.IGNORECASE)
        if m_team:
            target_str = m_team.group(1)
            if team_matches_text(away_team, target_str):
                side = 'away'
            elif team_matches_text(home_team, target_str):
                side = 'home'
        if not side:
            m_vs = re.search(r'([A-Za-z0-9\s]+?)\s+(?:vs\.?|at)\s+([A-Za-z0-9\s]+)', pick_text, re.IGNORECASE)
            if m_vs:
                t1 = m_vs.group(1)
                if team_matches_text(away_team, t1):
                    side = 'away'
                elif team_matches_text(home_team, t1):
                    side = 'home'

    if not side:
        return None, None

    if 'RUN LINE' in txt or 'SPREAD' in txt or 'RL' in txt or re.search(r'\([+-](?:[0-2]?\d(?:\.\d+)?|30(?:\.0)?)\)', txt):
        return 'spread', side

    return 'moneyline', side


def get_opposite_side(side):
    opposites = {
        "away": "home",
        "home": "away",
        "over": "under",
        "under": "over",
    }
    return opposites.get(side, side)


def fetch_betsy_ai_scores(rows):
    if not rows:
        return
    game_ids = [r["id"] for r in rows if r.get("id")]
    if not game_ids:
        return

    from sports.models import GameAnalysisSnapshot

    snapshots = (
        GameAnalysisSnapshot.objects.filter(sports_data_id__in=game_ids)
        .prefetch_related("attempts")
        .order_by("sports_data_id", "market", "-created_at")
    )

    latest_by_key = {}
    for snap in snapshots:
        key = (snap.sports_data_id, snap.market)
        if key not in latest_by_key:
            attempts = [a for a in snap.attempts.all() if a.status == "complete" and a.score is not None]
            if attempts:
                scores = [a.score for a in attempts]
                avg_score = round(sum(scores) / len(scores), 1)
                latest_by_key[key] = {
                    "pick": snap.pick,
                    "score": avg_score,
                }

    for r in rows:
        gid = r.get("id")
        for m in r.get("markets", []):
            mkey = m.get("key")
            betsy_data = latest_by_key.get((gid, mkey))
            if betsy_data:
                score = betsy_data["score"]
                orig_pick = betsy_data["pick"]
                m["betsy_ai_score"] = score

                if score >= 7.5:
                    m["betsy_side"] = orig_pick
                elif score <= 2.5:
                    m["betsy_side"] = get_opposite_side(orig_pick)


def apply_vsin_consensus(rows):
    """
    Computes VSiN consensus for non-prop picks for each market and attaches
    consensus highlighting data to row['markets'].
    """
    for r in rows:
        picks = r.get("vsin_picks", [])
        non_prop_picks = [p for p in picks if not p.get("is_prop")]

        away_team = r.get("away_team", "")
        home_team = r.get("home_team", "")

        market_sides = {
            "spread": [],
            "moneyline": [],
            "total": []
        }

        for p in non_prop_picks:
            mkey, side = categorize_vsin_pick(p.get("text") or p.get("raw_text"), away_team, home_team)
            if mkey in market_sides and side:
                market_sides[mkey].append((side, p.get("expert"), p.get("score")))

        for m in r.get("markets", []):
            mkey = m.get("key")
            picks_list = market_sides.get(mkey, [])
            if not picks_list:
                continue

            sides = [s[0] for s in picks_list]
            unique_sides = set(sides)

            # Compute average VSiN score if available
            scores = [s[2] for s in picks_list if s[2] is not None]
            if scores:
                m["vsin_ai_score"] = round(sum(scores) / len(scores), 1)

            if len(unique_sides) == 1:
                side = sides[0]
                count = len(picks_list)

                side_label = ""
                if side == "away":
                    side_label = f"{away_team} (Away)"
                elif side == "home":
                    side_label = f"{home_team} (Home)"
                elif side == "over":
                    side_label = "OVER"
                elif side == "under":
                    side_label = "UNDER"

                vsin_cons = {
                    "side": side,
                    "count": count,
                    "label": f"VSiN Consensus ({count}): {side_label}",
                    "agrees": True,
                }
                m["vsin_consensus"] = vsin_cons
                m["vsin_consensus_side"] = side
                m["vsin_consensus_label"] = vsin_cons["label"]
            else:
                count = len(picks_list)
                m["vsin_disagreement"] = True
                m["vsin_consensus_label"] = f"VSiN Disagreement ({count} picks)"


def attach_consensus(rows, user_predictions, count_lookup):
    fetch_betsy_ai_scores(rows)

    for row in rows:
        for market in row["markets"]:
            betsy_sc = market.get("betsy_ai_score")
            vsin_sc = market.get("vsin_ai_score")
            market["betsy_ai_score"] = betsy_sc if betsy_sc is not None else 0
            market["vsin_ai_score"] = vsin_sc if vsin_sc is not None else 0
            market["ai_score"] = betsy_sc if betsy_sc is not None else (vsin_sc if vsin_sc is not None else 0)

            key = (row["id"], market["key"])
            prediction = user_predictions.get(key)
            counts = count_lookup.get(key, Counter())
            market["prediction"] = prediction.pick if prediction else ""
            market["consensus_label"] = consensus_label(counts)
            market["pick_options"] = pick_options_for_market(
                market["key"], row, market["sharp_pick"]
            )

            vsin_side = market.get("vsin_consensus_side")
            betsy_side = market.get("betsy_side")
            winning_side = market.get("winning_side")
            gap = market.get("combined_gap")
            sharp_pick = market.get("sharp_pick")

            eval_side = None
            if gap is not None and abs(float(gap)) >= 75 and sharp_pick:
                eval_side = sharp_pick  # Threshold >= 75 takes highest priority for grading trophy/X!
            elif betsy_side:
                eval_side = betsy_side
            elif vsin_side:
                eval_side = vsin_side

            if winning_side:
                # 1. VSiN Tally Status
                if vsin_side:
                    if vsin_side == winning_side:
                        market["is_vsin_win"] = True
                    else:
                        market["is_vsin_loss"] = True

                # 2. Betsy AI Tally Status
                if betsy_side:
                    if betsy_side == winning_side:
                        market["is_betsy_win"] = True
                    else:
                        market["is_betsy_loss"] = True

                # 3. Gap 75+ Tally Status
                if gap is not None and abs(float(gap)) >= 75 and sharp_pick:
                    if sharp_pick == winning_side:
                        market["is_gap75_win"] = True
                    else:
                        market["is_gap75_loss"] = True

                # Overall Card Highlighting
                if eval_side:
                    if eval_side == winning_side:
                        market["is_win"] = True
                    else:
                        market["is_loss"] = True
                else:
                    # No picks exist -> highlight winning prediction button in Gold!
                    for opt in market["pick_options"]:
                        if opt["value"] == winning_side:
                            opt["is_winning_option"] = True

            for opt in market["pick_options"]:
                val = opt["value"]
                is_vsin = (val == vsin_side)
                is_betsy = (val == betsy_side)

                if is_vsin and is_betsy:
                    opt["is_combined_pick"] = True
                    opt["icon_type"] = "combined"
                elif is_betsy:
                    opt["is_betsy_pick"] = True
                    opt["icon_type"] = "betsy"
                elif is_vsin:
                    opt["is_vsin_consensus"] = True
                    opt["icon_type"] = "vsin"

    return rows
