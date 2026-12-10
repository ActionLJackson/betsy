#!/usr/bin/env python3
"""
derivative_pivot_judge.py
=========================
Conservative Derivative Pivot Screening & `gemini-4-neon-xhigh` Referee for
Betsy GPT Plays & Fades (`/betsy/gpt-plays-fades/`).

1. Strict lexical gate (`STRONG_DERIV_SWITCH_RE` + `STRICT_DERIV_REJECT_RE`):
   - Every model counted toward a derivative pivot MUST explicitly state in the
     same paragraph that the derivative is *superior / preferred / better value*
     than the full-game base wager, with NO hedging/rejection phrases.
   - Requires concrete line numbers (and resolved team side for Team Totals).
2. Authoritative `gemini-4-neon-xhigh` Adjudicator:
   - Persists decisions in `sports.derivative_pivot_decisions` keyed by `(mid, candidate_key)`.
   - Web requests read cached decisions in <1ms and asynchronously enqueue any
     newly discovered candidates to a single-flight background `agy` worker running
     `--model=gemini-4-neon-xhigh`.
   - Can also be run directly via CLI (`python derivative_pivot_judge.py --days 30`)
     to adjudicate all recent candidates synchronously.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

REPO_DIR = Path(__file__).resolve().parent
DATA_DIR = REPO_DIR / "data"
QUEUE_PATH = DATA_DIR / "pending_neon_pivot_queue.json"
LOCK_PATH = Path(tempfile.gettempdir()) / "betsy_neon_pivot_judge.lock"

PRIMARY_JUDGE_MODEL = os.environ.get("DERIVATIVE_JUDGE_MODEL", "gemini-4-neon-xhigh").strip()
BACKUP_JUDGE_MODEL = os.environ.get("DERIVATIVE_JUDGE_BACKUP_MODEL", "gemini-4-neon-high").strip()

# Requires explicit comparative superiority / switch wording (not mere mention or "isolates")
STRONG_DERIV_SWITCH_RE = re.compile(
    r"\b("
    r"(?:best|strongest|top|preferred|smarter|sharper|superior|higher[- ]ev|highest[- ]ev)\s+"
    r"(?:derivative|alternative|pivot|angle|bet|play|wager|vehicle|option|market|way\s+to\s+play)"
    r"|provides?\s+(?:much\s+|far\s+|materially\s+)?(?:superior|better|stronger|higher)\s+(?:risk[- ]adjusted\s+)?(?:value|edge|ev)"
    r"|(?:pivot|switch(?:ing)?)\s+(?:to|into|toward)\b"
    r"|(?:much\s+|far\s+|clearly\s+)?(?:better|superior|stronger|smarter)\s+(?:bet|play|wager|value|spot|angle|choice|vehicle)\s+than\b"
    r"|instead\s+of\s+(?:laying|taking|playing|betting|sweating|backing|the\s+full[- ]game|the\s+game\s+total|the\s+spread)"
    r"|prefer(?:red|able)?\s+(?:over|to)\s+(?:laying|taking|playing|betting|the\s+full[- ]game|the\s+spread|the\s+game\s+total|the\s+total)"
    r"|superior\s+to\s+(?:laying|taking|playing|the\s+full[- ]game|the\s+spread|the\s+game\s+total)"
    r")\b",
    re.IGNORECASE,
)

# Disqualifies hedged, conditional, secondary, or skeptical derivative commentary
STRICT_DERIV_REJECT_RE = re.compile(
    r"\b("
    r"insufficient\s+evidence|no\s+basis\s+to\s+rank|no\s+quoted\s+line|"
    r"not\s+necessarily\s+imply|does\s+not\s+independently|worse\s+value|"
    r"probably\s+not|not\s+better|neither\s+is|neither\s+derivative|"
    r"avoid\s+the|pass\s+on|do\s+not\s+recommend|inferior\s+to|no\s+derivative\s+edge|"
    r"secondary\s+angle|speculative|if\s+verified\s+evidence|only\s+if\b|unless\b|"
    r"however,\s+(?:those|this|there|no\b|it\b|the\s+line|1\d)"
    r")",
    re.IGNORECASE,
)


def ensure_decisions_table(cur) -> None:
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS sports.derivative_pivot_decisions (
            mid bigint NOT NULL,
            candidate_key text NOT NULL,
            should_pivot boolean NOT NULL,
            confidence numeric(4,2),
            canonical_line text,
            rationale text,
            model_used text DEFAULT 'gemini-4-neon-xhigh',
            decided_at timestamptz DEFAULT NOW(),
            PRIMARY KEY (mid, candidate_key)
        );
        """
    )


