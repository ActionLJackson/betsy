#!/usr/bin/env python3
"""
pikkit_lines_helper.py

Shared utility helper to safely extract standard spread and total lines
from Pikkit closing_line / odds payloads, rejecting alternate lines.
"""

def extract_pikkit_spread(spread_dict):
    """
    Safely extracts the standard home spread line from Pikkit's spread odds dict.
    Detects and filters out alternate spread lines (e.g. MISS +24.5 @ 1.04 vs LSU -2.5 @ 1.90).
    """
    if not isinstance(spread_dict, dict):
        return None

    home_obj = spread_dict.get("home") or {}
    away_obj = spread_dict.get("away") or {}

    home_val = home_obj.get("value") if isinstance(home_obj, dict) else spread_dict.get("value")
    away_val = away_obj.get("value") if isinstance(away_obj, dict) else None

    home_odds = home_obj.get("odds") if isinstance(home_obj, dict) else None
    away_odds = away_obj.get("odds") if isinstance(away_obj, dict) else None

    try:
        h_v = float(home_val) if home_val is not None else None
    except (ValueError, TypeError):
        h_v = None
    try:
        a_v = float(away_val) if away_val is not None else None
    except (ValueError, TypeError):
        a_v = None
    try:
        h_o = float(home_odds) if home_odds is not None else None
    except (ValueError, TypeError):
        h_o = None
    try:
        a_o = float(away_odds) if away_odds is not None else None
    except (ValueError, TypeError):
        a_o = None

    TARGET_ODDS = 1.909  # standard -110 juice

    if h_v is not None and a_v is not None:
        # If home and away spreads sum close to 0, lines are balanced
        if abs(h_v + a_v) <= 2.0:
            return h_v

        # Divergence detected: one or both is an alternate line
        h_dist = abs(h_o - TARGET_ODDS) if h_o and h_o > 1.0 else 999.0
        a_dist = abs(a_o - TARGET_ODDS) if a_o and a_o > 1.0 else 999.0

        # If away has standard odds and is clearly closer than home
        if a_dist < 0.40 and a_dist < h_dist:
            return -a_v
        elif h_dist < 0.40 and h_dist < a_dist:
            return h_v
        else:
            return None

    if h_v is not None:
        if h_o is not None and (h_o < 1.40 or h_o > 2.80):
            return None
        return h_v

    if a_v is not None:
        if a_o is not None and (a_o < 1.40 or a_o > 2.80):
            return None
        return -a_v

    return None


def extract_pikkit_total(total_dict):
    """
    Safely extracts the standard total line from Pikkit's total odds dict.
    Detects and filters out alternate total lines (e.g. Over 31.5 @ 1.05 vs Under 48.5 @ 1.91).
    """
    if not isinstance(total_dict, dict):
        return None

    over_obj = total_dict.get("over") or {}
    under_obj = total_dict.get("under") or {}

    over_val = over_obj.get("value") if isinstance(over_obj, dict) else total_dict.get("value")
    under_val = under_obj.get("value") if isinstance(under_obj, dict) else None

    over_odds = over_obj.get("odds") if isinstance(over_obj, dict) else None
    under_odds = under_obj.get("odds") if isinstance(under_obj, dict) else None

    try:
        o_v = float(over_val) if over_val is not None else None
    except (ValueError, TypeError):
        o_v = None
    try:
        u_v = float(under_val) if under_val is not None else None
    except (ValueError, TypeError):
        u_v = None
    try:
        o_o = float(over_odds) if over_odds is not None else None
    except (ValueError, TypeError):
        o_o = None
    try:
        u_o = float(under_odds) if under_odds is not None else None
    except (ValueError, TypeError):
        u_o = None

    TARGET_ODDS = 1.909

    if o_v is not None and u_v is not None:
        if abs(o_v - u_v) <= 2.0:
            return o_v

        # Divergence detected: compare odds distance to standard
        o_dist = abs(o_o - TARGET_ODDS) if o_o and o_o > 1.0 else 999.0
        u_dist = abs(u_o - TARGET_ODDS) if u_o and u_o > 1.0 else 999.0

        if u_dist < 0.40 and u_dist < o_dist:
            return u_v
        elif o_dist < 0.40 and o_dist < u_dist:
            return o_v
        else:
            return None

    if o_v is not None:
        if o_o is not None and (o_o < 1.40 or o_o > 2.80):
            return None
        return o_v

    if u_v is not None:
        if u_o is not None and (u_o < 1.40 or u_o > 2.80):
            return None
        return u_v

    return None
