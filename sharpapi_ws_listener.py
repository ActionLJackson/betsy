#!/usr/bin/env python3
"""
sharpapi_ws_listener.py

Real-time SharpAPI WebSocket streaming daemon (`wss://ws.sharpapi.io`) for Betsy.
Implements the official SharpAPI WebSocket protocol (https://docs.sharpapi.io/en/api-reference/websocket):
  1. Subprotocol authentication: `['sharpapi-v1', f'sharpapi.key.{api_key}']` (plus query param fallback)
  2. Automatic routing through ProtonVPN Switzerland (`socks5h://127.0.0.1:1085` via `python_socks`)
  3. Full state management:
     - `connected` -> captures `stream_id`, `tier`, `global_seq`, `heartbeat_interval_ms`
     - `initial` -> loads chunked per-sportsbook snapshots (`max_size=2**21` = 2MB to prevent 1009 frame errors)
     - `snapshot:complete` -> marks baseline ready and flushes initial lines/juice to `sports.data`
     - `odds:update` -> merges incremental deltas into local `odds_map` and batch-flushes changed events to `sports.data`
     - `odds:locked` / `odds:removed` -> removes or deactivates suspended lines
     - `ev:detected` -> logs real-time +EV opportunities
  4. Application keepalive (`{"type": "ping"}` every 25s) and automatic reconnect with `from_seq` replay.

Usage:
    python sharpapi_ws_listener.py [--channels odds,ev] [--sportsbooks draftkings,betmgm,circa,pinnacle,bovada] [--once] [--dry-run]
"""

import argparse
import asyncio
import datetime as dt
import json
import os
import re
import ssl
import sys
import time
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo

import websockets

from sharpapi_proxy import get_sharpapi_proxy_url
from update_sharpapi_splits import (
    EXCLUDED_ODDS_BOOKS,
    LEAGUE_TO_SPORT,
    LIVE_BOOK_PRIORITY,
    ML_MARKETS,
    SPREAD_MARKETS,
    TOTAL_MARKETS,
    get_db_connection,
    load_api_key,
    load_team_translations_map,
    match_game_in_db,
)

WS_BASE_URL = "wss://ws.sharpapi.io"
DEFAULT_CHANNELS = "odds,ev"
DEFAULT_SPORTSBOOKS = "draftkings,betmgm,circa,pinnacle,fanduel,bovada"
DEFAULT_MARKETS = "moneyline,ml,point_spread,spread,run_line,puck_line,total_points,total,total_runs,total_goals,over_under"
ALLOWED_MAIN_MARKETS = set(SPREAD_MARKETS) | set(TOTAL_MARKETS) | set(ML_MARKETS)


async def open_ws_connection(ws_url: str, api_key: str, proxy_url: str | None = None):
    """
    Opens a WebSocket connection to `wss://ws.sharpapi.io`, routing through the
    ProtonVPN Switzerland proxy (`socks5h://127.0.0.1:1085` or `http://127.0.0.1:1086`)
    when active.
    """
    subprotocols = ["sharpapi-v1", f"sharpapi.key.{api_key}"]
    parsed = urlparse(ws_url)
    host = parsed.hostname or "ws.sharpapi.io"
    port = parsed.port or 443
    ssl_ctx = ssl.create_default_context()

    if proxy_url:
        from python_socks.async_.asyncio import Proxy

        # python-socks uses socks5:// (it resolves DNS remotely by default unless rdns=False)
        norm_proxy = proxy_url.replace("socks5h://", "socks5://")
        proxy = Proxy.from_url(norm_proxy, rdns=True)
        raw_sock = await proxy.connect(dest_host=host, dest_port=port, timeout=15)
        return await websockets.connect(
            ws_url,
            subprotocols=subprotocols,
            sock=raw_sock,
            ssl=ssl_ctx,
            server_hostname=host,
            max_size=2**21,  # 2MB frame limit per SharpAPI docs (>=512KB required)
            ping_interval=None,  # Managed via application {"type": "ping"} every 25s
        )

    return await websockets.connect(
        ws_url,
        subprotocols=subprotocols,
        ssl=ssl_ctx,
        max_size=2**21,
        ping_interval=None,
    )


