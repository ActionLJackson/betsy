#!/usr/bin/env python3
"""
User Settings, Auto-Betting Preferences & Exchange API Key Vault (Kalshi V2 + Exchanges).

Provides:
  - Self-service User Settings (`/betsy/settings/` & `/betsy/settings/autobetting/`)
  - Per-user PostgreSQL persistence for Auto-Betting preferences (`sports_user_autobet_settings`)
  - Per-user Exchange credentials & order-mode table (`sports_user_exchange_credentials`)
    storing public API key IDs alongside Fernet-encrypted private keys/secrets
    (private keys are write-only and never echoed back to the browser).
  - Kalshi Trade API v2 client supporting both Ed25519 and RSA-PSS request signing,
    portfolio balance verification (`GET /trade-api/v2/portfolio/balance`),
    market-order-only execution (`POST /trade-api/v2/portfolio/events/orders` with
    `time_in_force="immediate_or_cancel"`), and direct site deep-links for limit orders.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from pathlib import Path
from typing import Any, Optional

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from .models import UserProfile

logger = logging.getLogger(__name__)

_TABLES_LOCK = threading.Lock()
_TABLES_READY = False

KALSHI_PROD_BASE_URL = "https://external-api.kalshi.com"
KALSHI_DEMO_BASE_URL = "https://demo-api.kalshi.co"

ALL_SPORTS = [
    "NFL",
    "NBA",
    "MLB",
    "NHL",
    "NCAAF",
    "NCAAB",
    "UFC / MMA",
    "Soccer",
    "Tennis",
    "WNBA",
    "Golf",
]

ALL_SPORTSBOOKS = [
    "Hard Rock Bet",
    "DraftKings",
    "FanDuel",
    "BetMGM",
    "Caesars",
    "Circa",
    "Pinnacle",
    "BetRivers",
    "ESPN BET",
    "Fanatics",
    "Bovada",
]

# Exchange catalog detailing API market-order support vs direct site limit-order deep-links
EXCHANGE_CATALOG: list[dict[str, Any]] = [
    {
        "slug": "kalshi",
        "name": "Kalshi",
        "region": "US Regulated (CFTC DCM)",
        "api_market_orders": True,
        "auth_scheme": "Ed25519 / RSA-PSS Key Pair",
        "public_key_label": "Kalshi API Key ID (UUID)",
        "public_key_placeholder": "e.g. a9b1c2d3-4e5f-6789-abcd-ef0123456789",
        "secret_label": "Kalshi Private Key (PEM — Ed25519 or RSA)",
        "secret_placeholder": "-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----",
        "limit_site_url": "https://kalshi.com/sports",
        "docs_url": "https://docs.kalshi.com",
        "notes": (
            "V2 `/trade-api/v2/portfolio/events/orders` supports Market Orders via "
            "`immediate_or_cancel` with price cap, plus direct market deep-links for Limit Orders."
        ),
    },
    {
        "slug": "prophetx",
        "name": "ProphetX",
        "region": "US Sweepstakes Exchange",
        "api_market_orders": True,
        "auth_scheme": "Partner API Key + HMAC Secret",
        "public_key_label": "ProphetX Access Key",
        "public_key_placeholder": "ProphetX API Access Key",
        "secret_label": "ProphetX Secret Key (Write-Only)",
        "secret_placeholder": "Paste ProphetX HMAC Secret Key...",
        "limit_site_url": "https://www.getprophetx.co",
        "docs_url": "https://docs.prophetx.co",
        "notes": (
            "Supports Market (`IOC`) orders when provisioned with ProphetX MM/Partner API keys; "
            "otherwise opens ProphetX directly to place a Limit Order."
        ),
    },
    {
        "slug": "polymarket",
        "name": "Polymarket",
        "region": "CLOB Prediction Exchange",
        "api_market_orders": True,
        "auth_scheme": "Wallet Public Address + CLOB API Key/Secret (EIP-712)",
        "public_key_label": "Polygon Wallet / CLOB API Key",
        "public_key_placeholder": "0x... or CLOB API Key UUID",
        "secret_label": "CLOB Secret / Signer Key (Write-Only)",
        "secret_placeholder": "Paste CLOB API Secret...",
        "limit_site_url": "https://polymarket.com/sports",
        "docs_url": "https://docs.polymarket.com",
        "notes": (
            "CLOB supports Market (`FOK`/`FAK`) orders (note: live CLOB order submission also requires "
            "EIP-712 order signatures) + direct event page deep-links for Limit Orders."
        ),
    },
    {
        "slug": "sporttrade",
        "name": "Sporttrade",
        "region": "US Regulated (NJ/CO/IA/AZ/VA)",
        "api_market_orders": False,
        "auth_scheme": "Institutional API Key / Web Deep-Link",
        "public_key_label": "Sporttrade Public Key / Account ID (Optional)",
        "public_key_placeholder": "Optional API Key ID",
        "secret_label": "Sporttrade API Secret (Optional)",
        "secret_placeholder": "Optional API Secret...",
        "limit_site_url": "https://www.getsporttrade.com",
        "docs_url": "https://www.getsporttrade.com",
        "notes": "Retail API keys require institutional approval; defaults to direct site deep-link for Limit Orders.",
    },
    {
        "slug": "novig",
        "name": "Novig",
        "region": "US Peer-to-Peer Exchange",
        "api_market_orders": False,
        "auth_scheme": "Web / App Deep-Link (Public API Pending)",
        "public_key_label": "Novig Public Key / Handle (Optional)",
        "public_key_placeholder": "Optional handle or key ID",
        "secret_label": "Novig API Secret (Optional)",
        "secret_placeholder": "Optional secret...",
        "limit_site_url": "https://www.novig.us",
        "docs_url": "https://www.novig.us",
        "notes": "No public retail order API yet — routes directly to Novig market page for Limit Orders.",
    },
    {
        "slug": "smarkets",
        "name": "Smarkets",
        "region": "International Exchange",
        "api_market_orders": False,
        "auth_scheme": "Session Token / Web Deep-Link",
        "public_key_label": "Smarkets API Key / Client ID (Optional)",
        "public_key_placeholder": "Optional Client ID",
        "secret_label": "Smarkets Token / Secret (Optional)",
        "secret_placeholder": "Optional token...",
        "limit_site_url": "https://smarkets.com/sport",
        "docs_url": "https://docs.smarkets.com",
        "notes": "Supports direct market deep-links for Limit Orders; API market trading restricted to approved market makers.",
    },
    {
        "slug": "matchbook",
        "name": "Matchbook",
        "region": "International Exchange",
        "api_market_orders": True,
        "auth_scheme": "REST API Token / Web Deep-Link",
        "public_key_label": "Matchbook Username / API Key ID",
        "public_key_placeholder": "Optional API identifier",
        "secret_label": "Matchbook API Secret / Token (Write-Only)",
        "secret_placeholder": "Optional API secret...",
        "limit_site_url": "https://www.matchbook.com",
        "docs_url": "https://developers.matchbook.com",
        "notes": "Supports `IOC`/`FOK` market orders via REST API or direct Matchbook market link for Limit Orders.",
    },
]

EXCHANGE_BY_SLUG = {item["slug"]: item for item in EXCHANGE_CATALOG}
EXCHANGE_NAME_TO_SLUG = {item["name"].lower(): item["slug"] for item in EXCHANGE_CATALOG}

DEFAULT_AUTOBET_PREFERENCES: dict[str, Any] = {
    "sports": ["NFL", "NBA", "NHL", "NCAAB", "MLB"],
    "books": ["Hard Rock Bet", "DraftKings", "Circa"],
    "exchanges": ["Kalshi"],
    "betTypes": {
        "side": True,
        "total": True,
        "tt": False,
        "mlMode": "range",  # 'none' | 'any' | 'range'
        "mlMin": "-165",
        "mlMax": "+145",
    },
    "unitSize": 100,
    "boxPref": "Risk",  # 'Risk' | 'To Win'
    "testAmount": 100,
    "exchangeDefaultAction": "market_with_limit_link",  # 'market_with_limit_link' | 'site_limit_only'
    "notifications": {
        "push": True,
        "sms": True,
        "phone": "",
        "winLoss": True,
        "daily": False,
        "weekly": True,
    },
    "isArmed": False,
}


# ---------------------------------------------------------------------------
# Encryption Helpers (Fernet AES-128-CBC + HMAC-SHA256)
# ---------------------------------------------------------------------------

def _get_fernet() -> Fernet:
    """
    Returns a deterministic Fernet cipher derived from `BETSY_CREDENTIALS_KEY`
    (if set) or SHA-256 over `settings.SECRET_KEY` so both Mac Studio Gunicorn
    and Modal replicas sharing `DJANGO_SECRET_KEY` can encrypt/decrypt seamlessly.
    """
    explicit_key = (os.environ.get("BETSY_CREDENTIALS_KEY") or "").strip()
    if explicit_key:
        try:
            return Fernet(explicit_key.encode("utf-8"))
        except Exception:
            pass

    secret_material = (getattr(settings, "SECRET_KEY", "") or "").encode("utf-8")
    digest = hashlib.sha256(b"betsy-exchange-vault-v1:" + secret_material).digest()
    fernet_key = base64.urlsafe_b64encode(digest)
    return Fernet(fernet_key)


def encrypt_exchange_secret(plaintext: str) -> str:
    clean = (plaintext or "").strip()
    if not clean:
        return ""
    token = _get_fernet().encrypt(clean.encode("utf-8"))
    return token.decode("ascii")


def decrypt_exchange_secret(ciphertext: str) -> str:
    clean = (ciphertext or "").strip()
    if not clean:
        return ""
    try:
        raw = _get_fernet().decrypt(clean.encode("ascii"))
        return raw.decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        logger.warning("[AUTOBET-VAULT] Failed to decrypt exchange secret: %s", exc)
        return ""


def mask_public_key_id(key_id: str) -> str:
    clean = (key_id or "").strip()
    if not clean:
        return ""
    if len(clean) <= 10:
        return clean[:3] + "••••" + clean[-2:]
    return f"{clean[:8]}••••{clean[-4:]}"


# ---------------------------------------------------------------------------
# Idempotent PostgreSQL / SQLite Table Initialization
# ---------------------------------------------------------------------------

def ensure_autobet_tables(force: bool = False) -> bool:
    """
    Idempotently creates `sports_user_autobet_settings` and
    `sports_user_exchange_credentials` in PostgreSQL (or SQLite during tests).
    """
    global _TABLES_READY
    if _TABLES_READY and not force:
        return True
    with _TABLES_LOCK:
        if _TABLES_READY and not force:
            return True
        try:
            with connection.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sports_user_autobet_settings (
                        user_id INTEGER PRIMARY KEY REFERENCES auth_user(id) ON DELETE CASCADE,
                        preferences_json TEXT NOT NULL DEFAULT '{}',
                        is_armed BOOLEAN NOT NULL DEFAULT FALSE,
                        updated_at TIMESTAMP NOT NULL
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sports_user_exchange_credentials (
                        id SERIAL PRIMARY KEY,
                        user_id INTEGER NOT NULL REFERENCES auth_user(id) ON DELETE CASCADE,
                        exchange_slug VARCHAR(32) NOT NULL,
                        is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                        execution_mode VARCHAR(32) NOT NULL DEFAULT 'market_only',
                        use_demo BOOLEAN NOT NULL DEFAULT FALSE,
                        public_key_id VARCHAR(255) NOT NULL DEFAULT '',
                        encrypted_secret TEXT NOT NULL DEFAULT '',
                        max_order_usd NUMERIC(10, 2) NOT NULL DEFAULT 250.00,
                        last_verified_at TIMESTAMP NULL,
                        last_verify_status VARCHAR(255) NOT NULL DEFAULT '',
                        updated_at TIMESTAMP NOT NULL,
                        UNIQUE (user_id, exchange_slug)
                    )
                    """
                )
            _TABLES_READY = True
            return True
        except Exception as exc:
            # SQLite fallback in case SERIAL syntax differs in local SQLite test runs
            if "SERIAL" in str(exc).upper() or connection.vendor == "sqlite":
                try:
                    with connection.cursor() as cur:
                        cur.execute(
                            """
                            CREATE TABLE IF NOT EXISTS sports_user_autobet_settings (
                                user_id INTEGER PRIMARY KEY,
                                preferences_json TEXT NOT NULL DEFAULT '{}',
                                is_armed BOOLEAN NOT NULL DEFAULT 0,
                                updated_at TIMESTAMP NOT NULL
                            )
                            """
                        )
                        cur.execute(
                            """
                            CREATE TABLE IF NOT EXISTS sports_user_exchange_credentials (
                                id INTEGER PRIMARY KEY AUTOINCREMENT,
                                user_id INTEGER NOT NULL,
                                exchange_slug VARCHAR(32) NOT NULL,
                                is_enabled BOOLEAN NOT NULL DEFAULT 1,
                                execution_mode VARCHAR(32) NOT NULL DEFAULT 'market_only',
                                use_demo BOOLEAN NOT NULL DEFAULT 0,
                                public_key_id VARCHAR(255) NOT NULL DEFAULT '',
                                encrypted_secret TEXT NOT NULL DEFAULT '',
                                max_order_usd NUMERIC(10, 2) NOT NULL DEFAULT 250.00,
                                last_verified_at TIMESTAMP NULL,
                                last_verify_status VARCHAR(255) NOT NULL DEFAULT '',
                                updated_at TIMESTAMP NOT NULL,
                                UNIQUE (user_id, exchange_slug)
                            )
                            """
                        )
                    _TABLES_READY = True
                    return True
                except Exception as inner_exc:
                    logger.warning("[AUTOBET] SQLite fallback DDL failed: %s", inner_exc)
                    return False
            logger.warning("[AUTOBET] Could not initialize autobet tables: %s", exc)
            return False


