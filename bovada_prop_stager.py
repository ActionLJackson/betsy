#!/usr/bin/env python3
"""
bovada_prop_stager.py
---------------------
Resolves exact Bovada V2 player-prop `outcomeId`s for NBA / NHL / NFL / MLB props,
opens (or reuses) the Bovada tab in the `Joe` Chrome session (port 8938 by default),
clears any stale betslip items, clicks `[data-testid="outcome-container-<outcomeId>"]`,
and fills either:
  - `--to-win <USD>` into `input[name="winSelectionFields"]` (e.g. `--to-win 200`), OR
  - `--stake <USD>` into `input[name="riskSelectionFields"]` (default `$25`).

By default, stops RIGHT BEFORE final submission so you can inspect or click "Place Bets".
Pass `--submit` once logged into Bovada to click the "Place Bets" button automatically
after verifying exact line & juice guards.
"""

from __future__ import annotations

import argparse
import pprint
import re
import sys
import unicodedata
from typing import Any, Dict, Optional

import requests

from playwright_mcp_driver import PlaywrightMCPDriver

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

SPORT_PATHS = {
    "NBA": "basketball/nba",
    "NHL": "hockey/nhl",
    "NFL": "football/nfl",
    "MLB": "baseball/mlb",
}

STAT_KEYWORDS = {
    "points": ("total points -",),
    "rebounds": ("total rebounds -",),
    "assists": ("total assists -",),
    "threes": ("total made 3 points", "3-point"),
    "shots": ("total shots on goal -", "shots on goal -"),
    "saves": ("total saves -",),
    "pts_reb_ast": ("total points, rebounds and assists -",),
    "pts_reb": ("total points and rebounds -",),
    "pts_ast": ("total points and assists -",),
    "reb_ast": ("total rebounds and assists -",),
}


def _clean(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9\s]", " ", s.lower()).strip()


def _parse_american(am_val: Any) -> int:
    s = str(am_val or "").strip().upper()
    if s in ("EVEN", "EV", "PK"):
        return 100
    try:
        return int(float(s))
    except Exception:
        return -9999


def resolve_bovada_prop_outcome(
    sport: str,
    player_name: str,
    stat_type: str,
    direction: str,
    target_line: float,
) -> Optional[Dict[str, Any]]:
    sp_path = SPORT_PATHS.get(sport.upper(), "basketball/nba")
    r = requests.get(
        f"https://www.bovada.lv/services/sports/event/v2/events/A/description/{sp_path}?lang=en",
        headers=HEADERS,
        timeout=12,
    )
    r.raise_for_status()
    p_toks = set(_clean(player_name).split())
    stat_prefixes = STAT_KEYWORDS.get(stat_type.lower(), (stat_type.lower().replace("_", " "),))
    want_dir = "Over" if direction.upper().startswith("O") else "Under"

    for grp in r.json():
        for ev in grp.get("events") or []:
            ev_link = ev.get("link") or ""
            er = requests.get(
                f"https://www.bovada.lv/services/sports/event/v2/events/A/description{ev_link}?lang=en",
                headers=HEADERS,
                timeout=10,
            )
            if er.status_code != 200:
                continue
            for eg in er.json():
                for eev in eg.get("events") or []:
                    for dg in eev.get("displayGroups") or []:
                        for mkt in dg.get("markets") or []:
                            mdesc = mkt.get("description") or ""
                            mlow = mdesc.lower()
                            if "quarter" in mlow or "half" in mlow or "milestone" in mlow:
                                continue
                            if not any(pref in mlow for pref in stat_prefixes):
                                continue
                            if not p_toks.issubset(set(_clean(mdesc).split())):
                                continue
                            best = None
                            for out in mkt.get("outcomes") or []:
                                if out.get("description") != want_dir:
                                    continue
                                pr = out.get("price") or {}
                                hcap = pr.get("handicap")
                                if hcap is None:
                                    continue
                                diff = abs(float(hcap) - float(target_line))
                                cand = {
                                    "event": eev.get("description"),
                                    "url": f"https://www.bovada.lv/sports{ev_link}",
                                    "market": mdesc,
                                    "direction": want_dir,
                                    "line": float(hcap),
                                    "american": pr.get("american"),
                                    "american_int": _parse_american(pr.get("american")),
                                    "outcome_id": str(out.get("id")),
                                    "line_diff": diff,
                                }
                                if best is None or diff < best["line_diff"]:
                                    best = cand
                            if best and best["line_diff"] <= 1.0:
                                return best
    return None