class SharpAPIWebSocketEngine:
    def __init__(
        self,
        api_key: str,
        channels: str = DEFAULT_CHANNELS,
        sportsbooks: str = DEFAULT_SPORTSBOOKS,
        markets: str | None = DEFAULT_MARKETS,
        leagues: str | None = None,
        dry_run: bool = False,
        flush_interval_sec: float = 5.0,
    ):
        self.api_key = api_key
        self.channels = channels
        self.sportsbooks = sportsbooks
        self.markets = markets
        self.leagues = leagues
        self.dry_run = dry_run
        self.flush_interval_sec = flush_interval_sec

        # Keyed by odd["id"] -> normalized odd dict
        self.odds_map: dict[str, dict] = {}
        # Set of canonical event_ids that received delta updates since last DB flush
        self.dirty_events: set[str] = set()
        self.last_global_seq: str | None = None
        self.resuming: bool = False
        self.snapshot_ready: bool = False
        self.eid_to_db_id: dict[str, int] = {}

    def build_ws_url(self) -> str:
        params = {
            "api_key": self.api_key,
            "channels": self.channels,
        }
        if self.sportsbooks:
            params["sportsbook"] = self.sportsbooks
        if self.markets:
            params["market"] = self.markets
        if self.leagues:
            params["league"] = self.leagues
        if self.last_global_seq:
            params["from_seq"] = self.last_global_seq
        return f"{WS_BASE_URL}?{urlencode(params)}"

    def _ingest_odds_rows(self, rows: list[dict], default_book: str | None = None, is_delta: bool = False):
        for row in rows:
            if not isinstance(row, dict):
                continue
            oid = row.get("id")
            if not oid:
                continue
            mtype = (row.get("market_type") or "").lower()
            if mtype and mtype not in ALLOWED_MAIN_MARKETS and oid not in self.odds_map:
                continue
            # Skip deep alternate spreads/totals (> +/-250 juice) to keep memory footprint tiny (<35MB)
            if not is_delta and mtype in SPREAD_MARKETS or mtype in TOTAL_MARKETS:
                if row.get("is_main_line") is not True:
                    j_val = row.get("odds_american")
                    if j_val is not None and (j_val < -250 or j_val > 250):
                        continue

            book = (row.get("sportsbook") or default_book or "").lower()
            if is_delta and oid in self.odds_map:
                merged = self.odds_map[oid]
                for k in ("line", "odds_american", "is_live", "is_main_line", "is_active"):
                    if k in row:
                        merged[k] = row[k]
            else:
                self.odds_map[oid] = {
                    "id": oid,
                    "sportsbook": book,
                    "canonical_event_id": row.get("canonical_event_id") or row.get("event_id"),
                    "league": row.get("league"),
                    "sport": row.get("sport"),
                    "away_team": row.get("away_team"),
                    "home_team": row.get("home_team"),
                    "market_type": mtype,
                    "selection_type": row.get("selection_type"),
                    "line": row.get("line"),
                    "odds_american": row.get("odds_american"),
                    "is_live": row.get("is_live"),
                    "is_main_line": row.get("is_main_line"),
                    "is_active": row.get("is_active", True),
                }

            eid = self.odds_map[oid].get("canonical_event_id")
            if eid:
                base_eid = re.sub(r"_b\d+$", "", str(eid))
                self.dirty_events.add(base_eid)

    def flush_dirty_events_to_db(self) -> int:
        if not self.dirty_events:
            return 0

        dirty_batch = set(self.dirty_events)
        self.dirty_events.clear()

        # Group active odds in odds_map by base event_id for dirty events
        events_odds: dict[str, list[dict]] = {}
        for odd in self.odds_map.values():
            if odd.get("is_active") is False:
                continue
            eid = odd.get("canonical_event_id") or odd.get("event_id")
            if not eid:
                continue
            base_eid = re.sub(r"_b\d+$", "", str(eid))
            if base_eid in dirty_batch:
                events_odds.setdefault(base_eid, []).append(odd)

        if not events_odds:
            return 0

        conn = get_db_connection()
        cur = conn.cursor()
        translations = load_team_translations_map(cur)
        today_str = dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        updated = 0

        try:
            for base_eid, event_odds in events_odds.items():
                if not event_odds:
                    continue
                db_id = self.eid_to_db_id.get(base_eid)
                if not db_id:
                    sample = event_odds[0]
                    league = (sample.get("league") or "").lower()
                    sport = LEAGUE_TO_SPORT.get(league, (sample.get("sport") or "").upper())
                    raw_away = sample.get("away_team") or ""
                    raw_home = sample.get("home_team") or ""
                    m = re.search(r"(\d{4}-\d{2}-\d{2})", base_eid)
                    event_date = m.group(1) if m else today_str
                    if not raw_away or not raw_home:
                        continue
                    matched = match_game_in_db(cur, sport, raw_away, raw_home, event_date, eid=base_eid, translations=translations)
                    if not matched:
                        continue
                    db_id = matched[0]
                    self.eid_to_db_id[base_eid] = db_id

                live_spread = None
                live_spread_juice = None
                live_total = None
                live_total_juice = None
                live_moneyline = None
                live_book = None

                pre_spread_line_dk = None
                pre_spread_juice_dk = None
                pre_total_line_dk = None
                pre_total_juice_dk = None
                pre_ml_dk = None

                pre_spread_line_mgm = None
                pre_spread_juice_mgm = None
                pre_total_line_mgm = None
                pre_total_juice_mgm = None
                pre_ml_mgm = None

                best_spread_prio = 999
                best_spread_juice = None
                best_total_prio = 999
                best_total_juice = None
                best_ml_prio = 999
                best_ml_juice = None

                for o in event_odds:
                    o_book = (o.get("sportsbook") or "").lower()
                    if o_book in EXCLUDED_ODDS_BOOKS:
                        continue
                    o_market = (o.get("market_type") or "").lower()
                    o_sel = (o.get("selection_type") or "").lower()
                    o_line = o.get("line")
                    o_juice = o.get("odds_american")
                    is_live = bool(o.get("is_live"))
                    is_main = o.get("is_main_line") is True
                    is_reasonable_juice = o_juice is not None and -250 <= o_juice <= 250

                    if is_live:
                        if o_market in SPREAD_MARKETS and o_sel == "home":
                            if is_main or (live_spread is None and is_reasonable_juice):
                                live_spread = o_line
                                live_spread_juice = o_juice
                                live_book = o_book
                        elif o_market in TOTAL_MARKETS and o_sel == "over":
                            if is_main or (live_total is None and is_reasonable_juice):
                                live_total = o_line
                                live_total_juice = o_juice
                                if not live_book:
                                    live_book = o_book
                        elif o_market in ML_MARKETS and o_sel == "home":
                            if is_main or live_moneyline is None:
                                live_moneyline = o_juice
                                if not live_book:
                                    live_book = o_book
                    else:
                        if o_book == "draftkings":
                            if o_market in SPREAD_MARKETS and o_sel == "home":
                                if is_main or (is_reasonable_juice and pre_spread_line_dk is None):
                                    pre_spread_line_dk = o_line
                                    pre_spread_juice_dk = o_juice
                            elif o_market in TOTAL_MARKETS and o_sel == "over":
                                if is_main or (is_reasonable_juice and pre_total_line_dk is None):
                                    pre_total_line_dk = o_line
                                    pre_total_juice_dk = o_juice
                            elif o_market in ML_MARKETS and o_sel == "home":
                                if is_main or pre_ml_dk is None:
                                    pre_ml_dk = o_juice
                        elif o_book == "betmgm":
                            if o_market in SPREAD_MARKETS and o_sel == "home":
                                if is_main or (is_reasonable_juice and pre_spread_line_mgm is None):
                                    pre_spread_line_mgm = o_line
                                    pre_spread_juice_mgm = o_juice
                            elif o_market in TOTAL_MARKETS and o_sel == "over":
                                if is_main or (is_reasonable_juice and pre_total_line_mgm is None):
                                    pre_total_line_mgm = o_line
                                    pre_total_juice_mgm = o_juice
                            elif o_market in ML_MARKETS and o_sel == "home":
                                if is_main or pre_ml_mgm is None:
                                    pre_ml_mgm = o_juice

                        prio = LIVE_BOOK_PRIORITY.get(o_book, 99)
                        if o_market in SPREAD_MARKETS and o_sel == "home" and is_reasonable_juice and prio < best_spread_prio:
                            best_spread_prio = prio
                            best_spread_juice = o_juice
                        if o_market in TOTAL_MARKETS and o_sel == "over" and is_reasonable_juice and prio < best_total_prio:
                            best_total_prio = prio
                            best_total_juice = o_juice
                        if o_market in ML_MARKETS and o_sel == "home" and o_juice is not None and prio < best_ml_prio:
                            best_ml_prio = prio
                            best_ml_juice = o_juice

                if not self.dry_run:
                    from kickoff_cutoff import kicked_off_sql
                    _ko = kicked_off_sql(alias="sports.data")
                    cur.execute(
                        f"""
                        UPDATE sports.data
                        SET live_spread = COALESCE(%s, live_spread),
                            live_spread_juice = COALESCE(%s, live_spread_juice),
                            live_total = COALESCE(%s, live_total),
                            live_total_juice = COALESCE(%s, live_total_juice),
                            live_moneyline = COALESCE(%s, live_moneyline),
                            live_odds_book = COALESCE(%s, live_odds_book),
                            live_odds_updated_at = CASE WHEN %s IS NOT NULL THEN CURRENT_TIMESTAMP ELSE live_odds_updated_at END,
                            line_spread_dk = CASE WHEN NOT {_ko} OR line_spread_dk IS NULL THEN COALESCE(%s, line_spread_dk) ELSE line_spread_dk END,
                            line_total_dk = CASE WHEN NOT {_ko} OR line_total_dk IS NULL THEN COALESCE(%s, line_total_dk) ELSE line_total_dk END,
                            line_moneyline_dk = CASE WHEN NOT {_ko} OR line_moneyline_dk IS NULL THEN COALESCE(%s, line_moneyline_dk) ELSE line_moneyline_dk END,
                            juice_spread_dk = COALESCE(%s, juice_spread_dk),
                            juice_total_dk = COALESCE(%s, juice_total_dk),
                            juice_spread_mgm = COALESCE(%s, juice_spread_mgm),
                            juice_total_mgm = COALESCE(%s, juice_total_mgm),
                            juice_moneyline_mgm = COALESCE(%s, juice_moneyline_mgm),
                            line_spread_mgm = CASE WHEN NOT {_ko} OR line_spread_mgm IS NULL THEN COALESCE(%s, line_spread_mgm) ELSE line_spread_mgm END,
                            line_total_mgm = CASE WHEN NOT {_ko} OR line_total_mgm IS NULL THEN COALESCE(%s, line_total_mgm) ELSE line_total_mgm END,
                            line_moneyline_mgm = CASE WHEN NOT {_ko} OR line_moneyline_mgm IS NULL THEN COALESCE(%s, line_moneyline_mgm) ELSE line_moneyline_mgm END,
                            juice_spread = COALESCE(%s, %s, %s, juice_spread),
                            juice_total = COALESCE(%s, %s, %s, juice_total),
                            juice_moneyline = COALESCE(%s, %s, %s, juice_moneyline),
                            sharpapi_id = COALESCE(sharpapi_id, %s),
                            modified_at = CURRENT_TIMESTAMP
                        WHERE id = %s;
                        """,
                        (
                            live_spread, live_spread_juice, live_total, live_total_juice, live_moneyline, live_book,
                            live_spread or live_moneyline or live_total,
                            pre_spread_line_dk, pre_total_line_dk, pre_ml_dk,
                            pre_spread_juice_dk, pre_total_juice_dk,
                            pre_spread_juice_mgm, pre_total_juice_mgm, pre_ml_mgm,
                            pre_spread_line_mgm, pre_total_line_mgm, pre_ml_mgm,
                            pre_spread_juice_dk, pre_spread_juice_mgm, best_spread_juice,
                            pre_total_juice_dk, pre_total_juice_mgm, best_total_juice,
                            pre_ml_dk, pre_ml_mgm, best_ml_juice,
                            base_eid,
                            db_id,
                        ),
                    )
                updated += 1
        finally:
            cur.close()
            conn.close()

        return updated

    async def _keepalive_loop(self, ws, interval_sec: float = 25.0):
        try:
            while True:
                await asyncio.sleep(interval_sec)
                await ws.send(json.dumps({"type": "ping"}))
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def run(self, stop_after_snapshot: bool = False):
        backoff = 2.0
        while True:
            proxy_url = get_sharpapi_proxy_url(force_refresh=True)
            ws_url = self.build_ws_url()
            print(
                f"🔌 Connecting to SharpAPI WebSocket ({WS_BASE_URL}) | "
                f"Channels: {self.channels} | Proxy: {proxy_url or 'DIRECT'}...",
                flush=True,
            )
            keepalive_task = None
            try:
                ws = await open_ws_connection(ws_url, self.api_key, proxy_url=proxy_url)
                async with ws:
                    backoff = 2.0
                    keepalive_task = asyncio.create_task(self._keepalive_loop(ws, 25.0))
                    last_flush = time.time()

                    async for raw_msg in ws:
                        msg = json.loads(raw_msg)
                        mtype = msg.get("type") or msg.get("event")

                        if msg.get("global_seq"):
                            self.last_global_seq = str(msg["global_seq"])
                        elif msg.get("seq"):
                            self.last_global_seq = str(msg["seq"])

                        if mtype == "connected":
                            self.resuming = msg.get("resumed") is True
                            if not self.resuming:
                                self.odds_map.clear()
                            print(
                                f"✅ [WS connected] stream_id={msg.get('stream_id')} | "
                                f"tier={msg.get('tier')} | channels={msg.get('channels')} | "
                                f"resumed={self.resuming}",
                                flush=True,
                            )

                        elif mtype == "subscribed":
                            print(f"📡 [WS subscribed] channel={msg.get('channel')} filters={msg.get('filters')}", flush=True)

                        elif mtype in ("initial", "snapshot"):
                            if self.resuming:
                                self.odds_map.clear()
                                self.resuming = False
                            source_book = msg.get("source") or msg.get("book")
                            rows = msg.get("data") if isinstance(msg.get("data"), list) else (msg.get("odds") or [])
                            self._ingest_odds_rows(rows, default_book=source_book, is_delta=False)
                            print(f"📦 [WS initial] source={source_book or 'all'} rows={len(rows)} (total cached={len(self.odds_map)})", flush=True)

                        elif mtype == "snapshot:complete":
                            if msg.get("mode") == "full_resync" and self.resuming:
                                self.odds_map.clear()
                            self.resuming = False
                            self.snapshot_ready = True
                            if msg.get("last_seq"):
                                self.last_global_seq = str(msg["last_seq"])
                            flushed = self.flush_dirty_events_to_db()
                            last_flush = time.time()
                            print(
                                f"🎯 [WS snapshot:complete] books={msg.get('books')} "
                                f"total_odds={msg.get('total_odds', len(self.odds_map))} | "
                                f"Flushed {flushed} matched board events to sports.data.",
                                flush=True,
                            )
                            if stop_after_snapshot:
                                return

                        elif mtype == "odds:update":
                            source_book = msg.get("source") or msg.get("book")
                            rows = msg.get("data") if isinstance(msg.get("data"), list) else (msg.get("odds") or [])
                            self._ingest_odds_rows(rows, default_book=source_book, is_delta=True)
                            if self.snapshot_ready and (time.time() - last_flush) >= self.flush_interval_sec:
                                flushed = self.flush_dirty_events_to_db()
                                last_flush = time.time()
                                if flushed:
                                    print(f"⚡ [WS odds:update] Flushed {flushed} updated board game(s) to sports.data.", flush=True)

                        elif mtype in ("odds:removed", "odds:locked"):
                            for oid in msg.get("ids") or []:
                                self.odds_map.pop(oid, None)
                            for r in (msg.get("data") if isinstance(msg.get("data"), list) else []):
                                if isinstance(r, dict) and r.get("id"):
                                    self.odds_map.pop(r["id"], None)

                        elif mtype == "ev:detected":
                            opps = msg.get("data") if isinstance(msg.get("data"), list) else (msg.get("opportunities") or [])
                            if opps:
                                print(f"💎 [WS ev:detected] {len(opps)} +EV opportunity update(s) received.", flush=True)

                        elif mtype == "error":
                            print(f"⚠️ [WS error frame] {msg}", flush=True)

            except Exception as exc:
                print(f"⚠️ SharpAPI WebSocket disconnected ({exc}). Reconnecting in {backoff:.1f}s...", flush=True)
                if stop_after_snapshot:
                    raise
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 60.0)
            finally:
                if keepalive_task:
                    keepalive_task.cancel()


def main():
    parser = argparse.ArgumentParser(description="Real-time SharpAPI WebSocket stream listener for Betsy")
    parser.add_argument("--channels", default=DEFAULT_CHANNELS, help="Comma-separated channels (default: odds,ev)")
    parser.add_argument("--sportsbooks", default=DEFAULT_SPORTSBOOKS, help="Comma-separated sportsbooks")
    parser.add_argument("--leagues", default=None, help="Optional comma-separated league filter (e.g. nba,nhl,nfl,ncaab)")
    parser.add_argument("--once", action="store_true", help="Connect, process initial snapshot into DB, and exit")
    parser.add_argument("--dry-run", action="store_true", help="Run without writing to PostgreSQL")
    args = parser.parse_args()

    api_key = load_api_key()
    if not api_key:
        print("❌ Error: SHARP_API_KEY could not be loaded from environment or .env.local.")
        sys.exit(1)

    engine = SharpAPIWebSocketEngine(
        api_key=api_key,
        channels=args.channels,
        sportsbooks=args.sportsbooks,
        leagues=args.leagues,
        dry_run=args.dry_run,
    )
    asyncio.run(engine.run(stop_after_snapshot=args.once))


if __name__ == "__main__":
    main()