def _run_with_table_retry(fn):
    """Re-runs DDL once if a test transaction rolled back the table."""
    ensure_autobet_tables()
    try:
        return fn()
    except Exception as exc:
        msg = str(exc).lower()
        if "does not exist" in msg or "no such table" in msg:
            ensure_autobet_tables(force=True)
            return fn()
        raise


# ---------------------------------------------------------------------------
# Validation & Persistence Helpers
# ---------------------------------------------------------------------------

def validate_american_odds_str(val: Any) -> Optional[int]:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    if not re.match(r"^[+-]?\d+$", s):
        return None
    n = int(s)
    if -99 <= n <= 99:
        return None
    if n < -10000 or n > 10000:
        return None
    return n


def format_american_odds(n: int) -> str:
    return f"+{n}" if n > 0 else str(n)


def sanitize_autobet_preferences(raw: dict[str, Any], fallback_phone: str = "") -> dict[str, Any]:
    prefs = json.loads(json.dumps(DEFAULT_AUTOBET_PREFERENCES))
    if not isinstance(raw, dict):
        if fallback_phone:
            prefs["notifications"]["phone"] = fallback_phone
        return prefs

    if isinstance(raw.get("sports"), list):
        valid_sports = [s for s in raw["sports"] if s in ALL_SPORTS]
        prefs["sports"] = valid_sports

    if isinstance(raw.get("books"), list):
        valid_books = [b for b in raw["books"] if b in ALL_SPORTSBOOKS]
        prefs["books"] = valid_books

    if isinstance(raw.get("exchanges"), list):
        valid_exchanges = []
        for ex in raw["exchanges"]:
            ex_str = str(ex).strip()
            slug = EXCHANGE_NAME_TO_SLUG.get(ex_str.lower()) or (ex_str.lower() if ex_str.lower() in EXCHANGE_BY_SLUG else None)
            if slug:
                canon_name = EXCHANGE_BY_SLUG[slug]["name"]
                if canon_name not in valid_exchanges:
                    valid_exchanges.append(canon_name)
        prefs["exchanges"] = valid_exchanges

    bt = raw.get("betTypes")
    if isinstance(bt, dict):
        prefs["betTypes"]["side"] = bool(bt.get("side", True))
        prefs["betTypes"]["total"] = bool(bt.get("total", True))
        prefs["betTypes"]["tt"] = bool(bt.get("tt", False))
        ml_mode = str(bt.get("mlMode") or "range").strip().lower()
        if ml_mode not in ("none", "any", "range"):
            ml_mode = "range"
        prefs["betTypes"]["mlMode"] = ml_mode

        min_n = validate_american_odds_str(bt.get("mlMin"))
        max_n = validate_american_odds_str(bt.get("mlMax"))
        if min_n is not None:
            prefs["betTypes"]["mlMin"] = format_american_odds(min_n)
        if max_n is not None:
            prefs["betTypes"]["mlMax"] = format_american_odds(max_n)

    try:
        unit_val = float(raw.get("unitSize", 100))
        prefs["unitSize"] = max(1, min(50000, round(unit_val, 2)))
    except (TypeError, ValueError):
        pass

    box_pref = str(raw.get("boxPref") or "Risk").strip()
    prefs["boxPref"] = "To Win" if box_pref == "To Win" else "Risk"

    try:
        test_val = float(raw.get("testAmount", prefs["unitSize"]))
        prefs["testAmount"] = max(1, min(50000, round(test_val, 2)))
    except (TypeError, ValueError):
        prefs["testAmount"] = prefs["unitSize"]

    ex_action = str(raw.get("exchangeDefaultAction") or "market_with_limit_link").strip()
    if ex_action in ("market_with_limit_link", "site_limit_only"):
        prefs["exchangeDefaultAction"] = ex_action

    notif = raw.get("notifications")
    if isinstance(notif, dict):
        prefs["notifications"]["push"] = bool(notif.get("push", True))
        prefs["notifications"]["sms"] = bool(notif.get("sms", True))
        phone_str = str(notif.get("phone") if notif.get("phone") is not None else fallback_phone).strip()[:32]
        prefs["notifications"]["phone"] = phone_str
        prefs["notifications"]["winLoss"] = bool(notif.get("winLoss", True))
        prefs["notifications"]["daily"] = bool(notif.get("daily", False))
        prefs["notifications"]["weekly"] = bool(notif.get("weekly", True))
    elif fallback_phone and not prefs["notifications"]["phone"]:
        prefs["notifications"]["phone"] = fallback_phone

    prefs["isArmed"] = bool(raw.get("isArmed", False))
    return prefs


