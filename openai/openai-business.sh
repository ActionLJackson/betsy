#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"


GAME=$1
GAME_ID=$2
MESSAGE_ID=$3
SPORT_MD=${4:-"MAJOR.md"}
PIKKIT_FILE=${5:-}

# Build local file paths instead of GCS URIs.
LOCAL_SPLITS_DIR="../todays_splits"
LOCAL_FILES=()

if [ -n "$SPORT_MD" ] && [ "$SPORT_MD" != "MAJOR.md" ] && [ -f "${LOCAL_SPLITS_DIR}/${SPORT_MD}" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${SPORT_MD}")
elif [ -f "${SPORT_MD}" ]; then
  LOCAL_FILES+=("${SPORT_MD}")
else
  # Find or generate single-game snapshot context file for GAME_ID
  SNAPSHOT_FILE=$(ls -t ${LOCAL_SPLITS_DIR}/analysis_snapshot_*${GAME_ID}*.md ${LOCAL_SPLITS_DIR}/game_splits_*${GAME_ID}*.md 2>/dev/null | head -n 1)
  if [ -n "$SNAPSHOT_FILE" ] && [ -f "$SNAPSHOT_FILE" ]; then
    LOCAL_FILES+=("$SNAPSHOT_FILE")
  else
    # Generate database single-game context on the fly
    "$PYTHON_BIN" -c "
import psycopg2, os
from splits_helper import generate_game_splits_context
try:
    conn = psycopg2.connect('dbname=sports user=postgres host=localhost port=5432')
    conn.autocommit = True
    fn = generate_game_splits_context(conn.cursor(), '${GAME_ID}', '', '', '${GAME}', context_id='${GAME_ID}', write_missing_context=True)
    if fn:
        print(fn)
except Exception as e:
    pass
" > tmp_ctx_${GAME_ID}.txt 2>/dev/null
    GEN_FN=$(cat tmp_ctx_${GAME_ID}.txt 2>/dev/null | tr -d ' \n\r')
    rm -f tmp_ctx_${GAME_ID}.txt
    if [ -n "$GEN_FN" ] && [ -f "${LOCAL_SPLITS_DIR}/${GEN_FN}" ]; then
      LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${GEN_FN}")
    fi
  fi
fi

FULL_PROMPT="$GAME : Combine the betting split data attached (if its a side or total play). Also evaluate derivative market value: check if an implied team total (Over/Under) or 1H/First 5 Innings wager provides better value than the full game line (or for Tennis, evaluate Set Spread +1.5/-1.5 vs match line). For player props, you can search projections at https://data.vsin.com/projections/?sport=mlb and https://data.vsin.com/projections/?sport=nba or DFS projections at dailyfantasyfuel.com.\n\nDo NOT run shell commands or search the local disk. Immediately analyze the matchup using the provided data.\n\nAt the end of your analysis, state your overall stance (e.g. 'Prediction: strong_agree' or 'Prediction: lean_agree') and rank your confidence on a 0-10 scale formatted as 'Confidence: X/10' (e.g. 'Confidence: 8.5/10'). If you strongly agree the play is valuable (confidence >= 7.5), emit MAD_GOOD_BET at the end. If you strongly disagree (confidence <= 2.5), emit VERY_BAD_BET."
if [ -n "$CUSTOM_PROMPT" ]; then
  FULL_PROMPT="$CUSTOM_PROMPT"
fi
rm -f answer_approval.html approval.md ../approval.md

# Find the local Codex CLI. The app bundle path changed from Codex.app to
# ChatGPT.app on this machine, so prefer PATH and keep bundle fallbacks.
CODEX_BIN="${CODEX_BIN:-codex}"
if ! command -v "$CODEX_BIN" >/dev/null 2>&1; then
  for cand_bin in \
    "$HOME/.local/bin/codex" \
    "/usr/local/bin/codex" \
    "/usr/bin/codex" \
    "/opt/homebrew/bin/codex" \
    "/Applications/ChatGPT.app/Contents/Resources/codex" \
    "/Applications/Codex.app/Contents/Resources/codex"; do
    if [ -x "$cand_bin" ]; then
      CODEX_BIN="$cand_bin"
      break
    fi
  done
fi

HAS_LOCAL_CODEX=0
if command -v "$CODEX_BIN" >/dev/null 2>&1 || [ -x "$CODEX_BIN" ]; then
  HAS_LOCAL_CODEX=1
else
  echo "Warning: local codex CLI not found; falling back to API / agy backup."
fi
HAS_CODEX_AUTH=0
if [ -s "$HOME/.codex/auth.json" ] || [ -z "${OPENAI_API_KEY:-}" ]; then
  HAS_CODEX_AUTH=1
fi

# Combine prompt and files into a single prompt for codex
if [ -n "$CUSTOM_PROMPT" ]; then
  COMBINED_PROMPT="$FULL_PROMPT"
else
  COMBINED_PROMPT="$FULL_PROMPT"$'\n\n'"Here is the context data:"
  for f in "${LOCAL_FILES[@]}"; do
    if [ -f "$f" ]; then
      COMBINED_PROMPT="$COMBINED_PROMPT"$'\n\n'"--- $(basename "$f") ---"$'\n'"$(cat "$f")"
    fi
  done
fi

# Normalize model names / aliases to official Codex slugs
normalize_model_slug() {
  local raw="$1"
  local cleaned
  cleaned=$(echo "$raw" | tr '[:upper:]' '[:lower:]' | tr -s ' ' '-' | tr -d '"' | tr -d "'")
  case "$cleaned" in
    *astra*|*6.0*|*gpt-6*|*6-1*|*6.1*) echo "gpt-6-astra" ;;
    *sol*|*5.6-sol*) echo "gpt-5.6-sol" ;;
    *luna*|*5.6-luna*) echo "gpt-5.6-luna" ;;
    *terra*|*5.6-terra*) echo "gpt-5.6-terra" ;;
    *) echo "$raw" ;;
  esac
}

