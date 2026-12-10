#!/usr/bin/env python3
"""
playwright_mcp_driver.py

Selenium-compatible WebDriver adapter backed by the Playwright MCP server
(default: http://127.0.0.1:8932/mcp).

Allows all Betsy VSiN scrapers (update_dk_circa_browser.py, bootstrap_dk_circa_tabs.py,
vsin_captcha_guard.py, vsin_chrome_manager.py, etc.) to control the shared WallSt
Chrome session over Playwright MCP without Chrome remote debugging (--remote-debugging-port=9222)
or chromedriver version mismatches.
"""

import fcntl
import json
import os
import pickle
import random
import re
import socket
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

import requests

REPO_DIR = Path(__file__).resolve().parent
COOKIE_PKL_PATH = REPO_DIR / "vsin_cookies.pkl"
COOKIE_JSON_PATH = REPO_DIR / "vsin_cookies.json"
SESSION_CACHE_PATH = Path("/tmp/betsy_playwright_mcp_sessions.json")
SESSION_LOCK_PATH = Path("/tmp/betsy_playwright_mcp_sessions.lock")


def _load_cached_session_id(url: str) -> str | None:
    if not SESSION_CACHE_PATH.is_file():
        return None
    try:
        data = json.loads(SESSION_CACHE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            val = data.get(url)
            return str(val) if val else None
    except Exception:
        pass
    return None


def _save_cached_session_id(url: str, sid: str) -> None:
    try:
        with open(SESSION_LOCK_PATH, "w") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            data: dict[str, str] = {}
            if SESSION_CACHE_PATH.is_file():
                try:
                    loaded = json.loads(SESSION_CACHE_PATH.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        data = {str(k): str(v) for k, v in loaded.items() if v}
                except Exception:
                    data = {}
            data[url] = sid
            tmp = SESSION_CACHE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(SESSION_CACHE_PATH)
    except Exception:
        pass


def _clear_cached_session_id(url: str) -> None:
    try:
        with open(SESSION_LOCK_PATH, "w") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            if not SESSION_CACHE_PATH.is_file():
                return
            loaded = json.loads(SESSION_CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and url in loaded:
                loaded.pop(url, None)
                tmp = SESSION_CACHE_PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps(loaded, indent=2), encoding="utf-8")
                tmp.replace(SESSION_CACHE_PATH)
    except Exception:
        pass

VSIN_PRIMARY_PORT = int(os.environ.get("PLAYWRIGHT_VSIN_PRIMARY_PORT", "8932"))
VSIN_WORKER_PORT = int(os.environ.get("PLAYWRIGHT_VSIN_WORKER_PORT", "8935"))
VSIN_POOL_PORTS: tuple[int, ...] = (VSIN_PRIMARY_PORT, VSIN_WORKER_PORT)

HEADLESS_SICSCORE_PORT = int(os.environ.get("PLAYWRIGHT_HEADLESS_PORT", "8931"))
HEADLESS_RXFORUM_PORT = int(os.environ.get("PLAYWRIGHT_HEADLESS_RX_PORT", "8936"))
HEADLESS_GENERAL_PORT = int(os.environ.get("PLAYWRIGHT_HEADLESS_GEN_PORT", "8937"))
HEADLESS_POOL_PORTS: tuple[int, ...] = (
    HEADLESS_SICSCORE_PORT,
    HEADLESS_RXFORUM_PORT,
    HEADLESS_GENERAL_PORT,
)



def get_configured_playwright_port(default: int = 8932) -> int:
    """
    Reads PLAYWRIGHT_PORT (or PLAYWRIGHT_MCP_PORT) dynamically from environment
    or from .env.local / .env in REPO_DIR.
    """
    for env_k in ("PLAYWRIGHT_PORT", "PLAYWRIGHT_MCP_PORT"):
        val = os.environ.get(env_k, "").strip()
        if val.isdigit():
            return int(val)
    for fname in (".env.local", ".env"):
        fpath = REPO_DIR / fname
        if fpath.is_file():
            try:
                for line in fpath.read_text(encoding="utf-8", errors="ignore").splitlines():
                    m = re.match(r"^\s*(?:export\s+)?(?:PLAYWRIGHT_PORT|PLAYWRIGHT_MCP_PORT)\s*=\s*['\"]?(\d+)['\"]?\s*$", line)
                    if m:
                        return int(m.group(1))
            except Exception:
                pass
    return int(default)


DEFAULT_MCP_HOST = os.environ.get("PLAYWRIGHT_MCP_HOST", "127.0.0.1")
DEFAULT_MCP_PORT = get_configured_playwright_port(8933)
DEFAULT_HEADLESS_MCP_PORT = int(os.environ.get("PLAYWRIGHT_HEADLESS_MCP_PORT", "8931"))
DEFAULT_MCP_URL = os.environ.get("PLAYWRIGHT_MCP_URL", f"http://{DEFAULT_MCP_HOST}:{DEFAULT_MCP_PORT}/mcp")


def resolve_mcp_url(host: str = DEFAULT_MCP_HOST, port: int | None = None, mcp_url: str | None = None) -> str:
    """
    Resolves the Playwright MCP URL using PLAYWRIGHT_PORT / PLAYWRIGHT_MCP_PORT from .env/.env.local.
    Automatically maps legacy port 9222 callers to the configured Playwright MCP port (default 8933 / 8934).
    """
    if mcp_url:
        return mcp_url
    env_url = os.environ.get("PLAYWRIGHT_MCP_URL")
    if env_url:
        return env_url
    eff_host = host or DEFAULT_MCP_HOST
    cfg_port = get_configured_playwright_port(8933)
    if port is None or int(port) == 9222:
        eff_port = cfg_port
    else:
        eff_port = int(port)
    return f"http://{eff_host}:{eff_port}/mcp"


class _ElementProxy:
    """Lightweight Selenium WebElement proxy returned by PlaywrightMCPDriver.find_elements."""

    def __init__(self, data: dict[str, Any], driver: "PlaywrightMCPDriver | None" = None, selector: str = "", index: int = 0):
        self._data = data or {}
        self._driver = driver
        self._selector = selector
        self._index = index
        self.text: str = str(self._data.get("text") or "")
        self.tag_name: str = str(self._data.get("tag_name") or "").lower()
        self._attrs: dict[str, str] = dict(self._data.get("attrs") or {})
        self._displayed: bool = bool(self._data.get("displayed", True))

    def get_attribute(self, name: str) -> str | None:
        if name == "value" and self._driver and self._selector:
            try:
                val = self._driver._run_playwright_js(
                    """
                    const loc = target.locator(arg.selector).nth(arg.index);
                    return await loc.inputValue().catch(async () => await loc.getAttribute('value'));
                    """,
                    arg={"selector": self._selector, "index": self._index},
                )
                if val is not None:
                    return str(val)
            except Exception:
                pass
        return self._attrs.get(name) or self._attrs.get(name.lower())

    def is_displayed(self) -> bool:
        return self._displayed

    def click(self) -> None:
        if not self._driver or not self._selector:
            return
        self._driver._run_playwright_js(
            """
            const loc = target.locator(arg.selector).nth(arg.index);
            await loc.click({ timeout: 10000 });
            return true;
            """,
            arg={"selector": self._selector, "index": self._index},
        )

    def clear(self) -> None:
        if not self._driver or not self._selector:
            return
        self._driver._run_playwright_js(
            """
            const loc = target.locator(arg.selector).nth(arg.index);
            await loc.fill('');
            return true;
            """,
            arg={"selector": self._selector, "index": self._index},
        )
        self._attrs["value"] = ""

    def send_keys(self, *values: Any) -> None:
        if not self._driver or not self._selector:
            return
        combined = "".join(str(v) for v in values)
        # Support Selenium Keys.ENTER / '\ue007' / '\ue006'
        press_enter = "\ue007" in combined or "\ue006" in combined
        clean_text = combined.replace("\ue007", "").replace("\ue006", "")
        self._driver._run_playwright_js(
            """
            const loc = target.locator(arg.selector).nth(arg.index);
            if (arg.text) {
              await loc.fill(arg.text);
            }
            if (arg.pressEnter) {
              await loc.press('Enter');
            }
            return true;
            """,
            arg={"selector": self._selector, "index": self._index, "text": clean_text, "pressEnter": press_enter},
        )
        if clean_text:
            self._attrs["value"] = clean_text


class _SwitchToAdapter:
    """Emulates Selenium's `driver.switch_to` interface on PlaywrightMCPDriver."""

    def __init__(self, driver: "PlaywrightMCPDriver"):
        self._driver = driver

    def window(self, handle: str) -> None:
        self._driver._switch_to_window(handle)

    def new_window(self, type_hint: str = "tab") -> str:
        return self._driver._open_new_tab()


class PlaywrightMCPDriver:
    """
    Drop-in replacement for Selenium `webdriver.Chrome` that executes all browser
    and tab operations via the Playwright MCP server (`browser_run_code_unsafe`).
    """

    def __init__(
        self,
        mcp_url: str | None = None,
        host: str = DEFAULT_MCP_HOST,
        port: int = DEFAULT_MCP_PORT,
        timeout: float = 60.0,
        strict_port: bool = False,
        candidate_ports: list[int] | tuple[int, ...] | None = None,
    ):
        self.host = host or DEFAULT_MCP_HOST
        self.mcp_url = resolve_mcp_url(host=self.host, port=port, mcp_url=mcp_url)
        self.strict_port = bool(strict_port)
        if candidate_ports:
            self._candidate_urls = [f"http://{self.host}:{int(p)}/mcp" for p in candidate_ports]
            if self.mcp_url not in self._candidate_urls:
                self._candidate_urls.insert(0, self.mcp_url)
        else:
            self._candidate_urls = [self.mcp_url] if self.strict_port else build_candidate_mcp_urls(self.mcp_url)
        self.timeout = float(timeout)
        self.script_timeout = 20.0
        self._session = requests.Session()
        self._session_id: str | None = None
        # Scoped per-PID + jitter RPC sequence so concurrent clients can never collide on JSON-RPC IDs
        self._rpc_id = ((os.getpid() % 50000) * 1000) + random.randint(1, 500)
        self._current_handle: str | None = None
        self.switch_to = _SwitchToAdapter(self)
        self._ensure_session()
        self.select_wallst_profile_if_picker_shown()
        self.prune_blank_tabs()
        # Initialize handles and select first available tab
        handles = self.window_handles
        if handles and not self._current_handle:
            self._current_handle = handles[0]

    def select_wallst_profile_if_picker_shown(self) -> bool:
        """
        Checks if any open page in the browser context is on the Chrome profile picker
        ('chrome://profile-picker' / "Who's using Chrome?"). If so, automatically selects
        the WallSt profile ('WallSt' / 'wallstsports@gmail.com' / 'Default').
        """
        try:
            res = self._run_playwright_js(
                """
                let selectedAny = false;
                let detail = null;
                for (const p of pages) {
                  const u = (p.url() || '').toLowerCase();
                  if (u.includes('profile-picker')) {
                    const pickRes = await p.evaluate(() => {
                      const collectProfileCards = (root) => {
                        const found = [];
                        if (!root) return found;
                        const cards = root.querySelectorAll ? Array.from(root.querySelectorAll('profile-card')) : [];
                        found.push(...cards);
                        const all = root.querySelectorAll ? Array.from(root.querySelectorAll('*')) : [];
                        for (const el of all) {
                          if (el.shadowRoot) {
                            found.push(...collectProfileCards(el.shadowRoot));
                          }
                        }
                        return found;
                      };
                      const cards = collectProfileCards(document);
                      let chosenCard = null;
                      for (const card of cards) {
                        const ps = card.profileState || {};
                        const srText = (card.shadowRoot && card.shadowRoot.textContent) || card.textContent || '';
                        const blob = [ps.localProfileName, ps.gaiaName, ps.userName, ps.profilePath, srText].filter(Boolean).join(' ').toLowerCase();
                        if (blob.includes('pickalerts') || blob.includes('pick alerts')) {
                          chosenCard = card;
                          break;
                        }
                      }
                      if (!chosenCard) {
                        for (const card of cards) {
                          const ps = card.profileState || {};
                          const srText = (card.shadowRoot && card.shadowRoot.textContent) || card.textContent || '';
                          const blob = [ps.localProfileName, ps.gaiaName, ps.userName, ps.profilePath, srText].filter(Boolean).join(' ').toLowerCase();
                          if (blob.includes('wallst')) {
                            chosenCard = card;
                            break;
                          }
                        }
                      }
                      if (!chosenCard && cards.length > 0) {
                        chosenCard = cards.find(c => {
                          const pp = (c.profileState && c.profileState.profilePath) || '';
                          return pp.endsWith('/Default') || pp.endsWith('\\\\Default');
                        }) || cards[0];
                      }
                      if (chosenCard) {
                        const ps = chosenCard.profileState || {};
                        if (ps.profilePath && typeof chrome !== 'undefined' && typeof chrome.send === 'function') {
                          try { chrome.send('launchSelectedProfile', [ps.profilePath]); } catch (e) {}
                        }
                        const btn = (chosenCard.shadowRoot && chosenCard.shadowRoot.querySelector('#profileCardButton, cr-button, button')) || chosenCard;
                        try { btn.click(); } catch (e) {}
                        return { selected: true, profileName: ps.localProfileName || ps.gaiaName || 'WallSt', profilePath: ps.profilePath || null };
                      }
                      return { selected: false, reason: 'no_profile_cards_found' };
                    }).catch(err => ({ selected: false, error: String(err) }));
                    if (pickRes && pickRes.selected) {
                      selectedAny = true;
                      detail = pickRes;
                    }
                  }
                }
                return { selected: selectedAny, detail: detail };
                """
            )
            if isinstance(res, dict) and res.get("selected"):
                print(f"👤 [playwright-mcp] Profile picker detected — selected WallSt profile: {res.get('detail')}", flush=True)
                time.sleep(1.5)
                return True
        except Exception:
            pass
        return False

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    def _headers(self) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            h["mcp-session-id"] = self._session_id
        return h

    def _post_mcp_jsonrpc(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        wall_timeout: float,
        expect_response: bool = True,
    ) -> tuple[dict[str, Any], dict[str, str], int]:
        """
        Posts a JSON-RPC message to the StreamableHTTP MCP endpoint using streaming reads
        with a strict wall-clock deadline so SSE keep-alive pings can NEVER block forever.
        """
        deadline = time.monotonic() + max(2.0, float(wall_timeout))
        connect_to = min(8.0, max(2.0, float(wall_timeout)))
        read_slice = min(12.0, max(2.0, float(wall_timeout)))
        expected_id = payload.get("id")

        resp = self._session.post(
            url,
            headers=headers,
            json=payload,
            timeout=(connect_to, read_slice),
            stream=True,
        )
        try:
            status = resp.status_code
            resp_headers = dict(resp.headers)
            if status in (400, 404) or not expect_response:
                return {}, resp_headers, status
            resp.raise_for_status()

            ctype = (resp_headers.get("Content-Type") or "").lower()
            if "text/event-stream" in ctype:
                last_obj: dict[str, Any] | None = None
                for raw_line in resp.iter_lines(chunk_size=1024, decode_unicode=True):
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"MCP SSE wall-clock timeout ({wall_timeout}s) exceeded on {url}")
                    if not raw_line:
                        continue
                    line_s = raw_line.strip() if isinstance(raw_line, str) else raw_line.decode("utf-8", errors="replace").strip()
                    if line_s.startswith("data: "):
                        try:
                            obj = json.loads(line_s[6:])
                            if isinstance(obj, dict):
                                last_obj = obj
                                if expected_id is None or obj.get("id") == expected_id or "error" in obj:
                                    break
                        except Exception:
                            pass
                if not isinstance(last_obj, dict):
                    raise RuntimeError(f"Empty/incomplete MCP SSE response from {url}")
                return last_obj, resp_headers, status
            else:
                chunks: list[bytes] = []
                for chunk in resp.iter_content(chunk_size=4096):
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"MCP HTTP wall-clock timeout ({wall_timeout}s) exceeded on {url}")
                    if chunk:
                        chunks.append(chunk)
                text = b"".join(chunks).decode("utf-8", errors="replace").strip()
                last_obj = None
                for ln in text.splitlines():
                    ln_s = ln.strip()
                    if ln_s.startswith("data: "):
                        try:
                            last_obj = json.loads(ln_s[6:])
                        except Exception:
                            pass
                if last_obj is None and text.startswith("{"):
                    last_obj = json.loads(text)
                if not isinstance(last_obj, dict):
                    raise RuntimeError(f"Unexpected MCP response from {url}: {text[:400]}")
                return last_obj, resp_headers, status
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def _ensure_session(self, force_reinit: bool = False) -> None:
        if self._session_id and not force_reinit:
            return
        if force_reinit and self.mcp_url:
            _clear_cached_session_id(self.mcp_url)
        self._session_id = None
        candidate_urls = list(self._candidate_urls) if getattr(self, "_candidate_urls", None) else [self.mcp_url]

        # Reuse persistent cached MCP session ID if available so @playwright/mcp clientCount stays >= 1
        # and Chrome never closes/relaunches (which otherwise triggers session-restore +1 about:blank tab).
        if not force_reinit:
            for cand_url in candidate_urls:
                cached_sid = _load_cached_session_id(cand_url)
                if cached_sid:
                    self.mcp_url = cand_url
                    self._session_id = cached_sid
                    return

        rpc_id = self._next_id()
        init_payload = {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": f"betsy-mcp-{os.getpid()}", "version": "2.0"},
            },
        }

        last_exc: Exception | None = None
        sid: str | None = None
        for idx, cand_url in enumerate(candidate_urls):
            try:
                if idx > 0:
                    print(f"[playwright-mcp] Primary MCP endpoint {candidate_urls[0]} unavailable ({last_exc}); failing over to {cand_url}...", flush=True)
                _, resp_headers, status = self._post_mcp_jsonrpc(
                    cand_url,
                    init_payload,
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                    wall_timeout=10.0,
                    expect_response=True,
                )
                if status != 200:
                    raise RuntimeError(f"HTTP {status} during MCP initialize at {cand_url}")
                cand_sid = resp_headers.get("mcp-session-id") or resp_headers.get("Mcp-Session-Id")
                if not cand_sid:
                    raise RuntimeError(f"Playwright MCP server at {cand_url} did not return mcp-session-id header")
                self.mcp_url = cand_url
                sid = cand_sid
                break
            except Exception as exc:
                last_exc = exc

        if not sid:
            raise last_exc or RuntimeError(f"Playwright MCP pool unreachable across {candidate_urls}")

        self._session_id = sid
        _save_cached_session_id(self.mcp_url, sid)

        notif_payload = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }
        try:
            self._post_mcp_jsonrpc(
                self.mcp_url,
                notif_payload,
                headers=self._headers(),
                wall_timeout=5.0,
                expect_response=False,
            )
        except Exception:
            pass

    def _unwrap_mcp_result(self, last_obj: dict[str, Any]) -> dict[str, Any]:
        if "error" in last_obj:
            raise RuntimeError(f"MCP JSON-RPC error: {last_obj['error']}")
        return last_obj.get("result") or {}

    def _run_playwright_js(self, inner_body_js: str, arg: Any = None, timeout: float | None = None) -> Any:
        """
        Executes `inner_body_js` inside `browser_run_code_unsafe` where `page`, `ctx`,
        `pages`, `target`, and `arg` are pre-bound, and returns the parsed JSON result.
        """
        arg_json = json.dumps(arg)
        handle_json = json.dumps(self._current_handle)
        code = f"""async (page) => {{
  const ctx = page.context();
  if (!ctx._betsySeq) ctx._betsySeq = 1;
  const ensureHandles = () => {{
    const list = ctx.pages();
    for (const p of list) {{
      if (!p._betsyHandle) {{
        p._betsyHandle = 'mcp-tab-' + (ctx._betsySeq++) + '-' + Math.random().toString(36).slice(2, 8);
      }}
    }}
    return list;
  }};
  let pages = ensureHandles();
  if (pages.length === 0) {{
    const np = await ctx.newPage();
    pages = ensureHandles();
  }}
  const requestedHandle = {handle_json};
  let target = (requestedHandle && pages.find(p => p._betsyHandle === requestedHandle)) || pages[0] || page;
  if (!target._betsyHandle) {{
    target._betsyHandle = 'mcp-tab-' + (ctx._betsySeq++) + '-' + Math.random().toString(36).slice(2, 8);
  }}
  const arg = {arg_json};
  const value = await (async () => {{
    {inner_body_js}
  }})();
  const finalPages = ensureHandles();
  return {{
    ok: true,
    activeHandle: target && !target.isClosed() ? target._betsyHandle : (finalPages[0] ? finalPages[0]._betsyHandle : null),
    handles: finalPages.map(p => p._betsyHandle),
    value: value === undefined ? null : value
  }};
}}"""

        req_timeout = float(timeout or self.timeout)
        res_obj: dict[str, Any] = {}
        for attempt in range(2):
            self._ensure_session(force_reinit=(attempt > 0))
            payload = {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "tools/call",
                "params": {
                    "name": "browser_run_code_unsafe",
                    "arguments": {"code": code},
                },
            }
            try:
                raw_obj, _, status = self._post_mcp_jsonrpc(
                    self.mcp_url,
                    payload,
                    headers=self._headers(),
                    wall_timeout=req_timeout,
                    expect_response=True,
                )
                if status in (400, 404) and attempt == 0:
                    self._session_id = None
                    continue
                res_obj = self._unwrap_mcp_result(raw_obj)
                break
            except Exception:
                if attempt == 0:
                    self._session_id = None
                    continue
                raise

        content_list = res_obj.get("content") or []
        text_out = ""
        for item in content_list:
            if isinstance(item, dict) and item.get("type") == "text":
                text_out = item.get("text") or ""
                break

        if res_obj.get("isError"):
            raise RuntimeError(f"Playwright MCP tool error: {text_out[:500]}")

        if "### Result\n" in text_out:
            raw_json = text_out.split("### Result\n", 1)[1].split("\n### Ran Playwright code", 1)[0].strip()
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict) and parsed.get("ok"):
                if parsed.get("activeHandle") and not self._current_handle:
                    self._current_handle = parsed["activeHandle"]
                return parsed.get("value")
            return parsed
        return None

    # -------------------------------------------------------------------------
    # Selenium-compatible Window / Tab Management
    # -------------------------------------------------------------------------

    @property
    def window_handles(self) -> list[str]:
        res = self._run_playwright_js("return ensureHandles().map(p => p._betsyHandle);")
        handles = list(res or [])
        if handles and (not self._current_handle or self._current_handle not in handles):
            self._current_handle = handles[0]
        return handles

    @property
    def current_window_handle(self) -> str:
        handles = self.window_handles
        if self._current_handle and self._current_handle in handles:
            return self._current_handle
        if handles:
            self._current_handle = handles[0]
            return self._current_handle
        return ""

    def _switch_to_window(self, handle: str) -> None:
        res = self._run_playwright_js(
            """
            const found = pages.find(p => p._betsyHandle === arg);
            if (!found) {
              return { found: false, handle: target ? target._betsyHandle : null };
            }
            target = found;
            return { found: true, handle: found._betsyHandle };
            """,
            arg=handle,
        )
        if isinstance(res, dict) and not res.get("found"):
            raise RuntimeError(f"Playwright MCP window handle {handle!r} no longer exists")
        if isinstance(res, dict) and res.get("handle"):
            self._current_handle = res["handle"]
        else:
            self._current_handle = handle

    def _open_new_tab(self) -> str:
        new_handle = self._run_playwright_js(
            """
            const np = await ctx.newPage();
            np._betsyHandle = 'mcp-tab-' + (ctx._betsySeq++) + '-' + Math.random().toString(36).slice(2, 8);
            np._betsyCreatedAt = Date.now();
            target = np;
            return np._betsyHandle;
            """
        )
        if new_handle:
            self._current_handle = str(new_handle)
        return self._current_handle or ""

    def prune_blank_tabs(self) -> int:
        """
        Closes accumulated excess `about:blank` / `chrome://newtab` tabs while:
        - Keeping 0 blank tabs if real http(s) tabs are open, or 1 blank tab if all tabs are blank.
        - Never touching a blank tab created < 15s ago via `_open_new_tab()`.
        """
        try:
            closed = self._run_playwright_js(
                """
                const now = Date.now();
                const isBlank = (u) => {
                  const s = String(u || '').trim().toLowerCase();
                  return !s || s === 'about:blank' || s.startsWith('chrome://newtab') || s.startsWith('chrome://new-tab-page');
                };
                const nonBlank = pages.filter(p => !isBlank(p.url()));
                const blanks = pages.filter(p => isBlank(p.url()));
                const keepCount = nonBlank.length > 0 ? 0 : 1;
                if (blanks.length <= keepCount) return 0;

                if (nonBlank.length > 0 && blanks.includes(target)) {
                  target = nonBlank[0];
                  try { await target.bringToFront(); } catch (e) {}
                }

                let closedCount = 0;
                let closeActiveDeferred = false;
                for (let i = keepCount; i < blanks.length; i++) {
                  const bp = blanks[i];
                  if (bp._betsyCreatedAt && (now - bp._betsyCreatedAt) < 45000) continue;
                  if (bp === page) {
                    closeActiveDeferred = true;
                    closedCount++;
                  } else {
                    try { await bp.close(); closedCount++; } catch (e) {}
                  }
                }
                if (closeActiveDeferred) {
                  setTimeout(() => {
                    try { page.close().catch(() => {}); } catch (e) {}
                  }, 60);
                }
                return closedCount;
                """
            )
            if closed and int(closed) > 0:
                time.sleep(0.12)
                return int(closed)
        except Exception:
            pass
        return 0

    def list_tabs_metadata(self) -> list[dict[str, str]]:
        """
        Passively returns [{'handle': ..., 'url': ..., 'title': ...}] for all open tabs
        in a single MCP call without navigating or reloading any page.
        """
        res = self._run_playwright_js(
            """
            const out = [];
            for (const p of pages) {
              let t = '';
              try { t = await p.title(); } catch (e) {}
              out.push({
                handle: p._betsyHandle,
                url: p.url() || '',
                title: t || ''
              });
            }
            return out;
            """
        )
        return list(res or [])

    def close(self) -> None:
        """Closes the currently selected tab (ensuring at least 1 tab stays open in the browser)."""
        next_handle = self._run_playwright_js(
            """
            if (pages.length <= 1) {
              const blank = await ctx.newPage();
              blank._betsyHandle = 'mcp-tab-' + (ctx._betsySeq++) + '-' + Math.random().toString(36).slice(2, 8);
            }
            await target.close();
            const rem = ensureHandles();
            if (rem.length > 0) {
              try { await rem[0].bringToFront(); } catch (e) {}
            }
            return rem.length ? rem[rem.length - 1]._betsyHandle : null;
            """
        )
        self._current_handle = str(next_handle) if next_handle else None
        # Ensure @playwright/mcp's internal _currentTab pointer is synced to tab index 0
        try:
            payload = {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "tools/call",
                "params": {"name": "browser_tabs", "arguments": {"action": "select", "index": 0}},
            }
            self._session.post(self.mcp_url, headers=self._headers(), json=payload, timeout=5)
        except Exception:
            pass

    def quit(self) -> None:
        """
        Closes the local HTTP client socket cleanly WITHOUT sending `DELETE /mcp`.
        Sending `DELETE /mcp` decrements `@playwright/mcp`'s `clientCount` to 0, which kills
        the shared Chrome instance and causes Chrome session-restore to accumulate +1 `about:blank`
        tab on every subsequent launch.
        """
        try:
            self._session.close()
        except Exception:
            pass
        self._session_id = None

    # -------------------------------------------------------------------------
    # Navigation & DOM Access
    # -------------------------------------------------------------------------

    def get(self, url: str) -> None:
        self._run_playwright_js(
            """
            if (String(arg || '').toLowerCase().includes('vsin.com')) {
              try {
                await ctx.addCookies([
                  { name: 'vsin_auth', value: 'premium', domain: '.vsin.com', path: '/', secure: true, sameSite: 'Lax' },
                  { name: 'vsin_auth', value: 'premium', domain: 'data.vsin.com', path: '/', secure: true, sameSite: 'Lax' }
                ]);
              } catch (e) {}
            }
            await target.goto(arg, { waitUntil: 'domcontentloaded', timeout: 45000 });
            if (String(arg || '').toLowerCase().includes('vsin.com')) {
              try {
                await ctx.addCookies([
                  { name: 'vsin_auth', value: 'premium', domain: '.vsin.com', path: '/', secure: true, sameSite: 'Lax' },
                  { name: 'vsin_auth', value: 'premium', domain: 'data.vsin.com', path: '/', secure: true, sameSite: 'Lax' }
                ]);
              } catch (e) {}
            }
            return target.url();
            """,
            arg=str(url),
            timeout=60.0,
        )

    def refresh(self) -> None:
        self._run_playwright_js(
            """
            const curUrl = (target.url() || '').toLowerCase();
            if (curUrl.includes('vsin.com')) {
              try {
                await ctx.addCookies([
                  { name: 'vsin_auth', value: 'premium', domain: '.vsin.com', path: '/', secure: true, sameSite: 'Lax' },
                  { name: 'vsin_auth', value: 'premium', domain: 'data.vsin.com', path: '/', secure: true, sameSite: 'Lax' }
                ]);
              } catch (e) {}
            }
            await target.reload({ waitUntil: 'domcontentloaded', timeout: 45000 });
            if (curUrl.includes('vsin.com')) {
              try {
                await ctx.addCookies([
                  { name: 'vsin_auth', value: 'premium', domain: '.vsin.com', path: '/', secure: true, sameSite: 'Lax' },
                  { name: 'vsin_auth', value: 'premium', domain: 'data.vsin.com', path: '/', secure: true, sameSite: 'Lax' }
                ]);
              } catch (e) {}
            }
            return target.url();
            """,
            timeout=60.0,
        )

    def wait_for_selector(self, css_selector: str, timeout: float = 15.0) -> bool:
        found = self._run_playwright_js(
            """
            try {
              await target.waitForSelector(arg.selector, { state: 'attached', timeout: arg.timeoutMs });
              return true;
            } catch (e) {
              return false;
            }
            """,
            arg={"selector": css_selector, "timeoutMs": int(float(timeout) * 1000)},
            timeout=max(30.0, float(timeout) + 10.0),
        )
        return bool(found)

    @property
    def current_url(self) -> str:
        res = self._run_playwright_js("return target.url() || '';")
        return str(res or "")

    @property
    def title(self) -> str:
        res = self._run_playwright_js(
            """
            try { return await target.title(); } catch (e) { return ''; }
            """
        )
        return str(res or "")

    @property
    def page_source(self) -> str:
        res = self._run_playwright_js("return await target.content();", timeout=45.0)
        return str(res or "")

    def find_elements(self, by: str = "css selector", value: str = "") -> list[_ElementProxy]:
        """Selenium-compatible find_elements returning _ElementProxy instances with .text, .tag_name, and .get_attribute()."""
        selector = value
        if by == "id":
            selector = f"#{value}"
        elif by == "class name":
            selector = f".{value.strip().replace(' ', '.')}"
        elif by == "tag name":
            selector = value
        elif by == "xpath":
            selector = f"xpath={value}"
        items = self._run_playwright_js(
            """
            try {
              const loc = target.locator(arg);
              return await loc.evaluateAll((els) => els.map((el) => {
                const attrs = {};
                if (el.attributes) {
                  for (let i = 0; i < el.attributes.length; i++) {
                    const a = el.attributes[i];
                    attrs[a.name] = a.value;
                  }
                }
                if (el.href) attrs.href = el.href;
                if (el.value !== undefined && el.value !== null) attrs.value = String(el.value);
                const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : { width: 1, height: 1 };
                const style = window.getComputedStyle ? window.getComputedStyle(el) : { display: 'block', visibility: 'visible' };
                const displayed = style.display !== 'none' && style.visibility !== 'hidden' && (rect.width > 0 || rect.height > 0);
                return {
                  text: (el.innerText !== undefined ? el.innerText : el.textContent) || '',
                  tag_name: (el.tagName || '').toLowerCase(),
                  attrs: attrs,
                  displayed: displayed
                };
              }));
            } catch (e) {
              return [];
            }
            """,
            arg=selector,
        )
        return [_ElementProxy(it, driver=self, selector=selector, index=idx) for idx, it in enumerate(items or []) if isinstance(it, dict)]

    def find_element(self, by: str = "css selector", value: str = "") -> _ElementProxy:
        els = self.find_elements(by=by, value=value)
        if not els:
            from selenium.common.exceptions import NoSuchElementException
            raise NoSuchElementException(f"No element matching {by}={value!r}")
        return els[0]

    # -------------------------------------------------------------------------
    # Script Execution (Selenium execute_script / execute_async_script)
    # -------------------------------------------------------------------------

    def set_script_timeout(self, time_to_wait: float) -> None:
        self.script_timeout = float(time_to_wait)

    def execute_script(self, script: str, *args: Any) -> Any:
        return self._run_playwright_js(
            """
            return await target.evaluate(({ script, args }) => {
              const fn = new Function(script);
              return fn.apply(window, args || []);
            }, arg);
            """,
            arg={"script": script, "args": list(args)},
            timeout=max(30.0, self.script_timeout + 10.0),
        )

    def execute_async_script(self, script: str, *args: Any) -> Any:
        timeout_ms = int(max(5.0, self.script_timeout) * 1000)
        return self._run_playwright_js(
            """
            return await target.evaluate(({ script, args, timeoutMs }) => {
              return new Promise((resolve, reject) => {
                const timer = setTimeout(() => resolve(null), timeoutMs);
                const done = (res) => {
                  clearTimeout(timer);
                  resolve(res);
                };
                try {
                  const fn = new Function(script);
                  fn.apply(window, [...(args || []), done]);
                } catch (err) {
                  clearTimeout(timer);
                  reject(String(err));
                }
              });
            }, arg);
            """,
            arg={"script": script, "args": list(args), "timeoutMs": timeout_ms},
            timeout=max(30.0, self.script_timeout + 10.0),
        )

    # -------------------------------------------------------------------------
    # Cookie Management
    # -------------------------------------------------------------------------

    def get_cookies(self, urls: list[str] | None = None) -> list[dict[str, Any]]:
        res = self._run_playwright_js(
            """
            if (arg && Array.isArray(arg) && arg.length > 0) {
              return await ctx.cookies(arg);
            }
            return await ctx.cookies();
            """,
            arg=urls,
        )
        return list(res or [])

    def get_cookie(self, name: str) -> dict[str, Any] | None:
        cookies = self.get_cookies()
        for c in cookies:
            if isinstance(c, dict) and c.get("name") == name:
                return c
        return None

    def add_cookie(self, cookie_dict: dict[str, Any]) -> None:
        self.add_cookies([cookie_dict])

    def add_cookies(self, cookies: list[dict[str, Any]]) -> int:
        sanitized = sanitize_vsin_cookies(cookies)
        clean_cookies = []
        for c in sanitized:
            if not isinstance(c, dict) or "name" not in c or "value" not in c:
                continue
            item: dict[str, Any] = {
                "name": str(c["name"]),
                "value": str(c["value"]),
                "domain": str(c.get("domain") or ".vsin.com"),
                "path": str(c.get("path") or "/"),
            }
            if "secure" in c:
                item["secure"] = bool(c["secure"])
            if "httpOnly" in c:
                item["httpOnly"] = bool(c["httpOnly"])
            if c.get("sameSite") in ("Strict", "Lax", "None"):
                item["sameSite"] = c["sameSite"]
            if isinstance(c.get("expires"), (int, float)) and float(c["expires"]) > 0:
                item["expires"] = float(c["expires"])
            clean_cookies.append(item)

        if not clean_cookies:
            return 0

        added = self._run_playwright_js(
            """
            let count = 0;
            try {
              const existing = await ctx.cookies();
              const vsinExisting = existing.filter(c => (c.domain || '').toLowerCase().includes('vsin.com'));
              const totalBytes = vsinExisting.reduce((acc, c) => acc + (c.name || '').length + (c.value || '').length + 4, 0);
              if (vsinExisting.length > 30 || totalBytes > 4000) {
                const nonVsin = existing.filter(c => !(c.domain || '').toLowerCase().includes('vsin.com'));
                await ctx.clearCookies();
                if (nonVsin.length > 0) {
                  try { await ctx.addCookies(nonVsin); } catch (e) {}
                }
              }
            } catch (e) {}
            try {
              await ctx.addCookies(arg);
              return arg.length;
            } catch (err) {
              for (const c of arg) {
                try {
                  await ctx.addCookies([c]);
                  count++;
                } catch (e2) {}
              }
              return count;
            }
            """,
            arg=clean_cookies,
        )
        return int(added or 0)

    def save_vsin_cookies(
        self,
        pkl_path: Path = COOKIE_PKL_PATH,
        json_path: Path = COOKIE_JSON_PATH,
    ) -> list[dict[str, Any]]:
        """Extracts essential vsin.com cookies from the browser context and saves to .pkl and .json."""
        all_cookies = self.get_cookies()
        vsin_cookies = sanitize_vsin_cookies([
            c for c in all_cookies
            if isinstance(c, dict) and "vsin.com" in str(c.get("domain") or "").lower()
        ])
        if vsin_cookies:
            with open(pkl_path, "wb") as pf:
                pickle.dump(vsin_cookies, pf)
            with open(json_path, "w", encoding="utf-8") as jf:
                json.dump(vsin_cookies, jf, indent=2)
        return vsin_cookies


