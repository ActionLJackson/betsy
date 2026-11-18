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

import json
import os
import pickle
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any

import requests

REPO_DIR = Path(__file__).resolve().parent
COOKIE_PKL_PATH = REPO_DIR / "vsin_cookies.pkl"
COOKIE_JSON_PATH = REPO_DIR / "vsin_cookies.json"
MCP_SESSION_CACHE_PATH = Path("/tmp/betsy_playwright_mcp_sessions.json")


def _load_cached_session_id(mcp_url: str) -> str | None:
    try:
        if MCP_SESSION_CACHE_PATH.is_file():
            data = json.loads(MCP_SESSION_CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                val = data.get(mcp_url)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    except Exception:
        pass
    return None


def _save_cached_session_id(mcp_url: str, session_id: str | None) -> None:
    try:
        data: dict[str, str] = {}
        if MCP_SESSION_CACHE_PATH.is_file():
            try:
                loaded = json.loads(MCP_SESSION_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = {str(k): str(v) for k, v in loaded.items() if v}
            except Exception:
                pass
        if session_id:
            data[mcp_url] = session_id
        else:
            data.pop(mcp_url, None)
        MCP_SESSION_CACHE_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass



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
    ):
        self.mcp_url = resolve_mcp_url(host=host, port=port, mcp_url=mcp_url)
        self.strict_port = bool(strict_port)
        self.timeout = float(timeout)
        self.script_timeout = 20.0
        self._session = requests.Session()
        self._session_id: str | None = None
        self._rpc_id = 0
        self._current_handle: str | None = None
        self.switch_to = _SwitchToAdapter(self)
        self._ensure_session()
        self.select_wallst_profile_if_picker_shown()
        # Initialize handles and select first available tab
        handles = self.window_handles
        if handles and not self._current_handle:
            self._current_handle = handles[0]

    def select_wallst_profile_if_picker_shown(self) -> bool:
        """
        Checks if any open page in the browser context is on the Chrome profile picker
        ('chrome://profile-picker' / "Who's using Chrome?").
        - On port 8932 (VSiN headed server): selects the Joe profile ('Joe' / 'joe.irgon@gmail.com' / 'Profile 1').
        - On port 8931 (Headless non-VSiN server): selects the WallSt profile ('WallSt' / 'Default').
        """
        target_profile = "wallst"
        try:
            res = self._run_playwright_js(
                """
                let selectedAny = false;
                let detail = null;
                const want = (arg && arg.targetProfile) || 'joe';
                for (const p of pages) {
                  const u = (p.url() || '').toLowerCase();
                  if (u.includes('profile-picker')) {
                    const pickRes = await p.evaluate((wantProf) => {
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
                        if (wantProf === 'joe' && (blob.includes('joe.irgon') || blob.includes('profile 1') || ps.localProfileName === 'Joe')) {
                          chosenCard = card;
                          break;
                        }
                        if (wantProf !== 'joe' && blob.includes('wallst')) {
                          chosenCard = card;
                          break;
                        }
                      }
                      if (!chosenCard && cards.length > 0) {
                        chosenCard = cards.find(c => {
                          const pp = (c.profileState && c.profileState.profilePath) || '';
                          return wantProf === 'joe' ? pp.includes('Profile 1') : (pp.endsWith('/Default') || pp.endsWith('\\\\Default'));
                        }) || cards[0];
                      }
                      if (chosenCard) {
                        const ps = chosenCard.profileState || {};
                        if (ps.profilePath && typeof chrome !== 'undefined' && typeof chrome.send === 'function') {
                          try { chrome.send('launchSelectedProfile', [ps.profilePath]); } catch (e) {}
                        }
                        const btn = (chosenCard.shadowRoot && chosenCard.shadowRoot.querySelector('#profileCardButton, cr-button, button')) || chosenCard;
                        try { btn.click(); } catch (e) {}
                        return { selected: true, profileName: ps.localProfileName || ps.gaiaName || wantProf, profilePath: ps.profilePath || null };
                      }
                      return { selected: false, reason: 'no_profile_cards_found' };
                    }, want).catch(err => ({ selected: false, error: String(err) }));
                    if (pickRes && pickRes.selected) {
                      selectedAny = true;
                      detail = pickRes;
                    }
                  }
                }
                return { selected: selectedAny, detail: detail };
                """,
                arg={"targetProfile": target_profile},
            )
            if isinstance(res, dict) and res.get("selected"):
                print(f"👤 [playwright-mcp] Profile picker detected — selected {target_profile} profile: {res.get('detail')}", flush=True)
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

    def _ensure_session(self, force_reinit: bool = False) -> None:
        if self._session_id and not force_reinit:
            return
        self._session_id = None
        candidate_urls = [self.mcp_url] if getattr(self, "strict_port", False) else build_candidate_mcp_urls(self.mcp_url)

        if not force_reinit:
            for cand_url in candidate_urls:
                cached_sid = _load_cached_session_id(cand_url)
                if not cached_sid:
                    continue
                try:
                    probe_headers = {
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                        "mcp-session-id": cached_sid,
                    }
                    probe_payload = {
                        "jsonrpc": "2.0",
                        "id": self._next_id(),
                        "method": "tools/list",
                        "params": {},
                    }
                    pr = self._session.post(cand_url, headers=probe_headers, json=probe_payload, timeout=5)
                    if pr.status_code == 200:
                        self.mcp_url = cand_url
                        self._session_id = cached_sid
                        return
                except Exception:
                    pass

        init_payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "betsy-playwright-mcp-driver", "version": "1.0"},
            },
        }

        last_exc = None
        resp = None
        sid = None
        for idx, cand_url in enumerate(candidate_urls):
            try:
                if idx > 0:
                    print(f"[playwright-mcp] Primary MCP endpoint {candidate_urls[0]} unavailable ({last_exc}); trying fallback {cand_url}...", flush=True)
                if ":8933/" in cand_url and idx > 0:
                    ensure_local_playwright_8933(restart=False)
                r = self._session.post(cand_url, headers=self._headers(), json=init_payload, timeout=10)
                r.raise_for_status()
                cand_sid = r.headers.get("mcp-session-id")
                if not cand_sid:
                    raise RuntimeError(f"Playwright MCP server at {cand_url} did not return mcp-session-id header")
                self.mcp_url = cand_url
                resp = r
                sid = cand_sid
                break
            except Exception as exc:
                last_exc = exc
                if ":8933/" in cand_url:
                    # Local 8933 broke down too -> trigger laptop playwright.sh restart & restart local 8933
                    trigger_laptop_playwright_restart()
                    if ensure_local_playwright_8933(restart=True):
                        try:
                            r = self._session.post(cand_url, headers=self._headers(), json=init_payload, timeout=10)
                            r.raise_for_status()
                            cand_sid = r.headers.get("mcp-session-id")
                            if cand_sid:
                                self.mcp_url = cand_url
                                resp = r
                                sid = cand_sid
                                break
                        except Exception as exc2:
                            last_exc = exc2
        if resp is None or not sid:
            trigger_laptop_playwright_restart()
            raise last_exc or RuntimeError(f"Playwright MCP server unreachable at {candidate_urls}")

        self._session_id = sid
        _save_cached_session_id(self.mcp_url, sid)

        notif_payload = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }
        self._session.post(self.mcp_url, headers=self._headers(), json=notif_payload, timeout=10)

    def _parse_mcp_response(self, resp: requests.Response) -> dict[str, Any]:
        text = resp.text or ""
        last_obj = None
        for line in text.splitlines():
            line_s = line.strip()
            if line_s.startswith("data: "):
                try:
                    last_obj = json.loads(line_s[6:])
                except Exception:
                    pass
        if last_obj is None and text.strip().startswith("{"):
            last_obj = json.loads(text.strip())
        if not isinstance(last_obj, dict):
            raise RuntimeError(f"Unexpected MCP response from {self.mcp_url}: {text[:400]}")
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

        req_timeout = timeout or self.timeout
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
                resp = self._session.post(self.mcp_url, headers=self._headers(), json=payload, timeout=req_timeout)
                if resp.status_code in (400, 404) and attempt == 0:
                    continue
                resp.raise_for_status()
                res_obj = self._parse_mcp_response(resp)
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
              return { found: false, handle: target._betsyHandle };
            }
            target = found;
            return { found: true, handle: found._betsyHandle };
            """,
            arg=handle,
        )
        if isinstance(res, dict) and res.get("handle"):
            self._current_handle = res["handle"]
        else:
            self._current_handle = handle

    def _open_new_tab(self) -> str:
        new_handle = self._run_playwright_js(
            """
            const np = await ctx.newPage();
            np._betsyHandle = 'mcp-tab-' + (ctx._betsySeq++) + '-' + Math.random().toString(36).slice(2, 8);
            target = np;
            return np._betsyHandle;
            """
        )
        if new_handle:
            self._current_handle = str(new_handle)
        return self._current_handle or ""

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
              pages = ensureHandles();
            }
            const toClose = target;
            const rem = pages.filter(p => p !== toClose);
            const fallback = rem.length ? rem[rem.length - 1] : null;
            if (fallback && toClose === page) {
              try { await fallback.bringToFront(); } catch (e) {}
            }
            setTimeout(() => {
              try { toClose.close().catch(() => {}); } catch (e) {}
            }, 50);
            return fallback ? fallback._betsyHandle : null;
            """
        )
        time.sleep(0.15)
        self._current_handle = str(next_handle) if next_handle else None

    def quit(self) -> None:
        """Disconnects the MCP HTTP client without closing Chrome or any open tabs."""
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
            await target.goto(arg, { waitUntil: 'domcontentloaded', timeout: 45000 });
            return target.url();
            """,
            arg=str(url),
            timeout=60.0,
        )

    def refresh(self) -> None:
        self._run_playwright_js(
            """
            await target.reload({ waitUntil: 'domcontentloaded', timeout: 45000 });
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
        clean_cookies = []
        for c in cookies:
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
        """Extracts all vsin.com cookies from the browser context and saves to .pkl and .json."""
        all_cookies = self.get_cookies()
        vsin_cookies = [
            c for c in all_cookies
            if isinstance(c, dict) and "vsin.com" in str(c.get("domain") or "").lower()
        ]
        if vsin_cookies:
            with open(pkl_path, "wb") as pf:
                pickle.dump(vsin_cookies, pf)
            with open(json_path, "w", encoding="utf-8") as jf:
                json.dump(vsin_cookies, jf, indent=2)
        return vsin_cookies


