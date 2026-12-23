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
      GEMINI_API_KEY|GEMINI_API_KEY2|GEMINI_MODEL|GEMINI_MODEL_CANDIDATES|ANTIGRAVITY_MODEL|AGENTAPI_BIN|AGY_BIN|AGY_MODEL|AGY_EFFORT|AGY_BACKUP_MODEL|AGY_SECOND_BACKUP_MODEL)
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
export GEMINI_MODEL_CANDIDATES="${GEMINI_MODEL_CANDIDATES:-gemini-4-neon-xhigh}"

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
Search the internet for any possible inside info on this game, injury cluster updates, ex-player/transfer familiarity, or hidden on-field advantages that may not be priced into the market. Also consider the hidden advantages of the opposite side of the bet to remain completely unbiased.

CRITICAL ANTI-BIAS & EMPIRICAL COVER-MARGIN CALIBRATION DIRECTIVE:
1. DO NOT use or reference public betting splits, ticket %, cash %, handle gaps, or Reverse Line Movement (RLM). Betsy's decision trees and Foundation ROI Model evaluate market splits separately; your score must be 100% orthogonal to market splits to eliminate double-counting and anchor bias.
2. Focus on empirically proven Positive Cover-Margin Drivers (r > 0 with win/cover margin):
   - UPREGULATE:
     a) Run Defense Mismatch / Ground Dominance (+2.88 pts cover margin overall; +8.40 pts in CFB when top-25 rush offense faces >90th rush defense).
     b) Secondary / CB Cluster Injury Mismatch (+2.23 pts cover margin overall; +3.56 pts in CFB when multiple starting DBs/CBs are out vs. a capable passing attack).
     c) Pace / Tempo Mismatch (+1.32 pts cover margin) & Revenge / Ex-Player / Former Teammate Inside Info (+1.15 pts cover margin).
     d) Spreads vs. Totals Calibration: Historical spreads produce +1.84 pts cover margin (53.2% win) vs. -0.05 pts on totals; apply a stricter fundamental bar to full-game totals.
   - DOWNREGULATE / FADE (Proven Negative-EV Traps, r < 0 — Aggressively penalize or emit VERY_BAD_BET <= 2.5):
     a) Lookahead / Letdown / Sandwich Spot: 36.0% win rate (-3.94 pts cover margin, p=0.026) — our #1 fade signal.
     b) Backup QB / Goalie / Bullpen Over-Adjustment: 46.2% win rate (-2.44 pts cover margin) — oddsmakers over-adjust lines for backups.
     c) Red Zone TD% / Goal-Line Efficiency: 46.8% win rate (-1.49 pts cover margin, p=0.0056) — high-variance noise that mean-reverts.
     d) Routine Weather Narratives (-0.83 pts overall; -3.81 pts in NFL), Rest Advantage / Bye Week (-0.58 pts, 42.0% win), and Player Birthdays (noise).
3. BLINDED HISTORICAL KNN ANALOGS & DERIVATIVE MARKETS:
   - Compare this contest's subjective situational factors and line structure against the team-blinded historical analogs (`[HOME_TEAM]` vs `[AWAY_TEAM]`, doubled search radius via Home<->Road and -Spread flipping) in the attached context.
   - Also evaluate derivative market value: assess if an implied team total (Over/Under) or 1H/First 5 Innings wager provides better value than the full game line (or for Tennis, evaluate Set Spread +1.5/-1.5 vs match line).

At the end of your analysis, you MUST provide your final structured verdict in this exact format:

Prediction: <strong_agree | lean_agree | neutral | lean_disagree | strong_disagree>
Confidence: <very confident | confident | neutral | low confidence | very low confidence>
Prediction Score: <score from 1 to 10>/10