VSIN_ESSENTIAL_COOKIE_PREFIXES = (
    "vsin_",
    "PHPSESSID",
    "N1owYIiApu",
    "__ut",
    "__tb",
    "xbc",
    "_pct",
    "_pci",
    "__pa",
    "__pv",
    "__pi",
    "__id",
    "__ta",
    "cf_clearance",
    "__cf_bm",
    "wordpress_logged_in",
    "ul_",
    "piano-id-",
)

VSIN_BLOATED_COOKIE_NAMES = {
    "_gh_sess",
    "csync",
    "pxrc",
    "nid",
    "re_sync",
    "_rxuuid",
    "tdcpm",
    "mlcwc",
    "syncrtb4",
    "connectid",
    "_pprv",
    "_li_ss",
    "_li_dcdm_c",
    "_parsely_visitor",
    "__gads",
    "__gpi",
    "__eoi",
    "_vwo_uuid_v2",
    "_ga",
    "_clck",
    "_au_1d",
    "_sharedid",
    "_sharedid_cst",
    "_lc2_fpi",
    "_lc2_fpi_js",
    "__stripe_mid",
    "__stripe_sid",
    "mm-user-id",
    "mm_uds_uid4",
    "lang",
    "lang_changed",
    "token",
}


def get_assigned_vsin_account() -> str:
    """
    Returns this host's pinned VSiN account ('pickalerts' on Mac Studio, 'julian' on Lightsail)
    so the two hosts never collide on the same VSiN login simultaneously.
    """
    env_val = str(os.environ.get("VSIN_ASSIGNED_ACCOUNT", "")).strip().lower()
    if env_val in ("pickalerts", "julian"):
        return env_val
    for env_name in (".env.local", ".env"):
        ep = REPO_DIR / env_name
        if ep.is_file():
            try:
                for raw_ln in ep.read_text(encoding="utf-8", errors="ignore").splitlines():
                    ln = raw_ln.strip()
                    if ln.startswith("VSIN_ASSIGNED_ACCOUNT="):
                        val = ln.split("=", 1)[1].strip().strip('"').strip("'").lower()
                        if val in ("pickalerts", "julian"):
                            return val
            except Exception:
                pass
    return "pickalerts" if sys.platform == "darwin" else "julian"