DEFAULT_HEADLESS_MCP_PORT = int(os.environ.get("PLAYWRIGHT_HEADLESS_PORT", "8931"))


def build_candidate_mcp_urls(primary_url: str) -> list[str]:
    """
    Returns ordered candidate URLs for the target Playwright MCP server.
    Note: Port 8932 (headed VSiN server) and Port 8931 (headless non-VSiN server)
    are separate dedicated servers and do not cross-fallback into each other.
    """
    return [primary_url]


def trigger_laptop_playwright_restart() -> None:
    """No-op when running natively on Mac Studio."""
    return


def ensure_local_playwright_8933(restart: bool = False) -> bool:
    """Disabled on Mac Studio (8932 is headed VSiN, 8931 is headless non-VSiN)."""
    return False


def is_playwright_mcp_available(host: str = DEFAULT_MCP_HOST, port: int | None = None, mcp_url: str | None = None, timeout: float = 3.0) -> bool:
    """Checks whether the Playwright MCP server (default: port 8932 for VSiN) is reachable and responding."""
    eff_port = port if port is not None else get_configured_playwright_port(8932)
    url = resolve_mcp_url(host=host, port=eff_port, mcp_url=mcp_url)
    candidate_urls = [url]
    for cand_url in candidate_urls:
        cached_sid = _load_cached_session_id(cand_url)
        if cached_sid:
            try:
                pr = requests.post(
                    cand_url,
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                        "mcp-session-id": cached_sid,
                    },
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    timeout=timeout,
                )
                if pr.status_code == 200:
                    return True
            except Exception:
                pass
        try:
            resp = requests.post(
                cand_url,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "betsy-probe", "version": "1.0"},
                    },
                },
                timeout=timeout,
            )
            sid = resp.headers.get("mcp-session-id")
            if resp.status_code == 200 and sid:
                _save_cached_session_id(cand_url, sid)
                try:
                    requests.post(
                        cand_url,
                        headers={
                            "Content-Type": "application/json",
                            "Accept": "application/json, text/event-stream",
                            "mcp-session-id": sid,
                        },
                        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                        timeout=timeout,
                    )
                except Exception:
                    pass
                return True
        except Exception:
            pass
    return False