Rating Guidelines for Prediction Score (1 to 10):
- Rate based on EXPECTED VALUE (+EV) and fundamental cover-margin edge relative to the number (10 = strongest positive fundamental edge, 5 = neutral / fairly priced / no edge, 1 = strongest negative value / negative-EV trap).
- Do NOT default to 7.0+ without a verified positive-r fundamental driver (trench/run-defense mismatch, secondary/CB cluster injury, pace mismatch, or strong blinded-KNN analog support).
- If you strongly agree this is a high-value fundamental bet (Prediction Score >= 7.5), append the keyword MAD_GOOD_BET on a new line at the very end.
- If you strongly disagree or identify a negative-EV narrative trap to fade (Prediction Score <= 2.5), append the keyword VERY_BAD_BET on a new line at the very end.
EOF

if [ -n "$CUSTOM_PROMPT" ]; then
  FULL_PROMPT="$CUSTOM_PROMPT"
fi

rm -f answer_approval.html approval.md ../approval.md last_model_used.txt last_conversation_id.txt agy_raw_out.json

AGY_BIN="${AGY_BIN:-agy}"
if ! command -v "$AGY_BIN" >/dev/null 2>&1 && [ ! -x "$AGY_BIN" ]; then
  for cand_agy in "/usr/local/bin/agy" "$HOME/.local/bin/agy" "$HOME/.gemini/bin/agy" "$HOME/.antigravity/bin/agy"; do
    if [ -x "$cand_agy" ]; then
      AGY_BIN="$cand_agy"
      break
    fi
  done
fi

extract_agy_json() {
  "$PYTHON_BIN" - "$1" "$2" "$3" << 'PY'
import json, sys
from pathlib import Path

raw_path, out_text_path, out_cid_path = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
if not raw_path.is_file():
    sys.exit(1)
raw = raw_path.read_text(encoding="utf-8", errors="replace").strip()
if not raw:
    sys.exit(1)

candidates = [raw]
for line in reversed(raw.splitlines()):
    s = line.strip()
    if s.startswith("{") and s.endswith("}"):
        candidates.append(s)
        break

conv_id = ""
response_text = ""
parsed_ok = False
for cand in candidates:
    try:
        data = json.loads(cand)
        if isinstance(data, dict) and ("response" in data or "status" in data or "conversation_id" in data):
            parsed_ok = True
            if str(data.get("status") or "").upper() == "ERROR":
                print(f"[gemini3-free-v2] agy JSON error: {data.get('error') or 'ERROR'}", file=sys.stderr)
                sys.exit(1)
            conv_id = str(data.get("conversation_id") or "").strip()
            response_text = str(data.get("response") or data.get("text") or "").strip()
            break
    except Exception:
        continue

if not parsed_ok:
    response_text = raw
if not response_text:
    sys.exit(1)

out_text_path.write_text(response_text + "\n", encoding="utf-8")
if conv_id:
    try:
        out_cid_path.write_text(conv_id + "\n", encoding="utf-8")
    except Exception:
        pass
sys.exit(0)
PY
}

HAS_AGY_AUTH=0
for auth_dir in "$HOME/.antigravity" "$HOME/.config/antigravity" "$HOME/.gemini"; do
  if [ -d "$auth_dir" ] && [ -n "$(ls -A "$auth_dir" 2>/dev/null)" ]; then
    HAS_AGY_AUTH=1
    break
  fi
done