def load_pivot_decisions_django(mids: Iterable[int]) -> Dict[tuple, dict]:
    """
    Loads cached `gemini-4-neon-xhigh` pivot decisions for `mids` via Django connection
    using a SAVEPOINT so missing tables in unit tests never poison outer transactions.
    """
    mid_list = [int(m) for m in mids if m is not None]
    if not mid_list:
        return {}
    out: Dict[tuple, dict] = {}
    try:
        from django.db import connection, transaction
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(
                """
                SELECT mid, candidate_key, should_pivot, confidence, canonical_line, rationale, model_used
                FROM sports.derivative_pivot_decisions
                WHERE mid = ANY(%s)
                """,
                (mid_list,),
            )
            for mid, ckey, should_piv, conf, canon_line, rat, mod_used in cur.fetchall():
                out[(int(mid), str(ckey))] = {
                    "should_pivot": bool(should_piv),
                    "confidence": float(conf) if conf is not None else None,
                    "canonical_line": canon_line or "",
                    "rationale": rat or "",
                    "model_used": mod_used or PRIMARY_JUDGE_MODEL,
                }
    except Exception:
        pass
    return out


def _find_agy_bin() -> Optional[str]:
    extra = [os.path.expanduser("~/.local/bin"), "/usr/local/bin", "/opt/homebrew/bin"]
    search_path = ":".join(extra + [os.environ.get("PATH", "")])
    found = shutil.which("agy", path=search_path)
    if found and os.path.exists(found):
        return found
    for cand in (os.path.expanduser("~/.local/bin/agy"), "/usr/local/bin/agy"):
        if os.path.exists(cand):
            return cand
    return None