def load_user_autobet_preferences(user) -> dict[str, Any]:
    profile, _ = UserProfile.objects.get_or_create(
        user=user,
        defaults={"role": "ADMIN" if (user.is_superuser or user.is_staff) else "FREE"},
    )
    fallback_phone = (profile.phone_number or "").strip()

    def _fetch():
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT preferences_json, is_armed
                FROM sports_user_autobet_settings
                WHERE user_id = %s
                """,
                [user.id],
            )
            return cur.fetchone()

    row = _run_with_table_retry(_fetch)
    if not row:
        return sanitize_autobet_preferences({}, fallback_phone=fallback_phone)

    raw_json, is_armed = row
    try:
        parsed = json.loads(raw_json or "{}")
    except Exception:
        parsed = {}
    parsed["isArmed"] = bool(is_armed)
    return sanitize_autobet_preferences(parsed, fallback_phone=fallback_phone)


def save_user_autobet_preferences(user, raw_prefs: dict[str, Any]) -> dict[str, Any]:
    profile, _ = UserProfile.objects.get_or_create(
        user=user,
        defaults={"role": "ADMIN" if (user.is_superuser or user.is_staff) else "FREE"},
    )
    clean_prefs = sanitize_autobet_preferences(raw_prefs, fallback_phone=profile.phone_number or "")
    now = datetime.utcnow()
    payload_str = json.dumps(clean_prefs)
    is_armed = bool(clean_prefs.get("isArmed", False))

    def _upsert():
        with connection.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sports_user_autobet_settings (user_id, preferences_json, is_armed, updated_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (user_id) DO UPDATE SET
                    preferences_json = EXCLUDED.preferences_json,
                    is_armed = EXCLUDED.is_armed,
                    updated_at = EXCLUDED.updated_at
                """,
                [user.id, payload_str, is_armed, now],
            )

    _run_with_table_retry(_upsert)

    # Sync SMS phone number to UserProfile if provided
    new_phone = (clean_prefs.get("notifications", {}).get("phone") or "").strip()
    if new_phone and new_phone != (profile.phone_number or ""):
        profile.phone_number = new_phone[:20]
        profile.save(update_fields=["phone_number"])

    return clean_prefs