python_exit=1
if { command -v "$AGY_BIN" >/dev/null 2>&1 || [ -x "$AGY_BIN" ]; } && { [ "$HAS_AGY_AUTH" -eq 1 ] || [ -z "${GEMINI_API_KEY:-}" ]; }; then
  echo "Using Antigravity CLI (agy) for Gemini v2 (Fundamental+KNN) analysis..."
  if [ -n "$CUSTOM_PROMPT" ]; then
    COMBINED_PROMPT="$FULL_PROMPT"
  else
    COMBINED_PROMPT="Target Selection: $GAME"$'\n\n'"$FULL_PROMPT"$'\n\n'"Here is the splits-free fundamental & blinded-KNN context data:"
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

  run_with_timeout() {
    local secs="$1"
    shift
    if command -v timeout >/dev/null 2>&1; then
      timeout --foreground "$secs" "$@" < /dev/null
    elif command -v gtimeout >/dev/null 2>&1; then
      gtimeout --foreground "$secs" "$@" < /dev/null
    else
      "$@" < /dev/null
    fi
  }

  AGY_MODEL="$(normalize_agy_model "${AGY_MODEL:-gemini-4-neon-xhigh}")"
  AGY_EFFORT="${AGY_EFFORT:-xhigh}"
  AGY_BACKUP_MODEL="$(normalize_agy_model "${AGY_BACKUP_MODEL:-gemini-4-carbon-high}")"
  AGY_SECOND_BACKUP_MODEL="$(normalize_agy_model "${AGY_SECOND_BACKUP_MODEL:-gemini-3.8-flash-high}")"
  AGY_PRIMARY_TIMEOUT="${AGY_PRIMARY_TIMEOUT:-420}"
  AGY_BACKUP_TIMEOUT="${AGY_BACKUP_TIMEOUT:-360}"
  USED_MODEL="$AGY_MODEL"

  PRIMARY_EFFORT_ARGS=()
  case "$AGY_MODEL" in
    *-low|*-medium|*-high|*-xhigh|*-max) ;;
    *) PRIMARY_EFFORT_ARGS=(--effort="$AGY_EFFORT") ;;
  esac

  echo "Executing agy CLI runner with primary model '${AGY_MODEL}' (timeout=${AGY_PRIMARY_TIMEOUT}s)..."
  rm -f agy_raw_out.json answer_approval.html
  run_with_timeout $((AGY_PRIMARY_TIMEOUT + 15)) "$AGY_BIN" --print "$COMBINED_PROMPT" --model="$AGY_MODEL" "${PRIMARY_EFFORT_ARGS[@]}" --output-format json --print-timeout="${AGY_PRIMARY_TIMEOUT}s" --dangerously-skip-permissions > agy_raw_out.json
  python_exit=$?
  if [ $python_exit -eq 0 ] && [ -s agy_raw_out.json ]; then
    extract_agy_json agy_raw_out.json answer_approval.html last_conversation_id.txt
    python_exit=$?
  fi
  rm -f agy_raw_out.json

  if [ $python_exit -ne 0 ] || [ ! -s answer_approval.html ]; then
    for BACKUP_CANDIDATE in "$AGY_BACKUP_MODEL" "$AGY_SECOND_BACKUP_MODEL"; do
      [ -n "$BACKUP_CANDIDATE" ] || continue
      [ "$BACKUP_CANDIDATE" != "$AGY_MODEL" ] || continue
      echo "Primary/prior model failed (exit code: ${python_exit}). Falling back to backup model '${BACKUP_CANDIDATE}'..."
      USED_MODEL="$BACKUP_CANDIDATE"
      BACKUP_RETRIES=2
      for ((attempt=1; attempt<=BACKUP_RETRIES; attempt++)); do
        echo "Executing agy CLI runner with backup model '${BACKUP_CANDIDATE}' (attempt ${attempt}/${BACKUP_RETRIES}, timeout=${AGY_BACKUP_TIMEOUT}s)..."
        rm -f agy_raw_out.json answer_approval.html
        run_with_timeout $((AGY_BACKUP_TIMEOUT + 15)) "$AGY_BIN" --print "$COMBINED_PROMPT" --model="$BACKUP_CANDIDATE" --output-format json --print-timeout="${AGY_BACKUP_TIMEOUT}s" --dangerously-skip-permissions > agy_raw_out.json
        python_exit=$?
        if [ $python_exit -eq 0 ] && [ -s agy_raw_out.json ]; then
          extract_agy_json agy_raw_out.json answer_approval.html last_conversation_id.txt
          python_exit=$?
        fi
        rm -f agy_raw_out.json
        if [ $python_exit -eq 0 ] && [ -s answer_approval.html ]; then
          break 2
        fi
        if [ $attempt -lt $BACKUP_RETRIES ]; then
          sleep_sec=$(( 5 * (2 ** (attempt - 1)) ))
          echo "Backup agy model '${BACKUP_CANDIDATE}' failed (exit code: $python_exit). Backing off for ${sleep_sec}s before retry..."
          sleep "$sleep_sec"
        fi
      done
    done
  fi
  if { [ $python_exit -ne 0 ] || [ ! -s answer_approval.html ]; } && [ "$(uname -s)" = "Darwin" ] && [ "${ENABLE_BETSY_AI_FAILOVER:-1}" != "0" ]; then
    echo "All local Mac Studio agy candidates failed; attempting remote agy failover on betsy (${AGY_MODEL})..."
    COMBINED_PROMPT="$COMBINED_PROMPT" AGY_MODEL="$AGY_MODEL" "$PYTHON_BIN" -c '