# Use the exact lowercase slugs exposed by the local Codex model catalog.
DEFAULT_MODEL_CANDIDATES="gpt-6-1-astra,gpt-6-astra,gpt-5.6-sol,gpt-5.6-luna"

# Normalize reasoning effort to valid OpenAI Codex enum values
case "${OPENAI_REASONING_EFFORT:-high}" in
  h|hi|high) REASONING_EFFORT="high" ;;
  m|med|medium) REASONING_EFFORT="medium" ;;
  l|low) REASONING_EFFORT="low" ;;
  min|minimal) REASONING_EFFORT="minimal" ;;
  xh|xhigh) REASONING_EFFORT="xhigh" ;;
  max) REASONING_EFFORT="max" ;;
  none|off|disabled) REASONING_EFFORT="none" ;;
  *) REASONING_EFFORT="high" ;;
esac

WEB_SEARCH_MODE="${OPENAI_WEB_SEARCH:-disabled}"
SEARCH_FLAG=""
if [ "${OPENAI_ENABLE_SEARCH:-0}" = "1" ]; then
  SEARCH_FLAG="--search"
  WEB_SEARCH_MODE="live"
fi

if [ -n "${OPENAI_MODEL_CANDIDATES:-}" ]; then
  MODEL_LIST="$OPENAI_MODEL_CANDIDATES"
elif [ -n "${OPENAI_MODEL:-}" ]; then
  RESOLVED_MODEL=$(normalize_model_slug "$OPENAI_MODEL")
  MODEL_LIST="$RESOLVED_MODEL,$DEFAULT_MODEL_CANDIDATES"
else
  MODEL_LIST="$DEFAULT_MODEL_CANDIDATES"
fi

