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
        d.line_moneyline_dk
    FROM sports.data d
    WHERE d.date::date = %s::date
      AND (
        d.dk_id IS NOT NULL
        OR d.tickets_dk IS NOT NULL
        OR d.tickets_dk_t IS NOT NULL
        OR d.tickets_dk_ml IS NOT NULL
      )
      {sport_filter}
    ORDER BY left(d.sport, 3), d.date, d.away_team, d.home_team
"""


def parse_board_date(value):
    if not value:
        return date.today()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return date.today()


def fetch_board_rows(board_date=None, sport="ALL"):
    board_date = board_date or date.today()
    sport = (sport or "ALL").upper()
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
    return [normalize_board_row(row) for row in rows]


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
    line_value = first_present(raw, spec["line_fields"])
    sharp_pick = sharp_pick_for_market(spec["key"], combined_gap)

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
        "prediction": "",
        "consensus_label": "No picks",
        "pick_options": [],
    }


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


def first_present(raw, fields):
    for field in fields:
        value = raw.get(field)
        if value is not None:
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


def summarize_rows(rows):
    market_count = 0
    source_count = 0
    strong_count = 0
    watch_count = 0
    top_signal = None

    for row in rows:
        for market in row["markets"]:
            if market["combined_gap"] is None:
                continue
            market_count += 1
            source_count += market["source_count"]
            if market["level"] == "strong":
                strong_count += 1
            elif market["level"] == "watch":
                watch_count += 1
            if top_signal is None or abs(market["combined_gap"]) > abs(top_signal["combined_gap"]):
                top_signal = {**market, "game": f"{row['away_team']} @ {row['home_team']}"}

    return {
        "game_count": len(rows),
        "market_count": market_count,
        "strong_count": strong_count,
        "watch_count": watch_count,
        "avg_sources": round(source_count / market_count, 1) if market_count else 0,
        "top_signal": top_signal,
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
