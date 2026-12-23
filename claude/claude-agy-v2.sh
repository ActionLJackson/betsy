#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${SCRIPT_DIR}"

load_env_file() {
  local file="$1"
  [ -f "$file" ] || return 0

  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [ -z "$line" ] && continue
    [[ "$line" == \#* ]] && continue
    [[ "$line" != *=* ]] && continue

    local key="${line%%=*}"
    local value="${line#*=}"
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    value="${value%\"}"
    value="${value#\"}"
    value="${value%\'}"
    value="${value#\'}"

    case "$key" in
      CLAUDE_MODEL|CLAUDE_EFFORT|CLAUDE_FALLBACK_MODEL|CLAUDE_SECOND_FALLBACK_MODEL|CLAUDE_THIRD_FALLBACK_MODEL|AGY_BIN)
        if [ -z "${!key:-}" ]; then
          export "$key=$value"
        fi
        ;;
    esac
  done < "$file"
}

load_env_file "${REPO_DIR}/.env.local"
load_env_file "${REPO_DIR}/.env"
load_env_file "${REPO_DIR}/env.txt"
load_env_file "${SCRIPT_DIR}/.env"

GAME=$1
GAME_ID=$2
MESSAGE_ID=$3
SPORT_MD=${4:-"MAJOR.md"}
PIKKIT_FILE=${5:-}

LOCAL_SPLITS_DIR="../todays_splits"
LOCAL_FILES=()

if [ -n "$SPORT_MD" ] && [ "$SPORT_MD" != "MAJOR.md" ] && [ "$SPORT_MD" != "NO_DB_CONTEXT.md" ] && [ -f "${LOCAL_SPLITS_DIR}/${SPORT_MD}" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${SPORT_MD}")
elif [ -f "${SPORT_MD}" ] && [ "$SPORT_MD" != "MAJOR.md" ]; then
  LOCAL_FILES+=("${SPORT_MD}")
else
  # Find or generate single-game splits-free fundamental + blinded-KNN context file for GAME_ID
  SNAPSHOT_FILE=$(ls -t ${LOCAL_SPLITS_DIR}/fundamental_knn_*${GAME_ID}*.md ${LOCAL_SPLITS_DIR}/analysis_snapshot_*${GAME_ID}*.md 2>/dev/null | head -n 1)
  if [ -n "$SNAPSHOT_FILE" ] && [ -f "$SNAPSHOT_FILE" ]; then
    LOCAL_FILES+=("$SNAPSHOT_FILE")
  else
    "$PYTHON_BIN" -c "
import os, sys, psycopg2
sys.path.insert(0, '${REPO_DIR}')
from fundamental_knn_helper import generate_game_fundamental_knn_context
try:
    dsn = os.environ.get('SPORTS_DB_DSN') or f\"dbname=sports user=postgres host={os.environ.get('PGHOST', 'localhost')} port={os.environ.get('PGPORT', '5432')}\"
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    fn = generate_game_fundamental_knn_context(conn.cursor(), '${GAME_ID}', '', '', '''${GAME}''', context_id='${GAME_ID}', write_missing_context=True)
    if fn:
        print(fn)
except Exception:
    pass
" > tmp_ctx_${GAME_ID}.txt 2>/dev/null
    GEN_FN=$(cat tmp_ctx_${GAME_ID}.txt 2>/dev/null | tr -d ' \n\r')
    rm -f tmp_ctx_${GAME_ID}.txt
    if [ -n "$GEN_FN" ] && [ -f "${LOCAL_SPLITS_DIR}/${GEN_FN}" ]; then
      LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${GEN_FN}")
    fi
  fi
fi

read -r -d '' FULL_PROMPT << 'EOF'
Search the internet for any possible inside info on this game, injury cluster updates, ex-player/transfer familiarity, or hidden on-field advantages that may not be priced into the market. Also consider the hidden advantages of the opposite side of the bet to be unbiased.

CRITICAL ANTI-BIAS & EMPIRICAL COVER-MARGIN CALIBRATION DIRECTIVE:
1. DO NOT use or reference public betting splits, ticket %, cash %, handle gaps, or Reverse Line Movement (RLM). Betsy's decision trees and Foundation ROI Model evaluate market splits separately; your score must be 100% orthogonal to market splits to eliminate double-counting.
2. Focus on empirically proven Positive Cover-Margin Drivers (r > 0 with win/cover margin):
   - UPREGULATE:
     a) Run Defense Mismatch / Ground Dominance (+2.88 pts cover margin overall; +8.40 pts in CFB when top-25 rush offense faces >90th rush defense).
     b) Secondary / CB Cluster Injury Mismatch (+2.23 pts cover margin overall; +3.56 pts in CFB when multiple starting DBs/CBs are out vs. a capable passing attack).
     c) Pace / Tempo Mismatch (+1.32 pts cover margin) & Revenge / Ex-Player / Former Starter Inside Info (+1.15 pts cover margin).
     d) Spreads vs. Totals Calibration: Historical spreads produce +1.84 pts cover margin (53.2% win) vs. -0.05 pts on totals; apply a stricter fundamental bar to full-game totals.
   - DOWNREGULATE / FADE (Proven Negative-EV Traps, r < 0 — Aggressively penalize or emit VERY_BAD_BET <= 2.5):
     a) Lookahead / Letdown / Sandwich Spot: 36.0% win rate (-3.94 pts cover margin, p=0.026) — our #1 fade signal.
     b) Backup QB / Goalie / Bullpen Over-Adjustment: 46.2% win rate (-2.44 pts cover margin) — oddsmakers over-adjust lines for backups.
     c) Red Zone TD% / Goal-Line Efficiency: 46.8% win rate (-1.49 pts cover margin, p=0.0056) — high-variance noise that mean-reverts.
     d) Routine Weather Narratives (-0.83 pts overall; -3.81 pts in NFL), Rest Advantage / Bye Week (-0.58 pts, 42.0% win), and Player Birthdays (noise).