def _assigned_vsin_fallback_files() -> tuple[str, ...]:
    acct = get_assigned_vsin_account()
    if acct == "julian":
        return ("julian_cookies.json", "jdawg.json")
    return ("pickalerts_cookies.json",)


def sanitize_vsin_cookies(cookies: list[dict[str, Any]], max_header_bytes: int = 3800) -> list[dict[str, Any]]:
    """
    Filters and deduplicates cookies so only essential VSiN, Piano ID, and Cloudflare
    cookies on *.vsin.com are retained, keeping total Cookie header size under max_header_bytes
    to prevent IIS/Cloudflare `HTTP Error 400. The size of the request headers is too long`,
    and always asserting `vsin_auth=premium` and preserving `__utp`.
    """
    if not isinstance(cookies, list):
        cookies = []

    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for c in cookies:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        value = str(c.get("value") or "")
        if not name or not value:
            continue
        raw_domain = str(c.get("domain") or "").strip().lower()
        # Reject cookies explicitly belonging to non-vsin domains
        if raw_domain and "vsin.com" not in raw_domain:
            continue
        # Only retain essential VSiN / Piano ID / Cloudflare cookies
        if not name.startswith(VSIN_ESSENTIAL_COOKIE_PREFIXES):
            continue
        name_lower = name.lower()
        if (
            name_lower in VSIN_BLOATED_COOKIE_NAMES
            or name_lower.startswith("_hjsession")
            or name_lower.startswith("_ga_")
            or "permutive" in name_lower
        ):
            continue
        if len(value) > 1200 and not name.startswith(("N1owYIiApu", "__ut", "cf_clearance")):
            continue
        domain = c.get("domain") or ".vsin.com"
        by_key[(name, str(domain).lower())] = c

    # Ensure __utp and N1owYIiApu__ut are preserved from fallback jars if Piano JS cleared them
    has_utp = any(k[0] == "__utp" for k in by_key)
    has_ut = any(k[0] == "N1owYIiApu__ut" for k in by_key)
    if not has_utp or not has_ut:
        for fb_name in _assigned_vsin_fallback_files():
            fb_path = REPO_DIR / fb_name
            if fb_path.is_file():
                try:
                    fb_list = json.loads(fb_path.read_text(encoding="utf-8"))
                    if isinstance(fb_list, list):
                        for fc in fb_list:
                            if not isinstance(fc, dict):
                                continue
                            fn = str(fc.get("name") or "")
                            fv = str(fc.get("value") or "")
                            fd = str(fc.get("domain") or ".vsin.com")
                            if fn in ("__utp", "N1owYIiApu__ut") and fv and "vsin.com" in fd.lower():
                                by_key.setdefault((fn, fd.lower()), fc)
                except Exception:
                    pass

    # Always assert vsin_auth=premium on both .vsin.com and data.vsin.com
    by_key[("vsin_auth", ".vsin.com")] = {
        "name": "vsin_auth",
        "value": "premium",
        "domain": ".vsin.com",
        "path": "/",
        "secure": True,
        "sameSite": "Lax",
    }
    by_key[("vsin_auth", "data.vsin.com")] = {
        "name": "vsin_auth",
        "value": "premium",
        "domain": "data.vsin.com",
        "path": "/",
        "secure": True,
        "sameSite": "Lax",
    }

    # Prioritize essential auth/Cloudflare cookies first
    ordered = sorted(
        by_key.values(),
        key=lambda item: (
            0 if str(item.get("name") or "") in ("vsin_auth", "__utp", "N1owYIiApu__ut", "cf_clearance", "PHPSESSID") else 1,
            len(str(item.get("value") or "")),
        ),
    )

    result: list[dict[str, Any]] = []
    running_bytes = 0
    for c in ordered:
        kv_len = len(str(c.get("name") or "")) + len(str(c.get("value") or "")) + 4
        if running_bytes + kv_len > max_header_bytes and result:
            continue
        result.append(c)
        running_bytes += kv_len
    return result


