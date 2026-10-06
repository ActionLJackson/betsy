"""
Pikkit line movement normalization (single source of truth).

What Pikkit sends (event_data["line_movement"][market]):
  - outcome_id : the outcome whose PRICE is tracked. Pikkit tracks the underdog side
                 (ML: the longer price, spread: the plus-points side, total: always the Over).
  - change     : fractional change of that outcome's decimal price, roughly last/first - 1
                 (0.125 = the tracked price lengthened 12.5%).

A longer price means the market moved AWAY from the tracked side, so the raw sign means a
different direction depending on which side is tracked. sports.data lm_*_change_pk stores
the ORIENTED value in PERCENT (1 decimal):
  spread / moneyline : + = moved toward HOME,  - = toward AWAY
  total              : + = moved toward OVER,  - = toward UNDER
"""

MARKETS = (("spread", "home", "away"), ("total", "over", "under"), ("moneyline", "home", "away"))


def _to_float(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _full_game_odds(event_data):
    """Returns the full-game odds dict ({'spread': {'home': {...}, ...}, ...}) from closing_line or odds."""
    for src in (event_data.get("closing_line"), event_data.get("odds")):
        blocks = src if isinstance(src, list) else ([src] if isinstance(src, dict) else [])
        blocks = [b for b in blocks if isinstance(b, dict)]
        full = next((b for b in blocks if b.get("key") == "full"), blocks[0] if blocks else None)
        if full:
            odds = full.get("odds") if isinstance(full.get("odds"), dict) else full
            if isinstance(odds, dict) and any(isinstance(odds.get(m), dict) for m, _, _ in MARKETS):
                return odds
    return {}


def _underdog_side(market, odds_m):
    """Fallback when outcome_id can't be matched: Pikkit tracks the underdog (verified on ~2,200 cached events)."""
    if market == "total":
        return "over"
    home, away = odds_m.get("home") or {}, odds_m.get("away") or {}
    if market == "moneyline":
        h, a = _to_float(home.get("odds")), _to_float(away.get("odds"))
        if h is not None and a is not None and h != a:
            return "home" if h > a else "away"
        return None
    hv, av = _to_float(home.get("value")), _to_float(away.get("value"))
    if hv is not None and hv != 0:
        return "home" if hv > 0 else "away"
    if av is not None and av != 0:
        return "away" if av > 0 else "home"
    return None


def oriented_line_movement_fractions(event_data):
    """
    Returns (spread, total, moneyline) oriented fractions: + = toward home/over (see module doc).
    None when the market has no movement or the tracked side can't be determined.
    """
    if not isinstance(event_data, dict):
        return None, None, None
    lm = event_data.get("line_movement")
    if isinstance(lm, list):
        lm = lm[0] if lm and isinstance(lm[0], dict) else {}
    if not isinstance(lm, dict):
        return None, None, None
    odds = _full_game_odds(event_data)

    out = {}
    for market, pos, neg in MARKETS:
        node = lm.get(market) if isinstance(lm.get(market), dict) else {}
        change = _to_float(node.get("change"))
        if change is None:
            legacy = lm.get({"spread": "spread_change", "total": "total_change", "moneyline": "ml_change"}[market])
            if legacy is None and market == "moneyline":
                legacy = lm.get("moneyline_change")
            change = _to_float(legacy)
        if change is None:
            out[market] = None
            continue
        odds_m = odds.get(market) if isinstance(odds.get(market), dict) else {}
        oid = node.get("outcome_id")
        tracked = next((s for s in (pos, neg) if oid and isinstance(odds_m.get(s), dict) and odds_m[s].get("_id") == oid), None)
        if tracked is None:
            tracked = _underdog_side(market, odds_m)
        if tracked is None:
            out[market] = None
            continue
        # Tracked price lengthened (change > 0) => market moved toward the OTHER side.
        out[market] = -change if tracked == pos else change
    return out["spread"], out["total"], out["moneyline"]


def lm_fraction_to_pct(val):
    """Oriented fraction (0.125) -> stored percent with 1 decimal (12.5)."""
    v = _to_float(val) if val not in (None, "") else None
    return None if v is None else round(v * 100.0, 1)


def oriented_line_movement_pct(event_data):
    """(spread, total, moneyline) oriented percent, the unit stored in sports.data lm_*_change_pk."""
    return tuple(lm_fraction_to_pct(v) for v in oriented_line_movement_fractions(event_data))