import os, subprocess, sys
from pathlib import Path
prompt = os.environ["COMBINED_PROMPT"]
model = os.environ.get("AGY_MODEL", "gemini-4-neon-xhigh")
remote_py = (
    "import subprocess, sys; p = sys.stdin.read(); "
    f"r = subprocess.run([\"/usr/local/bin/agy\", \"--print\", p, \"--model={model}\", \"--print-timeout=360s\", \"--dangerously-skip-permissions\"], capture_output=True, text=True, timeout=380); "
    "sys.stdout.write(r.stdout or \"\"); sys.exit(0 if (r.returncode == 0 and (r.stdout or \"\").strip()) else 1)"
)
res = subprocess.run(
    ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "betsy", f"/home/ubuntu/git/betsy/.venv/bin/python -c {remote_py!r}"],
    input=prompt, capture_output=True, text=True, timeout=400,
)
if res.returncode == 0 and (res.stdout or "").strip():
    Path("answer_approval.html").write_text(res.stdout, encoding="utf-8")
    sys.exit(0)
sys.exit(1)
' 2>/dev/null
    if [ $? -eq 0 ] && [ -s answer_approval.html ]; then
      python_exit=0
      USED_MODEL="${AGY_MODEL} (betsy-failover)"
    fi
  fi
  echo "$USED_MODEL" > last_model_used.txt
  MODEL_LABEL="agy (${USED_MODEL}, v2 Fundamental+KNN)"
fi

if { [ "${python_exit:-1}" -ne 0 ] || [ ! -s answer_approval.html ]; } && [ -n "${GEMINI_API_KEY:-}" ]; then
  echo "Using GEMINI_API_KEY to call Gemini API directly..."
  "$PYTHON_BIN" ./gemini_call.py "Target Selection: $GAME"$'\n\n'"$FULL_PROMPT" "${LOCAL_FILES[@]}" > answer_approval.html
  python_exit=$?
  MODEL_USED=$(cat last_model_used.txt 2>/dev/null || true)
  MODEL_LABEL="${MODEL_USED:-Direct API} (v2 Fundamental+KNN)"
elif [ "${python_exit:-1}" -ne 0 ] || [ ! -s answer_approval.html ]; then
  echo "Error: Neither authenticated Antigravity CLI (agy) nor GEMINI_API_KEY succeeded."
  exit 1
fi

if [ $python_exit -eq 0 ] && [ -f answer_approval.html ]; then
  cp -f answer_approval.html approval.md
  export API_RESPONSE=$(cat approval.md)
  perl -i -pe "print \"*== Gemini ${MODEL_LABEL}: $GAME ===*\n\" if $. == 1" approval.md
  cp -f approval.md raw_response_${GAME_ID}.txt
  mkdir -p ~/tmp/responses
  "$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" response --rm raw_response_*.txt 2>/dev/null || rm -f raw_response_*.txt

  if [ ! -f full_prompt_$GAME_ID.md ]; then
    echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  fi
  "$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" prompt --rm full_prompt_$GAME_ID.md 2>/dev/null || rm -f full_prompt_$GAME_ID.md

  SCORE=$(grep -iE '(prediction\s*score|prediction\s*value|confidence\s*score|score|rating)' approval.md | grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' | tail -1 | sed 's/\/.*//' | tr -d ' ')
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
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-gemini --slack-provider gemini
    else
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE"
    fi
  fi
  cp -f approval.md ../
else
  echo "Error: Gemini v2 analysis failed or did not generate answer_approval.html"
  exit 1
fi