DEFAULT_HEADLESS_MCP_PORT = HEADLESS_SICSCORE_PORT
LINUX_STANDALONE_PORT = int(os.environ.get("PLAYWRIGHT_LINUX_PORT", "8933"))


def _is_tcp_port_listening(host: str, port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection((host or "127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _prioritize_reachable_ports(
    host: str,
    ports: list[int] | tuple[int, ...],
    include_linux_fallback: bool = True,
) -> tuple[int, ...]:
    """
    Deduplicates candidate ports while preserving affinity order, appends standalone
    Linux port 8933 (and configured PLAYWRIGHT_PORT) on non-macOS hosts, and places
    currently listening ports ahead of closed ports to avoid multi-retry connection delays.
    """
    dedup: list[int] = []
    for p in ports:
        ip = int(p)
        if ip not in dedup:
            dedup.append(ip)
    if include_linux_fallback and sys.platform != "darwin":
        cfg_p = get_configured_playwright_port(LINUX_STANDALONE_PORT)
        for extra_p in (cfg_p, LINUX_STANDALONE_PORT):
            if int(extra_p) not in dedup:
                dedup.append(int(extra_p))

    if len(dedup) <= 1:
        return tuple(dedup)

    eff_host = host or DEFAULT_MCP_HOST
    live: list[int] = []
    closed: list[int] = []
    for p in dedup:
        if _is_tcp_port_listening(eff_host, p):
            live.append(p)
        else:
            closed.append(p)
    return tuple(live + closed) if live else tuple(dedup)


def build_candidate_mcp_urls(primary_url: str) -> list[str]:
    """
    Returns ordered candidate URLs with pool failover:
    - VSiN servers fail over within VSIN_POOL_PORTS (8932 <-> 8935), plus 8933 on Linux.
    - Headless servers fail over across HEADLESS_POOL_PORTS (8931, 8936, 8937), plus 8933 on Linux.
    - Linux standalone ports (8933, 8934) fail over across (8933, 8934, 8932, 8931).
    """
    try:
        parsed = urllib.parse.urlparse(primary_url)
        host = parsed.hostname or DEFAULT_MCP_HOST
        port = parsed.port
        if port in VSIN_POOL_PORTS:
            ordered = _prioritize_reachable_ports(host, [port] + [p for p in VSIN_POOL_PORTS if p != port])
            return [f"http://{host}:{p}/mcp" for p in ordered]
        if port in HEADLESS_POOL_PORTS:
            ordered = _prioritize_reachable_ports(host, [port] + [p for p in HEADLESS_POOL_PORTS if p != port])
            return [f"http://{host}:{p}/mcp" for p in ordered]
        if port in (8933, 8934):
            ordered = _prioritize_reachable_ports(host, [port, 8933, 8934, 8932, 8931])
            return [f"http://{host}:{p}/mcp" for p in ordered]
    except Exception:
        pass
    return [primary_url]


def trigger_laptop_playwright_restart() -> None:
    """
    Writes /tmp/betsy_restart_laptop_playwright.flag on Betsy so the laptop's
    `~/tmp/playwright.sh` watchdog loop detects the flag over SSH and automatically
    restarts its local Playwright MCP server and reverse SSH tunnel.
    """
    try:
        flag_path = Path("/tmp/betsy_restart_laptop_playwright.flag")
        flag_path.write_text(str(time.time()), encoding="utf-8")
        print("🔄 [playwright-mcp] Set /tmp/betsy_restart_laptop_playwright.flag to trigger laptop playwright.sh restart.", flush=True)
    except Exception:
        pass


def ensure_local_playwright_8933(restart: bool = False) -> bool:
    """
    Disabled on Mac Studio (5-server Metal GPU cluster on 8932, 8935, 8931, 8936, 8937)
    and on web-only replicas (DISABLE_VSIN_BACKGROUND_CRON=1). Runs playwright_linux.sh on standalone Linux.
    """
    import subprocess
    import sys

    if sys.platform == "darwin":
        return False
    from venv_python import is_standalone_mode
    if not is_standalone_mode() and str(os.environ.get("DISABLE_VSIN_BACKGROUND_CRON", "")).strip().lower() in ("1", "true", "yes"):
        return False

    # Prefer persistent systemd service (betsy-playwright) when installed & enabled on standalone Linux
    try:
        enabled_chk = subprocess.run(
            ["systemctl", "is-enabled", "betsy-playwright"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if enabled_chk.returncode == 0:
            action = "restart" if restart else "start"
            svc_res = subprocess.run(
                ["sudo", "-n", "systemctl", action, "betsy-playwright"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if svc_res.returncode == 0:
                for _ in range(30):
                    if is_playwright_mcp_available(port=8933, mcp_url="http://127.0.0.1:8933/mcp", timeout=2.0):
                        return True
                    time.sleep(0.5)
    except Exception:
        pass

    script_path = REPO_DIR / "playwright_linux.sh"
    if not script_path.is_file():
        return False

    cmd = ["bash", str(script_path), "--daemon"]
    if Path("/usr/bin/google-chrome-stable").is_file():
        cmd.append("--chrome")
    if restart:
        cmd.append("--restart")
    try:
        res = subprocess.run(cmd, cwd=str(REPO_DIR), capture_output=True, text=True, timeout=25, check=False)
        if res.stdout:
            print(res.stdout.strip(), flush=True)
        return res.returncode == 0
    except Exception as exc:
        print(f"⚠️ [playwright-mcp] Error starting local Playwright MCP on 8933: {exc}", flush=True)
        return False


def sync_vsin_cookies_to_driver(driver: PlaywrightMCPDriver) -> int:
    """Loads this host's assigned VSiN account cookies ('pickalerts' on Mac, 'julian' on Linux) into a fresh context."""
    cookies: list[dict[str, Any]] = []
    acct = get_assigned_vsin_account()
    acct_json = REPO_DIR / f"{acct}_cookies.json"
    acct_pkl = REPO_DIR / f"{acct}_cookies.pkl"
    # Prefer gitignored fresh local cookie dumps (julian_cookies.json, vsin_cookies.json, vsin_cookies.pkl)
    # before falling back to older git-tracked julian_cookies.pkl.
    candidate_paths = (
        [acct_json, COOKIE_JSON_PATH, COOKIE_PKL_PATH, acct_pkl]
        if acct == "julian"
        else [COOKIE_JSON_PATH, COOKIE_PKL_PATH, acct_json, acct_pkl]
    )
    for cand in candidate_paths:
        if not cand.is_file():
            continue
        try:
            if cand.suffix == ".json":
                loaded = json.loads(cand.read_text(encoding="utf-8"))
            else:
                with open(cand, "rb") as pf:
                    loaded = pickle.load(pf)
            if isinstance(loaded, list) and loaded:
                cookies = sanitize_vsin_cookies(loaded)
                if cookies:
                    break
        except Exception:
            continue
    if not cookies:
        return 0
    # Strip cross-session Cloudflare clearance/bot cookies when seeding a fresh browser context
    # so each profile obtains its own clean Cloudflare session natively.
    auth_cookies = [
        c for c in cookies
        if isinstance(c, dict) and str(c.get("name") or "").lower() not in ("cf_clearance", "__cf_bm")
    ]
    if not auth_cookies:
        return 0
    try:
        existing = driver.get_cookies(["https://data.vsin.com", "https://vsin.com"])
        has_auth = any(
            str(c.get("name") or "") in ("__utp", "N1owYIiApu__ut")
            for c in existing
            if isinstance(c, dict)
        )
        if not has_auth or len(existing) < 2:
            return driver.add_cookies(auth_cookies)
    except Exception:
        pass
    return 0


def is_playwright_mcp_available(host: str = DEFAULT_MCP_HOST, port: int | None = None, mcp_url: str | None = None, timeout: float = 3.0) -> bool:
    """
    Checks whether a Playwright MCP server endpoint is reachable WITHOUT calling `DELETE /mcp`
    (which would drop `clientCount` to 0, close Chrome, and leak `about:blank` tabs on session restore).
    Reuses or warms the persistent cached `mcp-session-id` in `/tmp/betsy_playwright_mcp_sessions.json`.
    """
    eff_port = port if port is not None else get_configured_playwright_port(VSIN_PRIMARY_PORT)
    url = resolve_mcp_url(host=host, port=eff_port, mcp_url=mcp_url)
    candidate_urls = [url] if mcp_url or port is not None else build_candidate_mcp_urls(url)
    for cand_url in candidate_urls:
        sess = requests.Session()
        try:
            cached_sid = _load_cached_session_id(cand_url)
            if cached_sid:
                probe_resp = sess.post(
                    cand_url,
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                        "mcp-session-id": cached_sid,
                    },
                    json={"jsonrpc": "2.0", "id": random.randint(10000, 99999), "method": "tools/list", "params": {}},
                    timeout=(min(2.0, timeout), timeout),
                    stream=True,
                )
                st = probe_resp.status_code
                probe_resp.close()
                if st == 200:
                    return True
                _clear_cached_session_id(cand_url)

            resp = sess.post(
                cand_url,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": random.randint(10000, 99999),
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "betsy-anchor", "version": "2.0"},
                    },
                },
                timeout=(min(2.0, timeout), timeout),
                stream=True,
            )
            sid = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id")
            ok = resp.status_code == 200 and bool(sid)
            resp.close()
            if ok and sid:
                try:
                    sess.post(
                        cand_url,
                        headers={
                            "Content-Type": "application/json",
                            "Accept": "application/json, text/event-stream",
                            "mcp-session-id": sid,
                        },
                        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                        timeout=(1.5, 2.0),
                    ).close()
                except Exception:
                    pass
                _save_cached_session_id(cand_url, sid)
                return True
        except Exception:
            pass
        finally:
            try:
                sess.close()
            except Exception:
                pass
    return False


def connect_playwright_mcp(
    host: str = DEFAULT_MCP_HOST,
    port: int | None = None,
    mcp_url: str | None = None,
    role: str = "dk_circa",
    strict_port: bool = False,
) -> PlaywrightMCPDriver:
    """
    Connects to the VSiN Playwright MCP pool with automatic failover across [8932, 8935]:
    - role='dk_circa' (default): prefers 8932 (headed persistent DK/Circa tabs), fails over to 8935.
    - role='vsin_picks' / 'jd': prefers 8935 (dedicated VSiN ProPicks/JD worker), fails over to 8932,
      and automatically syncs VSiN cookies onto worker 8935.
    """
    if mcp_url:
        drv = PlaywrightMCPDriver(mcp_url=mcp_url, host=host, port=port or VSIN_PRIMARY_PORT, strict_port=strict_port)
        if any(f":{p}/" in drv.mcp_url for p in (*VSIN_POOL_PORTS, LINUX_STANDALONE_PORT)):
            sync_vsin_cookies_to_driver(drv)
        return drv

    if role in ("vsin_picks", "jd", "worker") and port is None:
        raw_ports: list[int] = [VSIN_WORKER_PORT, VSIN_PRIMARY_PORT]
    else:
        eff_port = port if port is not None else get_configured_playwright_port(VSIN_PRIMARY_PORT)
        if strict_port:
            raw_ports = [eff_port]
        elif eff_port in VSIN_POOL_PORTS:
            raw_ports = [eff_port] + [p for p in VSIN_POOL_PORTS if p != eff_port]
        else:
            raw_ports = [eff_port] + list(VSIN_POOL_PORTS)

    ordered_ports = tuple(raw_ports) if strict_port else _prioritize_reachable_ports(host, raw_ports)

    drv = PlaywrightMCPDriver(
        host=host,
        port=ordered_ports[0],
        strict_port=strict_port,
        candidate_ports=None if strict_port else ordered_ports,
    )
    if any(f":{p}/" in drv.mcp_url for p in (*VSIN_POOL_PORTS, LINUX_STANDALONE_PORT)):
        sync_vsin_cookies_to_driver(drv)
    return drv


def is_headless_playwright_mcp_available(host: str = DEFAULT_MCP_HOST, port: int = DEFAULT_HEADLESS_MCP_PORT, timeout: float = 3.0) -> bool:
    """Checks whether any server in the Headless Playwright MCP pool (8931, 8936, 8937, plus 8933 on Linux) is reachable."""
    candidates = _prioritize_reachable_ports(host, [port] + [p for p in HEADLESS_POOL_PORTS if p != port])
    for cand_port in candidates:
        if is_playwright_mcp_available(host=host, port=cand_port, mcp_url=f"http://{host}:{cand_port}/mcp", timeout=timeout):
            return True
    return False


def connect_headless_playwright_mcp(
    host: str = DEFAULT_MCP_HOST,
    port: int | None = None,
    mcp_url: str | None = None,
    role: str = "default",
    strict_port: bool = False,
) -> PlaywrightMCPDriver:
    """
    Connects to the 3-server Metal-GPU Headless Playwright MCP pool (8931, 8936, 8937)
    with role-based affinity and automatic failover (including port 8933 on Linux):
    - role='sicscore' / 'chao': [8931, 8936, 8937]
    - role='rxforum': [8936, 8937, 8931]
    - role='somich' / 'general': [8937, 8931, 8936]
    - role='pool' / 'default' (when port is None): load-balances across [8937, 8931, 8936]
    """
    if mcp_url:
        return PlaywrightMCPDriver(mcp_url=mcp_url, host=host, port=port or HEADLESS_SICSCORE_PORT, strict_port=strict_port)

    if port is not None:
        raw_ordered = [port] + ([] if strict_port else [p for p in HEADLESS_POOL_PORTS if p != port])
    elif role in ("sicscore", "chao"):
        raw_ordered = [HEADLESS_SICSCORE_PORT, HEADLESS_RXFORUM_PORT, HEADLESS_GENERAL_PORT]
    elif role == "rxforum":
        raw_ordered = [HEADLESS_RXFORUM_PORT, HEADLESS_GENERAL_PORT, HEADLESS_SICSCORE_PORT]
    elif role in ("somich", "general"):
        raw_ordered = [HEADLESS_GENERAL_PORT, HEADLESS_SICSCORE_PORT, HEADLESS_RXFORUM_PORT]
    else:
        shuffled = list(HEADLESS_POOL_PORTS)
        random.shuffle(shuffled)
        raw_ordered = shuffled

    ordered = tuple(raw_ordered) if strict_port else _prioritize_reachable_ports(host, raw_ordered)

    return PlaywrightMCPDriver(
        host=host,
        port=ordered[0],
        strict_port=strict_port,
        candidate_ports=None if strict_port else ordered,
    )


def get_playwright_cluster_health(host: str = DEFAULT_MCP_HOST, timeout: float = 2.5) -> dict[int, bool]:
    """Probes all 5 Studio Playwright MCP servers concurrently in threads and returns {port: ok}."""
    all_ports = list(VSIN_POOL_PORTS) + list(HEADLESS_POOL_PORTS)
    results: dict[int, bool] = {}

    def _probe(p: int) -> tuple[int, bool]:
        ok = is_playwright_mcp_available(host=host, port=p, mcp_url=f"http://{host}:{p}/mcp", timeout=timeout)
        return p, ok

    with ThreadPoolExecutor(max_workers=len(all_ports)) as pool:
        for fut in as_completed([pool.submit(_probe, p) for p in all_ports]):
            try:
                p, ok = fut.result()
                results[p] = ok
            except Exception:
                pass
    return results


def run_parallel_playwright_pool(
    tasks: list[Callable[[PlaywrightMCPDriver], Any]],
    pool: str = "headless",
    host: str = DEFAULT_MCP_HOST,
    max_workers: int | None = None,
) -> list[Any]:
    """
    Executes multiple Playwright callables concurrently across the GPU-accelerated server pool,
    spreading threads evenly across available servers with automatic failover.
    """
    if not tasks:
        return []
    ports = list(HEADLESS_POOL_PORTS) if pool == "headless" else list(VSIN_POOL_PORTS)
    workers = max_workers or len(ports)
    results: list[Any] = [None] * len(tasks)

    def _runner(idx: int, fn: Callable[[PlaywrightMCPDriver], Any]) -> tuple[int, Any]:
        preferred_port = ports[idx % len(ports)]
        ordered = [preferred_port] + [p for p in ports if p != preferred_port]
        drv = PlaywrightMCPDriver(host=host, port=ordered[0], candidate_ports=ordered)
        if pool != "headless" and f":{VSIN_WORKER_PORT}/" in drv.mcp_url:
            sync_vsin_cookies_to_driver(drv)
        try:
            return idx, fn(drv)
        finally:
            drv.quit()

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(_runner, i, fn) for i, fn in enumerate(tasks)]
        for fut in as_completed(futures):
            idx, val = fut.result()
            results[idx] = val
    return results