def load_user_exchange_accounts(user) -> dict[str, dict[str, Any]]:
    """
    Returns safe, browser-serializable metadata per exchange (NEVER returns decrypted
    or encrypted private key material — only `has_secret: bool` and masked/public key ID).
    """
    def _fetch():
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT exchange_slug, is_enabled, execution_mode, use_demo,
                       public_key_id, encrypted_secret, max_order_usd,
                       last_verified_at, last_verify_status, updated_at
                FROM sports_user_exchange_credentials
                WHERE user_id = %s
                """,
                [user.id],
            )
            return cur.fetchall()

    rows = _run_with_table_retry(_fetch) or []
    by_slug: dict[str, dict[str, Any]] = {}
    for (
        slug,
        is_enabled,
        execution_mode,
        use_demo,
        public_key_id,
        encrypted_secret,
        max_order_usd,
        last_verified_at,
        last_verify_status,
        updated_at,
    ) in rows:
        by_slug[slug] = {
            "slug": slug,
            "is_enabled": bool(is_enabled),
            "execution_mode": execution_mode or "market_only",
            "use_demo": bool(use_demo),
            "public_key_id": public_key_id or "",
            "public_key_masked": mask_public_key_id(public_key_id or ""),
            "has_secret": bool((encrypted_secret or "").strip()),
            "max_order_usd": float(max_order_usd if max_order_usd is not None else 250.0),
            "last_verified_at": last_verified_at.strftime("%Y-%m-%d %H:%M UTC") if last_verified_at else None,
            "last_verify_status": last_verify_status or "",
            "updated_at": updated_at.strftime("%Y-%m-%d %H:%M UTC") if updated_at else None,
        }

    result: dict[str, dict[str, Any]] = {}
    for item in EXCHANGE_CATALOG:
        slug = item["slug"]
        saved = by_slug.get(slug, {})
        default_mode = "market_only" if item["api_market_orders"] else "site_limit_only"
        result[slug] = {
            "slug": slug,
            "name": item["name"],
            "region": item["region"],
            "api_market_orders": item["api_market_orders"],
            "auth_scheme": item["auth_scheme"],
            "public_key_label": item["public_key_label"],
            "public_key_placeholder": item["public_key_placeholder"],
            "secret_label": item["secret_label"],
            "secret_placeholder": item["secret_placeholder"],
            "limit_site_url": item["limit_site_url"],
            "docs_url": item["docs_url"],
            "notes": item["notes"],
            "is_enabled": saved.get("is_enabled", slug == "kalshi"),
            "execution_mode": saved.get("execution_mode", default_mode),
            "use_demo": saved.get("use_demo", False),
            "public_key_id": saved.get("public_key_id", ""),
            "public_key_masked": saved.get("public_key_masked", ""),
            "has_secret": saved.get("has_secret", False),
            "max_order_usd": saved.get("max_order_usd", 250.0),
            "last_verified_at": saved.get("last_verified_at"),
            "last_verify_status": saved.get("last_verify_status", ""),
        }
    return result


def get_decrypted_exchange_credentials(user, exchange_slug: str) -> Optional[dict[str, Any]]:
    """Server-side-only helper returning decrypted credentials for execution/verification."""
    slug = (exchange_slug or "").strip().lower()
    if slug not in EXCHANGE_BY_SLUG:
        return None

    def _fetch():
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT is_enabled, execution_mode, use_demo, public_key_id, encrypted_secret, max_order_usd
                FROM sports_user_exchange_credentials
                WHERE user_id = %s AND exchange_slug = %s
                """,
                [user.id, slug],
            )
            return cur.fetchone()

    row = _run_with_table_retry(_fetch)
    if not row:
        return None

    is_enabled, execution_mode, use_demo, public_key_id, encrypted_secret, max_order_usd = row
    return {
        "exchange_slug": slug,
        "is_enabled": bool(is_enabled),
        "execution_mode": execution_mode or "market_only",
        "use_demo": bool(use_demo),
        "public_key_id": (public_key_id or "").strip(),
        "private_secret": decrypt_exchange_secret(encrypted_secret or ""),
        "max_order_usd": float(max_order_usd if max_order_usd is not None else 250.0),
    }