IFS=',' read -r -a MODEL_CANDIDATES <<< "$MODEL_LIST"
MODEL_USED=""
if [ "$HAS_LOCAL_CODEX" -eq 1 ] && [ "$HAS_CODEX_AUTH" -eq 1 ]; then
for RAW_MODEL in "${MODEL_CANDIDATES[@]}"; do
  MODEL="${RAW_MODEL#"${RAW_MODEL%%[![:space:]]*}"}"
  MODEL="${MODEL%"${MODEL##*[![:space:]]}"}"
  MODEL=$(normalize_model_slug "$MODEL")
  [ -n "$MODEL" ] || continue

  echo "Trying OpenAI Codex model: $MODEL (reasoning: $REASONING_EFFORT, web_search: $WEB_SEARCH_MODE)"
  rm -f answer_approval.html tmp_codex_err.txt
  if echo "$COMBINED_PROMPT" | "$CODEX_BIN" $SEARCH_FLAG exec -m "$MODEL" -c "model_reasoning_effort=$REASONING_EFFORT" -c "web_search=\"$WEB_SEARCH_MODE\"" --ephemeral --dangerously-bypass-approvals-and-sandbox -o answer_approval.html 2> tmp_codex_err.txt; then
    if [ -s answer_approval.html ]; then
      MODEL_USED="$MODEL"
      rm -f tmp_codex_err.txt
      "$PYTHON_BIN" "${SCRIPT_DIR}/codex_accounts.py" mark-working >/dev/null 2>&1 || true
      break
    fi
  fi
  CODEX_ERR=$(cat tmp_codex_err.txt 2>/dev/null)
  rm -f tmp_codex_err.txt
  if [ -n "$CODEX_ERR" ]; then
    echo "Codex error: $CODEX_ERR"
    if "$PYTHON_BIN" "${SCRIPT_DIR}/codex_accounts.py" handle-429 --error "$CODEX_ERR" --model "$MODEL"; then
      echo "Rotated Codex account; retrying $MODEL..."
      rm -f answer_approval.html
      if echo "$COMBINED_PROMPT" | "$CODEX_BIN" $SEARCH_FLAG exec -m "$MODEL" -c "model_reasoning_effort=$REASONING_EFFORT" -c "web_search=\"$WEB_SEARCH_MODE\"" --ephemeral --dangerously-bypass-approvals-and-sandbox -o answer_approval.html; then
        if [ -s answer_approval.html ]; then
          MODEL_USED="$MODEL"
          "$PYTHON_BIN" "${SCRIPT_DIR}/codex_accounts.py" mark-working >/dev/null 2>&1 || true
          break
        fi
      fi
    else
      echo "No alternate Codex account available; skipping remaining Codex models."
      CODEX_CREDITS_EMPTY=1
      break
    fi
  fi
  echo "Model $MODEL failed; trying the next candidate."
done
fi

if { [ -z "$MODEL_USED" ] || [ ! -s answer_approval.html ]; } && [ "$(uname -s)" = "Darwin" ] && [ "${ENABLE_BETSY_AI_FAILOVER:-1}" != "0" ]; then
  echo "Local OpenAI Codex unavailable/failed; attempting remote failover to betsy Codex..."
  rm -f answer_approval.html
  COMBINED_PROMPT="$COMBINED_PROMPT" REASONING_EFFORT="$REASONING_EFFORT" WEB_SEARCH_MODE="$WEB_SEARCH_MODE" "$PYTHON_BIN" -c '
import os, subprocess, sys
from pathlib import Path
prompt = os.environ["COMBINED_PROMPT"]
effort = os.environ.get("REASONING_EFFORT", "high")
ws = os.environ.get("WEB_SEARCH_MODE", "disabled")
remote_py = (
    "import subprocess, sys, tempfile, pathlib; "
    "p = sys.stdin.read(); "
    "out = tempfile.NamedTemporaryFile(delete=False, suffix=\".md\"); out.close(); "
    f"r = subprocess.run([\"/usr/bin/codex\", \"exec\", \"-m\", \"gpt-6-astra\", \"-c\", \"model_reasoning_effort={effort}\", \"-c\", \"web_search=\\\"{ws}\\\"\", \"--ephemeral\", \"--dangerously-bypass-approvals-and-sandbox\", \"-o\", out.name], input=p, text=True, stderr=subprocess.DEVNULL, timeout=300); "
    "txt = pathlib.Path(out.name).read_text(encoding=\"utf-8\", errors=\"replace\") if pathlib.Path(out.name).exists() else \"\"; "
    "pathlib.Path(out.name).unlink(missing_ok=True); "
    "sys.stdout.write(txt); sys.exit(0 if (r.returncode == 0 and txt.strip()) else 1)"
)
res = subprocess.run(
    ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "betsy", f"/home/ubuntu/git/betsy/.venv/bin/python -c {remote_py!r}"],
    input=prompt, capture_output=True, text=True, timeout=320,
)
if res.returncode == 0 and (res.stdout or "").strip():
    Path("answer_approval.html").write_text(res.stdout, encoding="utf-8")
    sys.exit(0)
sys.exit(1)
' 2>/dev/null && [ -s answer_approval.html ] && MODEL_USED="gpt-6-astra (betsy-failover)"
fi

if [ -z "$MODEL_USED" ] || [ ! -s answer_approval.html ]; then
  REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
  AGY_BIN="${AGY_BIN:-agy}"
  if ! command -v "$AGY_BIN" >/dev/null 2>&1 && [ -x "$HOME/.local/bin/agy" ]; then
    AGY_BIN="$HOME/.local/bin/agy"
  fi
  HAS_AGY_AUTH=0
  for auth_dir in "$HOME/.antigravity" "$HOME/.config/antigravity" "$HOME/.gemini"; do
    if [ -d "$auth_dir" ] && [ -n "$(ls -A "$auth_dir" 2>/dev/null)" ]; then
      HAS_AGY_AUTH=1
      break
    fi
  done
  OPENAI_BACKUP_MODEL="${OPENAI_BACKUP_MODEL:-gemini-4-carbon-high}"
  case "$OPENAI_BACKUP_MODEL" in
    gemini-argon-4*|gemini-4-argon*) OPENAI_BACKUP_MODEL="gemini-4-carbon-high" ;;
  esac
  if { command -v "$AGY_BIN" >/dev/null 2>&1 || [ -x "$AGY_BIN" ]; } && { [ "$HAS_AGY_AUTH" -eq 1 ] || [ -z "${OPENAI_API_KEY:-}" ]; }; then
    echo "All OpenAI Codex candidates failed; falling back to agy backup '${OPENAI_BACKUP_MODEL}'..."
    rm -f answer_approval.html
    AGY_BIN="$AGY_BIN" OPENAI_BACKUP_MODEL="$OPENAI_BACKUP_MODEL" COMBINED_PROMPT="$COMBINED_PROMPT" REPO_DIR="$REPO_DIR" "$PYTHON_BIN" -c '