3. BLINDED HISTORICAL KNN ANALOGS & DERIVATIVE MARKETS:
   - Compare this contest's subjective situational factors and line structure against the team-blinded historical analogs (`[HOME_TEAM]` vs `[AWAY_TEAM]`, doubled search radius via Home<->Road and -Spread flipping) in the attached context.
   - Also evaluate derivative market value: assess if an implied team total (Over/Under) or 1H/First 5 Innings wager provides better value than the full game line (or for Tennis, evaluate Set Spread +1.5/-1.5 vs match line).

Return the complete final answer in this run. Do not defer or say you need to do more work.

Every response MUST end with your final structured verdict in this exact format, as the last three lines (before any keyword), even if your view is only a lean or neutral:

Prediction: <strong_agree | lean_agree | neutral | lean_disagree | strong_disagree>
Confidence: <very confident | confident | neutral | low confidence | very low confidence>
Prediction Score: <score from 1 to 10>/10

Rating Guidelines for Prediction Score (1 to 10):
- Rate based on EXPECTED VALUE (+EV) and fundamental cover-margin edge relative to the odds (10 = strongest positive value / highest edge, 5 = neutral / fairly priced / no edge, 1 = strongest negative value / worst bet).
- Use the whole scale. A lean toward the play should score above 5 (e.g. 6.0-7.0) and a lean against should score below 5 (e.g. 3.0-4.0). Reserve exactly 5 for a genuinely fair price with no edge either way.
- For moneyline underdogs (+plus money), do NOT penalize them simply for lower win probability; evaluate based on value vs fair price.
- If you strongly agree this is a high-value bet (Prediction Score >= 7.5), append the keyword MAD_GOOD_BET on a new line at the very end.
- If you strongly disagree enough to bet the opposite or identify a negative-EV narrative trap (Prediction Score <= 2.5), append the keyword VERY_BAD_BET on a new line at the very end.
- Do not use or mention those two keywords anywhere else in the response.
EOF

if [ -n "$CUSTOM_PROMPT" ]; then
  FULL_PROMPT="$CUSTOM_PROMPT"
fi

rm -f answer_approval.html approval.md ../approval.md last_model_used.txt last_conversation_id.txt agy_raw_out.json

AGY_BIN="${AGY_BIN:-agy}"
if ! command -v "$AGY_BIN" >/dev/null 2>&1; then
  if [ -x "$HOME/.local/bin/agy" ]; then
    AGY_BIN="$HOME/.local/bin/agy"
  fi
fi

normalize_agy_model() {
  case "$1" in
    gemini-argon-4*|gemini-4-argon*) echo "gemini-4-carbon-high" ;;
    gemini-carbon-4-high) echo "gemini-4-carbon-high" ;;
    gemini-carbon-4-medium) echo "gemini-4-carbon-medium" ;;
    gemini-carbon-4-low) echo "gemini-4-carbon-low" ;;
    gemini-carbon-4) echo "gemini-4-carbon-high" ;;
    *) echo "$1" ;;
  esac
}

PRIMARY_MODEL="$(normalize_agy_model "${CLAUDE_MODEL:-claude-opus-5-5-medium}")"
FALLBACK_MODEL="$(normalize_agy_model "${CLAUDE_FALLBACK_MODEL:-gemini-4-carbon-high}")"
SECOND_FALLBACK_MODEL="$(normalize_agy_model "${CLAUDE_SECOND_FALLBACK_MODEL:-claude-sonnet-5-5-medium}")"
THIRD_FALLBACK_MODEL="$(normalize_agy_model "${CLAUDE_THIRD_FALLBACK_MODEL:-gemini-3.8-flash-high}")"