def call_neon_xhigh_judge(candidate: Dict[str, Any], timeout_sec: int = 150) -> Optional[Dict[str, Any]]:
    """
    Calls `agy --model=gemini-4-neon-xhigh` to make a strict, conservative decision
    on whether to replace the base play/fade with the proposed derivative market.
    """
    agy_bin = _find_agy_bin()
    if not agy_bin:
        return None

    snippets_txt = "\n".join(f"- {s}" for s in (candidate.get("snippets") or []))
    prompt = (
        "You are Betsy's strict, conservative Derivative Switch Referee.\n"
        "Default decision MUST be `should_pivot: false` (keep the base wager).\n"
        "ONLY return `should_pivot: true` when AT LEAST TWO AI models below explicitly, "
        "unambiguously, and without hedging recommend betting THIS exact derivative line "
        "INSTEAD OF the base wager because it has materially stronger expected value (+EV).\n"
        "Reject (`should_pivot: false`) if:\n"
        "1. Either model is merely discussing a hypothetical ('if X happens', 'secondary angle', 'candidate'), hedging ('however', 'insufficient evidence'), or lacking a concrete line.\n"
        "2. The derivative contradicts the directional thesis of our base action, or the base play is already cleaner/stronger.\n"
        "3. Models disagree on which team or direction the derivative applies to.\n\n"
        f"Matchup: {candidate.get('matchup', '')} ({candidate.get('sport', '')})\n"
        f"Specialist Original Pick: {candidate.get('pick_text', '')}\n"
        f"Our Base Action (if no pivot): {candidate.get('base_action', '')} (Base AI Score: {candidate.get('eff_score', '')})\n"
        f"Proposed Derivative Switch: {candidate.get('deriv_label', '')} ({candidate.get('deriv_bet_type', '')})\n"
        f"Model Excerpts:\n{snippets_txt}\n\n"
        "Respond with ONLY a single-line JSON object (no markdown fences):\n"
        "{\"should_pivot\": false, \"confidence\": 8.0, \"rationale\": \"short 1-sentence reason under 22 words\"}"
    )

    proc_env = os.environ.copy()
    extra = [os.path.expanduser("~/.local/bin"), "/usr/local/bin", "/opt/homebrew/bin"]
    proc_env["PATH"] = ":".join(extra + [proc_env.get("PATH", "")])

    for model_slug in (PRIMARY_JUDGE_MODEL, BACKUP_JUDGE_MODEL):
        if not model_slug:
            continue
        try:
            cmd = [
                agy_bin,
                "--print",
                prompt,
                f"--model={model_slug}",
                "--disable-slash-commands",
                f"--print-timeout={timeout_sec}s",
                "--dangerously-skip-permissions",
            ]
            res = subprocess.run(
                cmd,
                cwd=tempfile.gettempdir(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_sec + 15,
                env=proc_env,
                check=False,
            )
            raw = (res.stdout or "").strip()
            if res.returncode != 0 or not raw:
                continue
            m_json = re.search(r"\{.*\}", raw, re.DOTALL)
            if not m_json:
                continue
            parsed = json.loads(m_json.group(0))
            if "should_pivot" not in parsed:
                continue
            conf_val = parsed.get("confidence")
            try:
                conf_f = round(float(conf_val), 2) if conf_val is not None else 7.5
            except (TypeError, ValueError):
                conf_f = 7.5
            return {
                "should_pivot": bool(parsed["should_pivot"]),
                "confidence": conf_f,
                "canonical_line": str(candidate.get("deriv_label") or ""),
                "rationale": str(parsed.get("rationale") or "").strip()[:240],
                "model_used": model_slug,
            }
        except Exception as exc:
            print(f"[deriv-judge] Warning calling {model_slug} for mid={candidate.get('mid')}: {exc}", flush=True)
    return None


def enqueue_pending_candidates(candidates: List[Dict[str, Any]]) -> None:
    """
    Non-blocking enqueue of unjudged derivative candidates from a web request,
    spawning a single background drain process if not already active.
    Skipped automatically during unit tests (`manage.py test`).
    """
    if not candidates or "test" in sys.argv:
        return
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        existing: Dict[str, Dict[str, Any]] = {}
        if QUEUE_PATH.exists():
            try:
                loaded = json.loads(QUEUE_PATH.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    for item in loaded:
                        k = f"{item.get('mid')}|{item.get('candidate_key')}"
                        existing[k] = item
            except Exception:
                existing = {}

        added = 0
        for c in candidates:
            k = f"{c.get('mid')}|{c.get('candidate_key')}"
            if k not in existing:
                existing[k] = c
                added += 1

        if added:
            tmp_p = QUEUE_PATH.with_suffix(".tmp")
            tmp_p.write_text(json.dumps(list(existing.values()), indent=2), encoding="utf-8")
            tmp_p.replace(QUEUE_PATH)

        # Check if background worker is already alive
        if LOCK_PATH.exists():
            try:
                pid = int(LOCK_PATH.read_text(encoding="utf-8").strip())
                os.kill(pid, 0)
                return  # Already running
            except Exception:
                pass

        if existing:
            subprocess.Popen(
                [sys.executable, str( Path(__file__).resolve() ), "--drain-queue"],
                cwd=str(REPO_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    except Exception:
        pass


def _get_pg_conn():
    import psycopg2
    import socket
    from venv_python import is_standalone_mode

    # On the Lightsail web subscriber, write directly through the reverse SSH tunnel
    # to the Mac Studio Publisher (:15432) whenever reachable so subscriber tables
    # never experience logical-replication `insert_exists` conflicts.
    if not is_standalone_mode() and sys.platform != "darwin" and not os.environ.get("SPORTS_DB_DSN"):
        try:
            with socket.create_connection(("127.0.0.1", 15432), timeout=0.5):
                return psycopg2.connect(
                    "dbname='sports' user='postgres' host='127.0.0.1' port='15432'",
                    connect_timeout=4,
                )
        except Exception:
            pass

    dsn = os.environ.get(
        "SPORTS_DB_DSN",
        "dbname='sports' user='postgres' host='localhost' port='5432'",
    )
    return psycopg2.connect(dsn, connect_timeout=4)


def drain_queue(max_items: int = 25) -> int:
    """Processes queued candidates via `gemini-4-neon-xhigh` and saves decisions to PostgreSQL."""
    if LOCK_PATH.exists():
        try:
            old_pid = int(LOCK_PATH.read_text(encoding="utf-8").strip())
            if old_pid != os.getpid():
                os.kill(old_pid, 0)
                return 0
        except Exception:
            pass
    try:
        LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass

    processed = 0
    try:
        if not QUEUE_PATH.exists():
            return 0
        items = json.loads(QUEUE_PATH.read_text(encoding="utf-8"))
        if not isinstance(items, list) or not items:
            return 0

        conn = _get_pg_conn()
        conn.autocommit = True
        with conn.cursor() as cur:
            ensure_decisions_table(cur)

        remaining = []
        for idx, item in enumerate(items):
            if idx >= max_items:
                remaining.append(item)
                continue
            mid = int(item["mid"])
            ckey = str(item["candidate_key"])
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM sports.derivative_pivot_decisions WHERE mid = %s AND candidate_key = %s",
                    (mid, ckey),
                )
                if cur.fetchone():
                    continue
            verdict = call_neon_xhigh_judge(item)
            if verdict is not None:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO sports.derivative_pivot_decisions
                            (mid, candidate_key, should_pivot, confidence, canonical_line, rationale, model_used, decided_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
                        ON CONFLICT (mid, candidate_key) DO UPDATE SET
                            should_pivot = EXCLUDED.should_pivot,
                            confidence = EXCLUDED.confidence,
                            canonical_line = EXCLUDED.canonical_line,
                            rationale = EXCLUDED.rationale,
                            model_used = EXCLUDED.model_used,
                            decided_at = NOW()
                        """,
                        (
                            mid,
                            ckey,
                            verdict["should_pivot"],
                            verdict["confidence"],
                            verdict["canonical_line"],
                            verdict["rationale"],
                            verdict["model_used"],
                        ),
                    )
                processed += 1
                print(
                    f"[deriv-judge] mid={mid} ({ckey}) -> should_pivot={verdict['should_pivot']} "
                    f"({verdict['model_used']}): {verdict['rationale']}",
                    flush=True,
                )
            else:
                remaining.append(item)
        conn.close()

        tmp_p = QUEUE_PATH.with_suffix(".tmp")
        tmp_p.write_text(json.dumps(remaining, indent=2), encoding="utf-8")
        tmp_p.replace(QUEUE_PATH)
    finally:
        try:
            LOCK_PATH.unlink(missing_ok=True)
        except Exception:
            pass
    return processed


def backfill_days(days: int = 14, limit: int = 30) -> int:
    """
    Scans selective-capper picks from the last `days` days, identifies any strict
    derivative candidates not yet judged by `gemini-4-neon-xhigh`, and adjudicates them.
    """
    django_dir = REPO_DIR / "django"
    if str(django_dir) not in sys.path:
        sys.path.insert(0, str(django_dir))
    if str(REPO_DIR) not in sys.path:
        sys.path.insert(0, str(REPO_DIR))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")
    import django
    django.setup()

    from sports.views import (
        _classify_specialist_cohort,
        _is_player_prop_pick,
        _is_selective_specialist_capper,
        _normalize_booster_sport,
        _specialist_ai_thresholds,
        _resolve_clean_matchup_label,
        _extract_bet_type_and_exact_spread,
        _evaluate_row_derivative_pivot,
    )

    conn = _get_pg_conn()
    conn.autocommit = True
    with conn.cursor() as cur:
        ensure_decisions_table(cur)
        cur.execute(
            """
            SELECT p.mid, p.sport, p.expert_name, p.pick_text, p.prop,
                   p.average_score, p.score_gemini, p.score_openai, p.score_claude, p.score_gpt_oss,
                   p.score_grok, p.score_kimi, p.result,
                   d.away_team, d.home_team, d.away_score, d.home_score,
                   d.away_reg_score, d.home_reg_score, d.is_final, d.is_overtime,
                   p.prediction_openai_text, p.prediction_gemini_text, p.prediction_claude_text,
                   p.prediction_gpt_oss_text, p.prediction_grok_text, p.prediction_kimi_text
            FROM temp.picks p
            LEFT JOIN sports.data d ON p.sports_data_id = d.id
            WHERE COALESCE(d.date, p.created_at) >= NOW() - (%s || ' days')::interval
            ORDER BY COALESCE(d.date, p.created_at) DESC
            """,
            (str(days),),
        )
        rows = cur.fetchall()

    existing_decisions = load_pivot_decisions_django([r[0] for r in rows if r[0]])
    to_judge: List[Dict[str, Any]] = []

    for r in rows:
        (
            mid, sp, exp, pt, is_prop,
            avg_s, gem_s, oai_s, cld_s, oss_s, grk_s, kim_s, res,
            at, ht, asc, hsc, arsc, hrsc, is_fin, is_ot,
            tx_oai, tx_gem, tx_cld, tx_oss, tx_grk, tx_kim
        ) = r
        sp_norm = _normalize_booster_sport(sp, pt or "")
        is_pr = _is_player_prop_pick(pt or "", bool(is_prop))
        if not _is_selective_specialist_capper(exp, conn=conn, sport=sp_norm, is_prop=is_pr, pick_text=pt or ""):
            continue
        cohort = _classify_specialist_cohort(exp or "")
        play_hi, fade_lo = _specialist_ai_thresholds(cohort)
        scores = [float(x) for x in (avg_s, gem_s, oai_s) if x is not None]
        eff = (float(avg_s) if avg_s is not None else (sum(scores) / len(scores))) if scores else None
        if eff is None or (res is not None and fade_lo <= eff < play_hi):
            continue
        is_rec = eff >= play_hi
        matchup_lbl, db_m = _resolve_clean_matchup_label(pt or "", at, ht)
        _, base_exact, _ = _extract_bet_type_and_exact_spread(pt or "", bool(is_prop), is_rec, at, ht)
        provs = [
            {"key": "openai", "score": oai_s, "text": tx_oai or ""},
            {"key": "gemini", "score": gem_s, "text": tx_gem or ""},
            {"key": "claude", "score": cld_s, "text": tx_cld or ""},
            {"key": "gpt_oss", "score": oss_s, "text": tx_oss or ""},
            {"key": "grok", "score": grk_s, "text": tx_grk or ""},
            {"key": "kimi", "score": kim_s, "text": tx_kim or ""},
        ]
        pending_collector: List[Dict[str, Any]] = []
        _evaluate_row_derivative_pivot(
            pt or "", bool(is_prop), provs, eff, is_rec,
            at, ht, db_m, asc, hsc, arsc, hrsc, bool(is_fin),
            mid=mid, sport=sp or "", matchup_label=matchup_lbl, base_action_label=base_exact,
            decisions_map=existing_decisions, pending_out=pending_collector,
            is_overtime=bool(is_ot),
        )
        for cand in pending_collector:
            to_judge.append(cand)
            if len(to_judge) >= limit:
                break
        if len(to_judge) >= limit:
            break

    conn.close()
    if not to_judge:
        print(f"[deriv-judge] No unjudged strict derivative candidates found in last {days} days.")
        return 0

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    QUEUE_PATH.write_text(json.dumps(to_judge, indent=2), encoding="utf-8")
    print(f"[deriv-judge] Adjudicating {len(to_judge)} strict derivative candidates with {PRIMARY_JUDGE_MODEL}...")
    return drain_queue(max_items=limit)


def main() -> None:
    ap = argparse.ArgumentParser(description="Adjudicate GPT Plays & Fades derivative switches via gemini-4-neon-xhigh.")
    ap.add_argument("--drain-queue", action="store_true", help="Drain queued candidates asynchronously.")
    ap.add_argument("--days", type=int, default=14, help="Lookback days when running --backfill.")
    ap.add_argument("--limit", type=int, default=25, help="Max candidates to judge in one run.")
    args = ap.parse_args()

    if args.drain_queue:
        drain_queue(max_items=args.limit)
    else:
        backfill_days(days=args.days, limit=args.limit)


if __name__ == "__main__":
    main()