def stage_or_place_on_bovada(
    match_url: str,
    outcome_id: str,
    stake_usd: Optional[float] = 25.0,
    to_win_usd: Optional[float] = None,
    submit: bool = False,
    port: int = 8938,
) -> Dict[str, Any]:
    drv = PlaywrightMCPDriver(port=port, strict_port=True, timeout=50)
    fill_mode = "win" if to_win_usd is not None else "risk"
    fill_amount = f"{(to_win_usd if to_win_usd is not None else (stake_usd or 25.0)):g}"
    return drv._run_playwright_js(
        r"""
        let bovPage = pages.find(p => (p.url() || '').includes('bovada.lv'));
        if (!bovPage) {
          bovPage = await ctx.newPage();
          ensureHandles();
        }
        await bovPage.bringToFront();
        if (!bovPage.url().includes(arg.pathSlug)) {
          await bovPage.goto(arg.url, { waitUntil: 'domcontentloaded', timeout: 28000 });
          await bovPage.waitForTimeout(4500);
        } else {
          await bovPage.waitForTimeout(1000);
        }

        // Clear any existing selections in the betslip so we never parlay or submit extra items
        await bovPage.evaluate(() => {
          const clearBtns = Array.from(document.querySelectorAll('button, [role="button"]')).filter(el => {
            const t = ((el.innerText || '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('data-testid') || '')).toLowerCase();
            return /clear all|delete all|remove all|betslip.*remove|remove.*selection/i.test(t);
          });
          clearBtns.forEach(b => { try { b.click(); } catch (e) {} });
        });
        await bovPage.waitForTimeout(400);

        // If outcome isn't already the sole item in the slip, click outcome-container-<outcomeId>
        const existingRiskCount = await bovPage.locator('input[name="riskSelectionFields"]').count();
        if (existingRiskCount === 0) {
          const sel = `[data-testid="outcome-container-${arg.outcomeId}"]`;
          const loc = bovPage.locator(sel).first();
          await loc.scrollIntoViewIfNeeded();
          await bovPage.waitForTimeout(350);
          await loc.click();
          await bovPage.waitForTimeout(1100);
        }

        const targetInpName = arg.fillMode === 'win' ? 'winSelectionFields' : 'riskSelectionFields';
        const targetInput = bovPage.locator(`input[name="${targetInpName}"]`).first();
        await targetInput.click();
        await targetInput.fill('');
        await targetInput.fill(arg.fillAmount);
        await bovPage.waitForTimeout(1000);

        const preCheck = await bovPage.evaluate(() => {
          const rInps = Array.from(document.querySelectorAll('input[name="riskSelectionFields"]'));
          const wInps = Array.from(document.querySelectorAll('input[name="winSelectionFields"]'));
          const headerText = (document.querySelector('header') ? document.querySelector('header').innerText : document.body.innerText.slice(0, 600)).replace(/\s+/g, ' ').trim();
          const btns = Array.from(document.querySelectorAll('button'));
          const pBtn = btns.find(b => /^\s*place bets?\s*$/i.test(b.innerText || ''))
                    || btns.find(b => /login to place bets/i.test(b.innerText || ''));
          let slipContainer = rInps[0] ? rInps[0].parentElement : null;
          while (slipContainer && slipContainer.parentElement && (slipContainer.innerText || '').length < 120) {
            slipContainer = slipContainer.parentElement;
          }
          if (slipContainer && slipContainer.parentElement) slipContainer = slipContainer.parentElement;
          return {
            selectionCount: rInps.length,
            risk: rInps[0] ? rInps[0].value : null,
            toWin: wInps[0] ? wInps[0].value : null,
            buttonText: pBtn ? (pBtn.innerText || '').trim() : null,
            buttonDisabled: pBtn ? pBtn.disabled : null,
            headerSnippet: headerText.slice(0, 220),
            slipText: slipContainer ? (slipContainer.innerText || '').trim().slice(0, 500) : null,
          };
        });

        let submitted = false;
        let postReceipt = null;
        if (arg.submit && preCheck.selectionCount === 1 && preCheck.buttonText && /^\s*place bets?\s*$/i.test(preCheck.buttonText) && !preCheck.buttonDisabled) {
          await bovPage.evaluate(() => {
            const pBtn = Array.from(document.querySelectorAll('button')).find(b => /^\s*place bets?\s*$/i.test(b.innerText || ''));
            if (pBtn && !pBtn.disabled) pBtn.click();
          });
          submitted = true;
          await bovPage.waitForTimeout(6000);
          postReceipt = await bovPage.evaluate(() => {
            const bodyTxt = document.body.innerText || '';
            const idx = bodyTxt.search(/bet placed|reference|receipt|your bets have been placed|open bets|insufficient|max bet/i);
            return idx >= 0 ? bodyTxt.slice(Math.max(0, idx - 80), idx + 500).trim() : bodyTxt.slice(0, 500).trim();
          });
        }

        return {
          url: bovPage.url(),
          outcomeId: arg.outcomeId,
          fillMode: arg.fillMode,
          selectionCount: preCheck.selectionCount,
          stake: preCheck.risk,
          toWin: preCheck.toWin,
          submitButton: preCheck.buttonText,
          submitDisabled: preCheck.buttonDisabled,
          headerSnippet: preCheck.headerSnippet,
          slipText: preCheck.slipText,
          submitted,
          postReceipt,
        };
        """,
        arg={
            "url": match_url,
            "pathSlug": match_url.split("/sports/")[-1],
            "outcomeId": str(outcome_id),
            "fillMode": fill_mode,
            "fillAmount": fill_amount,
            "submit": bool(submit),
        },
        timeout=50,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Resolve and stage/submit a player prop on Bovada via Playwright MCP.")
    ap.add_argument("--sport", default="NBA")
    ap.add_argument("--player", required=True)
    ap.add_argument("--stat", required=True, help="points, rebounds, assists, pts_reb, pts_ast, reb_ast, pts_reb_ast, shots, saves")
    ap.add_argument("--dir", required=True, choices=["OVER", "UNDER", "over", "under"])
    ap.add_argument("--line", type=float, required=True)
    ap.add_argument("--stake", type=float, default=25.0, help="Risk/Stake USD (ignored if --to-win is set)")
    ap.add_argument("--to-win", type=float, default=None, help="Target Win USD (fills winSelectionFields instead of riskSelectionFields)")
    ap.add_argument("--port", type=int, default=8938, help="Playwright MCP port (default: 8938 Joe Bovada profile)")
    ap.add_argument("--max-juice", type=int, default=-130, help="Abort --submit if American odds are worse than this (default: -130)")
    ap.add_argument("--submit", action="store_true", help="Click 'Place Bets' if logged in and line/juice pass guards")
    args = ap.parse_args()

    resolved = resolve_bovada_prop_outcome(args.sport, args.player, args.stat, args.dir, args.line)
    if not resolved:
        print(f"Could not find matching Bovada prop for {args.player} {args.dir} {args.line} {args.stat}")
        return 1
    print("Resolved Bovada market:", resolved)

    do_submit = bool(args.submit)
    if do_submit:
        if resolved["line_diff"] > 0.01:
            print(f"⚠️ Line moved from {args.line} to {resolved['line']} — staging WITHOUT auto-submitting.")
            do_submit = False
        elif resolved["american_int"] < args.max_juice:
            print(f"⚠️ Odds ({resolved['american']}) worse than --max-juice ({args.max_juice}) — staging WITHOUT auto-submitting.")
            do_submit = False

    res = stage_or_place_on_bovada(
        resolved["url"],
        resolved["outcome_id"],
        stake_usd=args.stake,
        to_win_usd=args.to_win,
        submit=do_submit,
        port=args.port,
    )
    pprint.pprint(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