def connect_playwright_mcp(host: str = DEFAULT_MCP_HOST, port: int | None = None, mcp_url: str | None = None) -> PlaywrightMCPDriver:
    """Connects and returns a PlaywrightMCPDriver instance for the VSiN (headed) server (default port 8932)."""
    eff_port = port if port is not None else get_configured_playwright_port(8932)
    return PlaywrightMCPDriver(mcp_url=mcp_url, host=host, port=eff_port, strict_port=True)


def is_headless_playwright_mcp_available(host: str = DEFAULT_MCP_HOST, port: int = DEFAULT_HEADLESS_MCP_PORT, timeout: float = 3.0) -> bool:
    """Checks whether the Headless Playwright MCP server (port 8931, for non-VSiN scrapers) is reachable."""
    return is_playwright_mcp_available(host=host, port=port, mcp_url=f"http://{host}:{port}/mcp", timeout=timeout)


def connect_headless_playwright_mcp(host: str = DEFAULT_MCP_HOST, port: int = DEFAULT_HEADLESS_MCP_PORT, mcp_url: str | None = None) -> PlaywrightMCPDriver:
    """Connects to the dedicated Headless Playwright MCP server (port 8931, WallSt-Headless profile) for non-VSiN scrapers."""
    eff_url = mcp_url or f"http://{host}:{port}/mcp"
    return PlaywrightMCPDriver(mcp_url=eff_url, host=host, port=port, strict_port=True)