import fcntl, os, subprocess, sys
from pathlib import Path
lock_path = Path(os.environ["REPO_DIR"]) / ".agy_cli.lock"
lock_path.parent.mkdir(parents=True, exist_ok=True)
with lock_path.open("a+", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    try:
        res = subprocess.run(
            [
                os.environ["AGY_BIN"],
                "--print",
                os.environ["COMBINED_PROMPT"],
                "--model=" + os.environ["OPENAI_BACKUP_MODEL"],
                "--print-timeout=5m0s",
                "--dangerously-skip-permissions",
            ],
            capture_output=True,
            text=True,
            timeout=315,
        )
        if res.returncode == 0 and (res.stdout or "").strip():
            Path("answer_approval.html").write_text(res.stdout, encoding="utf-8")
            sys.exit(0)
        sys.exit(res.returncode or 1)
    finally:
        fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
' && [ -s answer_approval.html ] && MODEL_USED="Backup: ${OPENAI_BACKUP_MODEL}"
  fi
fi

if { [ -z "$MODEL_USED" ] || [ ! -s answer_approval.html ]; } && [ -n "${OPENAI_API_KEY:-}" ]; then
  echo "Using OPENAI_API_KEY direct REST API fallback..."
  rm -f answer_approval.html tmp_openai_api_model.txt
  COMBINED_PROMPT="$COMBINED_PROMPT" "$PYTHON_BIN" -c '
import os, sys, requests
from pathlib import Path

api_key = os.environ.get("OPENAI_API_KEY", "").strip()
prompt = os.environ.get("COMBINED_PROMPT", "")
if not api_key or not prompt:
    sys.exit(1)

raw_models = [os.environ.get("OPENAI_API_MODEL", "").strip(), "gpt-4.1", "gpt-4o", "gpt-4o-mini"]
models = []
for m in raw_models:
    if m and m not in models:
        models.append(m)

headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
for model in models:
    try:
        resp = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers=headers,
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
            },
            timeout=120,
        )
        if resp.status_code != 200:
            print(f"[openai-api] {model} HTTP {resp.status_code}: {resp.text[:250]}", file=sys.stderr)
            continue
        data = resp.json()
        txt = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        if txt.strip():
            Path("answer_approval.html").write_text(txt.strip() + "\n", encoding="utf-8")
            Path("tmp_openai_api_model.txt").write_text(model, encoding="utf-8")
            sys.exit(0)
    except Exception as exc:
        print(f"[openai-api] {model} error: {exc}", file=sys.stderr)
sys.exit(1)
' && [ -s answer_approval.html ] && MODEL_USED="API ($(cat tmp_openai_api_model.txt 2>/dev/null || echo gpt-4.1))"
  rm -f tmp_openai_api_model.txt
fi

if [ -n "$MODEL_USED" ] && [ -s answer_approval.html ]; then
  cp -f answer_approval.html approval.md
  export API_RESPONSE=$(cat approval.md)
  perl -i -pe "print \"*== OpenAI Codex $MODEL_USED: $GAME ===*\n\" if $. == 1" approval.md
  cp -f approval.md raw_response_${GAME_ID}.openai.txt
  "$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" response --rm raw_response_*.txt 2>/dev/null || rm -f raw_response_*.txt

  if [ ! -f full_prompt_$GAME_ID.md ]; then
    echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  fi
  "$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" prompt --rm full_prompt_$GAME_ID.md 2>/dev/null || rm -f full_prompt_$GAME_ID.md

  SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' approval.md | head -1 | sed 's/\/.*//' | tr -d ' ')
  if [ -z "$SCORE" ]; then
      if grep -q "MAD_GOOD_BET" approval.md; then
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
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-openai --slack-provider openai
    else
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE"
    fi
  fi
  cp -f approval.md ../
else
  echo "Error: all OpenAI Codex model candidates failed or did not generate answer_approval.html"
  exit 1
fi