CANDIDATES=()
for m in "$PRIMARY_MODEL" "$FALLBACK_MODEL" "$SECOND_FALLBACK_MODEL" "$THIRD_FALLBACK_MODEL"; do
  [ -n "$m" ] || continue
  already_added=0
  for existing in "${CANDIDATES[@]}"; do
    if [ "$existing" = "$m" ]; then
      already_added=1
      break
    fi
  done
  if [ "$already_added" -eq 0 ]; then
    CANDIDATES+=("$m")
  fi
done

COMBINED_PROMPT="$FULL_PROMPT"$'\n\n'"Target Selection: $GAME"$'\n\n'"Here is the splits-free fundamental & blinded-KNN context data:"
for f in "${LOCAL_FILES[@]}"; do
  if [ -f "$f" ]; then
    SANITIZED_CONTENT=$("$PYTHON_BIN" -c "
import sys
sys.path.insert(0, '${REPO_DIR}')
from pathlib import Path
from fundamental_knn_helper import sanitize_context_text_for_v2
print(sanitize_context_text_for_v2(Path('''$f''').read_text(encoding='utf-8', errors='replace')))
" 2>/dev/null || cat "$f")
    COMBINED_PROMPT="$COMBINED_PROMPT"$'\n\n'"--- $(basename "$f") ---"$'\n'"$SANITIZED_CONTENT"
  fi
done

HAS_AGY_AUTH=0
for auth_dir in "$HOME/.antigravity" "$HOME/.config/antigravity" "$HOME/.gemini"; do
  if [ -d "$auth_dir" ] && [ -n "$(ls -A "$auth_dir" 2>/dev/null)" ]; then
    HAS_AGY_AUTH=1
    break
  fi
done
if [ "$HAS_AGY_AUTH" -eq 0 ]; then
  echo "[claude-agy-v2] Skipping unauthenticated agy CLI (no local agy credentials mounted)."
  exit 1
fi

MODEL_SUCCESS=0
MODEL_USED=""

for CANDIDATE in "${CANDIDATES[@]}"; do
  echo "Using Antigravity CLI (agy) with ${CANDIDATE} (v2 Fundamental+KNN, timeout: 5m)..."
  rm -f answer_approval.html agy_raw_out.json

  "$AGY_BIN" --print "$COMBINED_PROMPT" --model="$CANDIDATE" --output-format json --print-timeout 5m0s --dangerously-skip-permissions > agy_raw_out.json
  agy_exit=$?
  if [ $agy_exit -eq 0 ] && [ -s agy_raw_out.json ]; then
    "$PYTHON_BIN" - agy_raw_out.json answer_approval.html last_conversation_id.txt << 'PY'
import json, sys
from pathlib import Path
raw = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace").strip()
if not raw:
    sys.exit(1)
cands = [raw] + [ln.strip() for ln in reversed(raw.splitlines()) if ln.strip().startswith("{") and ln.strip().endswith("}")][:1]
cid, txt, ok = "", "", False
for c in cands:
    try:
        d = json.loads(c)
        if isinstance(d, dict) and ("response" in d or "status" in d or "conversation_id" in d):
            ok = True
            if str(d.get("status") or "").upper() == "ERROR":
                print(f"[claude-agy-v2] agy JSON error: {d.get('error') or 'ERROR'}", file=sys.stderr)
                sys.exit(1)
            cid = str(d.get("conversation_id") or "").strip()
            txt = str(d.get("response") or d.get("text") or "").strip()
            break
    except Exception:
        continue
if not ok:
    txt = raw
if not txt:
    sys.exit(1)
Path(sys.argv[2]).write_text(txt + "\n", encoding="utf-8")
if cid:
    Path(sys.argv[3]).write_text(cid + "\n", encoding="utf-8")
PY
    agy_exit=$?
  fi
  rm -f agy_raw_out.json

  if [ $agy_exit -eq 0 ] && [ -f answer_approval.html ] && [ -s answer_approval.html ] && ! grep -q "Error:" answer_approval.html; then
    MODEL_SUCCESS=1
    MODEL_USED="$CANDIDATE"
    echo "$CANDIDATE" > last_model_used.txt
    break
  else
    echo "Warning: '${CANDIDATE}' failed (exit code: $agy_exit) or timed out (>5m). Trying fallback..." >&2
  fi
done

if [ $MODEL_SUCCESS -eq 0 ] && [ "$(uname -s)" = "Darwin" ] && [ "${ENABLE_BETSY_AI_FAILOVER:-1}" != "0" ]; then
  echo "All local Mac Studio Claude agy candidates failed; attempting remote agy failover on betsy (${PRIMARY_MODEL})..."
  COMBINED_PROMPT="$COMBINED_PROMPT" PRIMARY_MODEL="$PRIMARY_MODEL" "$PYTHON_BIN" -c '
import os, subprocess, sys
from pathlib import Path
prompt = os.environ["COMBINED_PROMPT"]
model = os.environ.get("PRIMARY_MODEL", "claude-opus-5-5-medium")
remote_py = (
    "import subprocess, sys; p = sys.stdin.read(); "
    f"r = subprocess.run([\"/usr/local/bin/agy\", \"--print\", p, \"--model={model}\", \"--print-timeout=5m0s\", \"--dangerously-skip-permissions\"], capture_output=True, text=True, timeout=315); "
    "sys.stdout.write(r.stdout or \"\"); sys.exit(0 if (r.returncode == 0 and (r.stdout or \"\").strip()) else 1)"
)
res = subprocess.run(
    ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "betsy", f"/home/ubuntu/git/betsy/.venv/bin/python -c {remote_py!r}"],
    input=prompt, capture_output=True, text=True, timeout=330,
)
if res.returncode == 0 and (res.stdout or "").strip() and "Error:" not in res.stdout:
    Path("answer_approval.html").write_text(res.stdout, encoding="utf-8")
    sys.exit(0)
