#!/usr/bin/env bash
# betsy_venv_python.sh
# Sourceable helper to ensure shell scripts always invoke git/betsy/.venv/bin/python
# and prepend git/betsy/.venv/bin to PATH so child scripts (#!/usr/bin/env python3)
# also execute inside the Betsy virtual environment.

_BETSY_HELPER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_BETSY_REPO_CAND="${REPO_DIR:-$_BETSY_HELPER_DIR}"

_resolve_betsy_python() {
    local cand
    for cand in \
        "${_BETSY_REPO_CAND}/.venv/bin/python" \
        "${_BETSY_REPO_CAND}/.venv/bin/python3" \
        "${_BETSY_HELPER_DIR}/.venv/bin/python" \
        "${_BETSY_HELPER_DIR}/.venv/bin/python3" \
        "${HOME}/git/betsy/.venv/bin/python" \
        "/home/ubuntu/git/betsy/.venv/bin/python" \
        "/Users/joe/git/betsy/.venv/bin/python"
    do
        if [ -x "$cand" ]; then
            printf '%s' "$cand"
            return 0
        fi
    done
    if [ -n "${PYTHON_BIN:-}" ] && [ -x "${PYTHON_BIN}" ]; then
        printf '%s' "${PYTHON_BIN}"
        return 0
    fi
    command -v python3 2>/dev/null || printf 'python3'
}

PYTHON_BIN="$(_resolve_betsy_python)"
export PYTHON_BIN

if [ -x "$PYTHON_BIN" ]; then
    _BETSY_PY_DIR="$(cd "$(dirname "$PYTHON_BIN")" && pwd)"
    case ":${PATH}:" in
        *":${_BETSY_PY_DIR}:"*) ;;
        *) export PATH="${_BETSY_PY_DIR}:${PATH}" ;;
    esac
    _BETSY_VENV_ROOT="$(cd "${_BETSY_PY_DIR}/.." && pwd)"
    if [ "$(basename "$_BETSY_VENV_ROOT")" = ".venv" ]; then
        export VIRTUAL_ENV="$_BETSY_VENV_ROOT"
    fi
fi