def upsert_user_exchange_credential(
    user,
    exchange_slug: str,
    *,
    is_enabled: bool = True,
    execution_mode: str = "market_only",
    use_demo: bool = False,
    public_key_id: Optional[str] = None,
    raw_secret: Optional[str] = None,
    clear_secret: bool = False,
    max_order_usd: float = 250.0,
) -> dict[str, Any]:
    slug = (exchange_slug or "").strip().lower()
    if slug not in EXCHANGE_BY_SLUG:
        raise ValueError(f"Unsupported exchange '{exchange_slug}'.")

    meta = EXCHANGE_BY_SLUG[slug]
    mode = execution_mode if execution_mode in ("market_only", "site_limit_only") else (
        "market_only" if meta["api_market_orders"] else "site_limit_only"
    )
    if not meta["api_market_orders"]:
        mode = "site_limit_only"

    capped_max = max(5.0, min(25000.0, round(float(max_order_usd or 250.0), 2)))
    now = datetime.utcnow()

    existing = get_decrypted_exchange_credentials(user, slug)
    final_pub = (public_key_id.strip()[:255] if public_key_id is not None else (existing["public_key_id"] if existing else ""))

    if clear_secret:
        final_enc_secret = ""
    elif raw_secret is not None and raw_secret.strip():
        secret_clean = raw_secret.strip()
        if slug == "kalshi":
            # Validate PEM key parses cleanly before storing!
            load_kalshi_private_key(secret_clean)
        final_enc_secret = encrypt_exchange_secret(secret_clean)
    else:
        # Keep existing encrypted secret untouched
        def _fetch_enc():
            with connection.cursor() as cur:
                cur.execute(
                    "SELECT encrypted_secret FROM sports_user_exchange_credentials WHERE user_id = %s AND exchange_slug = %s",
                    [user.id, slug],
                )
                r = cur.fetchone()
                return r[0] if r else ""

        final_enc_secret = _run_with_table_retry(_fetch_enc)

    def _upsert():
        with connection.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sports_user_exchange_credentials (
                    user_id, exchange_slug, is_enabled, execution_mode, use_demo,
                    public_key_id, encrypted_secret, max_order_usd, last_verify_status, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_id, exchange_slug) DO UPDATE SET
                    is_enabled = EXCLUDED.is_enabled,
                    execution_mode = EXCLUDED.execution_mode,
                    use_demo = EXCLUDED.use_demo,
                    public_key_id = EXCLUDED.public_key_id,
                    encrypted_secret = EXCLUDED.encrypted_secret,
                    max_order_usd = EXCLUDED.max_order_usd,
                    updated_at = EXCLUDED.updated_at
                """,
                [
                    user.id,
                    slug,
                    bool(is_enabled),
                    mode,
                    bool(use_demo),
                    final_pub,
                    final_enc_secret,
                    capped_max,
                    "",
                    now,
                ],
            )

    _run_with_table_retry(_upsert)
    return load_user_exchange_accounts(user)[slug]


def _record_exchange_verify_status(user, slug: str, status_msg: str) -> None:
    now = datetime.utcnow()

    def _upd():
        with connection.cursor() as cur:
            cur.execute(
                """
                UPDATE sports_user_exchange_credentials
                SET last_verified_at = %s, last_verify_status = %s, updated_at = %s
                WHERE user_id = %s AND exchange_slug = %s
                """,
                [now, status_msg[:255], now, user.id, slug],
            )

    _run_with_table_retry(_upd)


# ---------------------------------------------------------------------------
# Kalshi Trade API v2 Signing, Market Order (IOC) & Limit Deep-Link Helpers
# ---------------------------------------------------------------------------

def load_kalshi_private_key(pem_text: str):
    """
    Loads a Kalshi PEM private key supporting both Ed25519 (recommended by Kalshi)
    and RSA-PSS (legacy/standard Kalshi RSA keys).
    """
    normalized = (pem_text or "").strip()
    if "\\n" in normalized and "\n" not in normalized:
        normalized = normalized.replace("\\n", "\n")
    try:
        key = serialization.load_pem_private_key(normalized.encode("utf-8"), password=None)
    except Exception as exc:
        raise ValueError("Invalid PEM private key format. Paste the full -----BEGIN PRIVATE KEY----- block.") from exc

    if not isinstance(key, (ed25519.Ed25519PrivateKey, rsa.RSAPrivateKey)):
        raise ValueError("Unsupported key algorithm. Kalshi requires an Ed25519 or RSA private key.")
    return key


def sign_kalshi_v2_request(
    private_key_pem: str,
    timestamp_ms: str,
    method: str,
    path_with_optional_query: str,
) -> str:
    """
    Generates `KALSHI-ACCESS-SIGNATURE` Base64 string over:
        `f"{timestamp_ms}{METHOD.upper()}{path_without_query}"`
    Supports both Ed25519 and RSA-PSS (SHA-256, MGF1(SHA-256), salt=DIGEST_LENGTH).
    """
    key = load_kalshi_private_key(private_key_pem)
    clean_path = urllib.parse.urlsplit(path_with_optional_query).path
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    payload = f"{timestamp_ms}{method.upper()}{clean_path}".encode("utf-8")

    if isinstance(key, ed25519.Ed25519PrivateKey):
        sig = key.sign(payload)
    else:
        sig = key.sign(
            payload,
            padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.DIGEST_LENGTH,
            ),
            hashes.SHA256(),
        )
    return base64.b64encode(sig).decode("ascii")


def build_kalshi_auth_headers(
    api_key_id: str,
    private_key_pem: str,
    method: str,
    path: str,
    timestamp_ms: Optional[str] = None,
) -> dict[str, str]:
    ts = timestamp_ms or str(int(time.time() * 1000))
    signature = sign_kalshi_v2_request(private_key_pem, ts, method, path)
    return {
        "KALSHI-ACCESS-KEY": api_key_id.strip(),
        "KALSHI-ACCESS-TIMESTAMP": ts,
        "KALSHI-ACCESS-SIGNATURE": signature,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "BetsyAutoBet/2.0 (+https://gpt-bet.com)",
    }


def build_kalshi_limit_order_url(
    ticker: str = "",
    event_ticker: str = "",
    series_ticker: str = "",
) -> str:
    """
    Builds a direct Kalshi web URL where the user can place or manage a resting Limit Order.
    Format: `https://kalshi.com/markets/{series_ticker.lower()}/{event_ticker.lower()}`
    """
    t = (ticker or "").strip()
    ev = (event_ticker or "").strip()
    sr = (series_ticker or "").strip()

    if not sr and ev and "-" in ev:
        sr = ev.split("-", 1)[0]
    if not sr and t and "-" in t:
        sr = t.split("-", 1)[0]
    if not ev and t and "-" in t:
        parts = t.split("-")
        if len(parts) >= 2:
            ev = "-".join(parts[:-1])

    if sr and ev:
        return f"https://kalshi.com/markets/{sr.lower()}/{ev.lower()}"
    if sr:
        return f"https://kalshi.com/markets/{sr.lower()}"
    if t:
        return f"https://kalshi.com/markets?search={urllib.parse.quote(t)}"
    return "https://kalshi.com/sports"


def build_exchange_limit_order_url(
    exchange_slug: str,
    ticker: str = "",
    event_ticker: str = "",
    series_ticker: str = "",
    query: str = "",
) -> str:
    slug = (exchange_slug or "kalshi").strip().lower()
    if slug == "kalshi":
        return build_kalshi_limit_order_url(ticker=ticker, event_ticker=event_ticker, series_ticker=series_ticker)
    meta = EXCHANGE_BY_SLUG.get(slug)
    if not meta:
        return "https://kalshi.com/sports"
    base_url = meta["limit_site_url"]
    if query and slug == "polymarket":
        return f"https://polymarket.com/markets?_q={urllib.parse.quote(query)}"
    return base_url


def build_kalshi_v2_market_order_payload(
    *,
    ticker: str,
    yes_or_no: str = "yes",
    stake_usd: float = 100.0,
    max_price_dollars: float = 0.99,
    max_order_usd: float = 250.0,
    client_order_id: Optional[str] = None,
) -> dict[str, Any]:
    """
    Builds a Kalshi V2 Market Order payload for `POST /trade-api/v2/portfolio/events/orders`.

    In Kalshi V2:
      - Legacy `/trade-api/v2/portfolio/orders` is retired (`410 Gone`); all orders go to
        `/trade-api/v2/portfolio/events/orders` with `side: "bid" | "ask"`, fixed-point decimal
        strings (`count`, `price`), and `time_in_force: "immediate_or_cancel"` for market orders.
      - Buying YES at market = `side="bid"` on the YES contract with `time_in_force="immediate_or_cancel"`
        and `price` capped at `max_price_dollars` (sweeps resting liquidity up to the cap and
        immediately cancels any unfilled remainder so no resting limit order is left behind).
      - Buying NO on a binary market = `side="ask"` on the YES contract (`1 - no_max_price` floor)
        OR `side="bid"` on the outcome's dedicated ticker. Here we require the outcome's market
        `ticker` and buy (`side="bid"`) if `yes_or_no == "yes"`, or sell (`side="ask"`) if `"no"`.
    """
    clean_ticker = (ticker or "").strip().upper()
    if not clean_ticker:
        raise ValueError("Kalshi market `ticker` is required.")

    effective_usd = Decimal(str(min(float(stake_usd), float(max_order_usd))))
    if effective_usd <= Decimal("0"):
        raise ValueError("Order stake USD must be greater than $0.")

    cap_dec = Decimal(str(max_price_dollars)).quantize(Decimal("0.01"))
    if cap_dec < Decimal("0.01") or cap_dec > Decimal("0.99"):
        raise ValueError("Kalshi contract price cap must be between $0.01 and $0.99.")

    side_norm = (yes_or_no or "yes").strip().lower()
    if side_norm in ("yes", "bid", "buy"):
        v2_side = "bid"
        unit_cost = cap_dec
        limit_price_str = f"{cap_dec:.2f}"
    elif side_norm in ("no", "ask", "sell"):
        v2_side = "ask"
        unit_cost = cap_dec
        floor_price = (Decimal("1.00") - cap_dec).quantize(Decimal("0.01"))
        floor_price = max(Decimal("0.01"), min(Decimal("0.99"), floor_price))
        limit_price_str = f"{floor_price:.2f}"
    else:
        raise ValueError("`yes_or_no` must be 'yes' or 'no'.")

    contracts = (effective_usd / unit_cost).quantize(Decimal("1"), rounding=ROUND_DOWN)
    if contracts < Decimal("1"):
        contracts = Decimal("1")

    return {
        "ticker": clean_ticker,
        "client_order_id": client_order_id or str(uuid.uuid4()),
        "side": v2_side,
        "count": f"{contracts:.2f}",
        "price": limit_price_str,
        "time_in_force": "immediate_or_cancel",
        "self_trade_prevention_type": "taker_at_cross",
    }


def execute_kalshi_v2_request(
    *,
    api_key_id: str,
    private_key_pem: str,
    method: str,
    path: str,
    body: Optional[dict[str, Any]] = None,
    use_demo: bool = False,
    timeout_sec: float = 10.0,
) -> tuple[int, dict[str, Any]]:
    base_url = KALSHI_DEMO_BASE_URL if use_demo else KALSHI_PROD_BASE_URL
    headers = build_kalshi_auth_headers(api_key_id, private_key_pem, method, path)
    data_bytes = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url=f"{base_url}{path}",
        data=data_bytes,
        headers=headers,
        method=method.upper(),
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as http_err:
        raw = http_err.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(raw) if raw else {"error": http_err.reason}
        except Exception:
            err_json = {"error": raw[:300] or str(http_err.reason)}
        return http_err.code, err_json


# ---------------------------------------------------------------------------
# Feed Status Helper (Wired to Real Betsy Source Freshness)
# ---------------------------------------------------------------------------

def _resolve_live_feed_guardrail() -> dict[str, str]:
    try:
        from .views import _load_source_feed_freshness
        freshness = _load_source_feed_freshness(is_public_paid=False)
        stale_count = 0
        total_checked = 0
        if isinstance(freshness, dict):
            feeds = freshness.get("feeds") or freshness.get("sources") or []
            if isinstance(feeds, list):
                for f in feeds:
                    if isinstance(f, dict):
                        total_checked += 1
                        st = str(f.get("status") or f.get("state") or "").lower()
                        if st in ("down", "error", "critical"):
                            return {"code": "down", "label": "DOWN — DO NOT TRUST"}
                        if st in ("stale", "slow", "warn", "warning"):
                            stale_count += 1
        if total_checked > 0 and stale_count >= max(2, total_checked // 2):
            return {"code": "slow", "label": "SLOW"}
    except Exception:
        pass
    return {"code": "humming", "label": "HUMMING"}


# ---------------------------------------------------------------------------
# Views & JSON API Endpoints
# ---------------------------------------------------------------------------

@login_required
def user_settings_view(request, default_tab: str = "account"):
    """
    Unified User Settings page (`/betsy/settings/` & `/betsy/settings/autobetting/`).
    Supports tabs:
      - `account`: Profile email, SMS phone number & carrier gateway, password link
      - `autobetting`: Full Auto-Bet Preferences, Exchange API Key Vault, Execution Launchpad,
        Live In-Play Terminal (with Gemini Live Co-Pilot), and Weekly Performance Report.
    """
    from .views import CARRIER_CHOICES

    user = request.user
    profile, _ = UserProfile.objects.get_or_create(
        user=user,
        defaults={"role": "ADMIN" if (user.is_superuser or user.is_staff) else "FREE"},
    )

    if request.method == "POST" and request.POST.get("form_type") == "account_profile":
        new_email = (request.POST.get("email") or "").strip()[:254]
        new_phone = (request.POST.get("phone_number") or "").strip()[:20]
        new_carrier = (request.POST.get("phone_carrier") or "google_voice").strip().lower()
        valid_carriers = {c[0] for c in CARRIER_CHOICES}
        if new_carrier not in valid_carriers:
            new_carrier = "google_voice"

        user.email = new_email
        user.save(update_fields=["email"])

        profile.phone_number = new_phone
        profile.phone_carrier = new_carrier
        profile.save(update_fields=["phone_number", "phone_carrier"])

        # Keep autobet SMS phone synced as well
        prefs = load_user_autobet_preferences(user)
        if new_phone:
            prefs["notifications"]["phone"] = new_phone
            save_user_autobet_preferences(user, prefs)

        messages.success(request, "Account contact & SMS gateway settings saved.")
        return redirect("user_settings")

    requested_tab = (request.GET.get("tab") or default_tab or "account").strip().lower()
    if requested_tab not in ("account", "autobetting"):
        requested_tab = "autobetting"

    autobet_prefs = load_user_autobet_preferences(user)
    exchange_accounts = load_user_exchange_accounts(user)
    feed_guardrail = _resolve_live_feed_guardrail()

    context = {
        "active_settings_tab": requested_tab,
        "profile": profile,
        "carrier_choices": CARRIER_CHOICES,
        "autobet_prefs_json": json.dumps(autobet_prefs),
        "exchange_accounts_json": json.dumps(exchange_accounts),
        "exchange_catalog_json": json.dumps(EXCHANGE_CATALOG),
        "all_sports_json": json.dumps(ALL_SPORTS),
        "all_books_json": json.dumps(ALL_SPORTSBOOKS),
        "feed_guardrail": feed_guardrail,
    }
    return render(request, "sports/user_settings.html", context)


@login_required
def user_autobetting_settings_view(request):
    return user_settings_view(request, default_tab="autobetting")


@login_required
@require_POST
def api_save_autobet_preferences(request):
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}") if request.body else {}
    except Exception:
        return JsonResponse({"ok": False, "error": "Invalid JSON payload."}, status=400)

    saved = save_user_autobet_preferences(request.user, payload)
    return JsonResponse({
        "ok": True,
        "preferences": saved,
        "saved_at": datetime.utcnow().strftime("%H:%M:%S UTC"),
    })


@login_required
@require_POST
def api_save_exchange_credential(request):
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}") if request.body else {}
    except Exception:
        return JsonResponse({"ok": False, "error": "Invalid JSON payload."}, status=400)

    slug = (payload.get("exchange_slug") or "").strip().lower()
    if slug not in EXCHANGE_BY_SLUG:
        return JsonResponse({"ok": False, "error": f"Unknown exchange '{slug}'."}, status=400)

    try:
        updated = upsert_user_exchange_credential(
            request.user,
            slug,
            is_enabled=bool(payload.get("is_enabled", True)),
            execution_mode=str(payload.get("execution_mode") or "market_only").strip(),
            use_demo=bool(payload.get("use_demo", False)),
            public_key_id=payload.get("public_key_id"),
            raw_secret=payload.get("raw_secret"),
            clear_secret=bool(payload.get("clear_secret", False)),
            max_order_usd=float(payload.get("max_order_usd", 250.0)),
        )
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    return JsonResponse({
        "ok": True,
        "exchange": updated,
        "exchange_accounts": load_user_exchange_accounts(request.user),
    })


@login_required
@require_POST
def api_verify_exchange_credential(request):
    """
    Verifies stored credentials against Kalshi V2 (`GET /trade-api/v2/portfolio/balance`)
    using signed `KALSHI-ACCESS-*` headers, without ever exposing the private key.
    """
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}") if request.body else {}
    except Exception:
        payload = {}

    slug = (payload.get("exchange_slug") or "kalshi").strip().lower()
    creds = get_decrypted_exchange_credentials(request.user, slug)
    if not creds or not creds["public_key_id"] or not creds["private_secret"]:
        return JsonResponse(
            {
                "ok": False,
                "error": f"Save both your {EXCHANGE_BY_SLUG.get(slug, {}).get('name', slug)} Key ID and Private Key first.",
            },
            status=400,
        )

    if slug != "kalshi":
        status_text = f"Encrypted credentials stored ({mask_public_key_id(creds['public_key_id'])})"
        _record_exchange_verify_status(request.user, slug, status_text)
        return JsonResponse({
            "ok": True,
            "message": status_text,
            "exchange": load_user_exchange_accounts(request.user)[slug],
        })

    try:
        key_obj = load_kalshi_private_key(creds["private_secret"])
        key_type = "Ed25519" if isinstance(key_obj, ed25519.Ed25519PrivateKey) else "RSA-PSS"
        http_status, resp_data = execute_kalshi_v2_request(
            api_key_id=creds["public_key_id"],
            private_key_pem=creds["private_secret"],
            method="GET",
            path="/trade-api/v2/portfolio/balance",
            use_demo=creds["use_demo"],
        )
    except Exception as exc:
        err_msg = f"Connection error: {exc}"
        _record_exchange_verify_status(request.user, slug, err_msg)
        return JsonResponse({"ok": False, "error": err_msg}, status=502)

    if 200 <= http_status < 300:
        # Kalshi balance is returned in cents (`balance`) or fixed-point dollars (`balance_dollars`)
        bal_dollars = resp_data.get("balance_dollars")
        if bal_dollars is None and isinstance(resp_data.get("balance"), (int, float)):
            bal_dollars = f"{resp_data['balance'] / 100.0:.2f}"
        env_lbl = "DEMO" if creds["use_demo"] else "PROD"
        status_msg = f"Verified ({env_lbl} · {key_type}) — Balance: ${bal_dollars or '0.00'}"
        _record_exchange_verify_status(request.user, slug, status_msg)
        return JsonResponse({
            "ok": True,
            "status_code": http_status,
            "key_algorithm": key_type,
            "balance_dollars": bal_dollars or "0.00",
            "message": status_msg,
            "exchange": load_user_exchange_accounts(request.user)[slug],
        })

    err_detail = resp_data.get("message") or resp_data.get("error") or f"HTTP {http_status}"
    if isinstance(err_detail, dict):
        err_detail = err_detail.get("message") or err_detail.get("code") or json.dumps(err_detail)
    fail_msg = f"Auth failed (HTTP {http_status}): {str(err_detail)[:140]}"
    _record_exchange_verify_status(request.user, slug, fail_msg)
    return JsonResponse({"ok": False, "status_code": http_status, "error": fail_msg}, status=400)


@login_required
@require_POST
def api_kalshi_market_order(request):
    """
    Places a Kalshi V2 Market Order (`immediate_or_cancel`) OR returns a signed-ready
    dry-run preview + direct Kalshi site URL for placing a Limit Order.
    """
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}") if request.body else {}
    except Exception:
        return JsonResponse({"ok": False, "error": "Invalid JSON payload."}, status=400)

    ticker = (payload.get("ticker") or "KXNBAGAME-26DEC02BOSMIA-BOS").strip().upper()
    event_ticker = (payload.get("event_ticker") or "").strip().upper()
    series_ticker = (payload.get("series_ticker") or "").strip().upper()
    yes_or_no = (payload.get("yes_or_no") or "yes").strip().lower()
    dry_run = bool(payload.get("dry_run", True))

    try:
        stake_usd = float(payload.get("stake_usd", 100.0))
        max_price_dollars = float(payload.get("max_price_dollars", 0.65))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Invalid numeric stake or price cap."}, status=400)

    creds = get_decrypted_exchange_credentials(request.user, "kalshi")
    max_cap_usd = creds["max_order_usd"] if creds else 250.0
    limit_url = build_kalshi_limit_order_url(ticker=ticker, event_ticker=event_ticker, series_ticker=series_ticker)

    try:
        order_body = build_kalshi_v2_market_order_payload(
            ticker=ticker,
            yes_or_no=yes_or_no,
            stake_usd=stake_usd,
            max_price_dollars=max_price_dollars,
            max_order_usd=max_cap_usd,
        )
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc), "limit_order_url": limit_url}, status=400)

    if dry_run:
        return JsonResponse({
            "ok": True,
            "dry_run": True,
            "endpoint": f"{KALSHI_DEMO_BASE_URL if (creds and creds['use_demo']) else KALSHI_PROD_BASE_URL}/trade-api/v2/portfolio/events/orders",
            "order_payload": order_body,
            "has_saved_credentials": bool(creds and creds["public_key_id"] and creds["private_secret"]),
            "execution_mode": creds["execution_mode"] if creds else "site_limit_only",
            "limit_order_url": limit_url,
        })

    # Live execution guardrails
    feed_state = _resolve_live_feed_guardrail()
    if feed_state["code"] == "down":
        return JsonResponse(
            {"ok": False, "error": "Feed guardrail locked (`DOWN — DO NOT TRUST`). Market order blocked.", "limit_order_url": limit_url},
            status=409,
        )

    if not creds or not creds["is_enabled"]:
        return JsonResponse(
            {"ok": False, "error": "Kalshi auto-betting is not enabled on your account.", "limit_order_url": limit_url},
            status=400,
        )

    if creds["execution_mode"] == "site_limit_only":
        return JsonResponse(
            {
                "ok": False,
                "redirect_to_site": True,
                "error": "Your Kalshi mode is set to 'Open Site for Limit Order Only'.",
                "limit_order_url": limit_url,
            },
            status=200,
        )

    if not creds["public_key_id"] or not creds["private_secret"]:
        return JsonResponse(
            {"ok": False, "error": "Missing Kalshi API Key ID or Private Key in your settings.", "limit_order_url": limit_url},
            status=400,
        )

    http_status, resp_data = execute_kalshi_v2_request(
        api_key_id=creds["public_key_id"],
        private_key_pem=creds["private_secret"],
        method="POST",
        path="/trade-api/v2/portfolio/events/orders",
        body=order_body,
        use_demo=creds["use_demo"],
    )
    if 200 <= http_status < 300:
        return JsonResponse({
            "ok": True,
            "dry_run": False,
            "status_code": http_status,
            "order_payload": order_body,
            "kalshi_response": resp_data,
            "limit_order_url": limit_url,
        })

    err_detail = resp_data.get("message") or resp_data.get("error") or f"HTTP {http_status}"
    return JsonResponse({
        "ok": False,
        "status_code": http_status,
        "error": f"Kalshi order rejected: {err_detail}",
        "limit_order_url": limit_url,
    }, status=400)