sys.exit(1)
' 2>/dev/null
  if [ $? -eq 0 ] && [ -s answer_approval.html ]; then
    MODEL_SUCCESS=1
    MODEL_USED="${PRIMARY_MODEL} (betsy-failover)"
    echo "$MODEL_USED" > last_model_used.txt
  fi
fi

if [ $MODEL_SUCCESS -eq 1 ] && [ -f answer_approval.html ] && [ -s answer_approval.html ]; then
  cp -f answer_approval.html approval.md
  export API_RESPONSE=$(cat approval.md)
  DISPLAY_MODEL="Claude Opus 5.5 (v2 Fundamental+KNN)"
  if [[ "$MODEL_USED" == *"sonnet"* ]]; then
    DISPLAY_MODEL="Claude Sonnet 5.5 (v2 Fundamental+KNN)"
  elif [[ "$MODEL_USED" != *"claude"* ]]; then
    DISPLAY_MODEL="Claude Opus 5.5 v2 (Backup: ${MODEL_USED})"
  fi
  perl -i -pe "print \"*== ${DISPLAY_MODEL}: $GAME ===*\n\" if $. == 1" approval.md
  cp -f approval.md raw_response_${GAME_ID}.claude.txt
  mkdir -p ~/tmp/responses
  "$PYTHON_BIN" "$REPO_DIR/betsy_tar_store.py" response --rm raw_response_*.txt 2>/dev/null || rm -f raw_response_*.txt

  if [ ! -f full_prompt_$GAME_ID.md ]; then
    echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  fi
  "$PYTHON_BIN" "$REPO_DIR/betsy_tar_store.py" prompt --rm full_prompt_$GAME_ID.md 2>/dev/null || rm -f full_prompt_$GAME_ID.md

  SCORE=$(grep -iE '(prediction\s*score|prediction\s*value|confidence\s*score|rating)' approval.md | grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' | tail -1 | sed 's/\/.*//' | tr -d ' ')
  if [ -z "$SCORE" ]; then
      SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' approval.md | tail -1 | sed 's/\/.*//' | tr -d ' ')
  fi
  if [ -z "$SCORE" ]; then
      if grep -qi "Prediction:.*strong_agree" approval.md; then
          SCORE=8.5
      elif grep -qi "Prediction:.*lean_agree" approval.md; then
          SCORE=6.5
      elif grep -qi "Prediction:.*lean_disagree" approval.md; then
          SCORE=3.5
      elif grep -qi "Prediction:.*strong_disagree" approval.md; then
          SCORE=1.5
      elif grep -q "MAD_GOOD_BET" approval.md; then
          SCORE=8
      elif grep -q "VERY_BAD_BET" approval.md; then
          SCORE=2
      else
          SCORE=5
      fi
  fi
  SCORE=${SCORE:-5}
  export API_RESPONSE=$(cat approval.md)
  if [ "${SKIP_SLACK:-0}" != "1" ]; then
    echo "printing to slack (score: $SCORE): $API_RESPONSE"
    if [ -n "$MESSAGE_ID" ]; then
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-claude --slack-provider claude
    else
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --score "$SCORE" --update-score-db-claude --slack-provider claude
    fi
  fi
  cp -f approval.md ../
else
  echo "Error: Claude v2 analysis failed across all candidates or did not generate answer_approval.html"
  exit 1
fi
