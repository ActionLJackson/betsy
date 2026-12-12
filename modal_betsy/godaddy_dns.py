#!/usr/bin/env python3
"""
modal_betsy/godaddy_dns.py
==========================
Updates GoDaddy DNS records for Betsy (e.g. `betsy.gpt-bet.com`) to point cleanly
at your Modal custom-domain CNAME target (or a fresh clean web host IP), and removes
stale A records pointing at compromised infrastructure.

Dry-run by default; pass `--apply` to execute API changes.

Required environment variables (only when using `--apply` or `--show`):
    GODADDY_API_KEY
    GODADDY_API_SECRET

Examples:
    # Preview CNAME update to Modal custom domain target
    python3 modal_betsy/godaddy_dns.py --domain gpt-bet.com --name betsy \
        --cname <your-modal-cname-target>.modal.run

    # Apply CNAME + optional TXT domain-ownership verification record
    python3 modal_betsy/godaddy_dns.py --domain gpt-bet.com --name betsy \
        --cname <your-modal-cname-target>.modal.run \
        --txt-name _modal-challenge.betsy --txt-value <token> --apply

    # Point at a fresh clean server IP (A record)
    python3 modal_betsy/godaddy_dns.py --domain gpt-bet.com --name betsy \
        --a-ip <new-clean-ip> --apply
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

GODADDY_API_BASE = os.environ.get("GODADDY_API_BASE", "https://api.godaddy.com/v1").rstrip("/")


def _api_request(
    method: str,
    path: str,
    api_key: str,
    api_secret: str,
    payload: Any | None = None,
) -> tuple[int, Any]:
    url = f"{GODADDY_API_BASE}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"sso-key {api_key}:{api_secret}",
        "Accept": "application/json",
        "User-Agent": "betsy-godaddy-dns/1.0",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GoDaddy API {method} {path} failed (HTTP {exc.code}): {err_body}") from exc


def build_dns_plan(
    domain: str,
    name: str,
    cname: str | None = None,
    a_ip: str | None = None,
    ttl: int = 600,
    txt_name: str | None = None,
    txt_value: str | None = None,
) -> list[dict[str, Any]]:
    """Builds an ordered list of GoDaddy DNS API operations."""
    if bool(cname) == bool(a_ip):
        raise ValueError("Specify exactly one of --cname or --a-ip.")
    ttl = max(600, int(ttl))  # GoDaddy enforces 600s minimum TTL
    ops: list[dict[str, Any]] = []

    if cname:
        target = cname.strip().rstrip(".")
        # Remove any conflicting A record for the same subdomain before setting CNAME
        ops.append({
            "action": "DELETE",
            "path": f"/domains/{domain}/records/A/{name}",
            "note": f"Remove stale A record for {name}.{domain} (avoids CNAME/A conflict)",
            "optional": True,
        })
        ops.append({
            "action": "PUT",
            "path": f"/domains/{domain}/records/CNAME/{name}",
            "payload": [{"data": target, "ttl": ttl}],
            "note": f"Point CNAME {name}.{domain} -> {target} (TTL {ttl}s)",
        })
    elif a_ip:
        ip = a_ip.strip()
        ops.append({
            "action": "DELETE",
            "path": f"/domains/{domain}/records/CNAME/{name}",
            "note": f"Remove conflicting CNAME record for {name}.{domain}",
            "optional": True,
        })
        ops.append({
            "action": "PUT",
            "path": f"/domains/{domain}/records/A/{name}",
            "payload": [{"data": ip, "ttl": ttl}],
            "note": f"Point A {name}.{domain} -> {ip} (TTL {ttl}s)",
        })

    if txt_name and txt_value:
        ops.append({
            "action": "PUT",
            "path": f"/domains/{domain}/records/TXT/{txt_name.strip()}",
            "payload": [{"data": txt_value.strip(), "ttl": ttl}],
            "note": f"Set TXT {txt_name.strip()}.{domain} verification record",
        })
    return ops


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safely update GoDaddy DNS records for Betsy.")
    parser.add_argument("--domain", default="gpt-bet.com", help="Root domain (default: gpt-bet.com)")
    parser.add_argument("--name", default="betsy", help="Subdomain record name (default: betsy)")
    parser.add_argument("--cname", help="Target CNAME hostname (e.g. Modal custom domain target)")
    parser.add_argument("--a-ip", help="Target IPv4 address for A record (alternative to --cname)")
    parser.add_argument("--ttl", type=int, default=600, help="Record TTL in seconds (min 600)")
    parser.add_argument("--txt-name", help="Optional TXT verification host name")
    parser.add_argument("--txt-value", help="Optional TXT verification value")
    parser.add_argument("--show", action="store_true", help="Show existing A/CNAME/TXT records for subdomain")
    parser.add_argument("--apply", action="store_true", help="Apply changes to GoDaddy (default is dry-run)")
    args = parser.parse_args(argv)

    api_key = os.environ.get("GODADDY_API_KEY", "").strip()
    api_secret = os.environ.get("GODADDY_API_SECRET", "").strip()

    if args.show:
        if not api_key or not api_secret:
            print("❌ Set GODADDY_API_KEY and GODADDY_API_SECRET to query existing records.", file=sys.stderr)
            return 2
        for rtype in ("A", "CNAME", "TXT"):
            try:
                _, recs = _api_request("GET", f"/domains/{args.domain}/records/{rtype}/{args.name}", api_key, api_secret)
                print(f"{rtype} {args.name}.{args.domain}: {json.dumps(recs)}")
            except RuntimeError as exc:
                print(f"{rtype} {args.name}.{args.domain}: {exc}")
        if not args.cname and not args.a_ip:
            return 0

    ops = build_dns_plan(
        domain=args.domain,
        name=args.name,
        cname=args.cname,
        a_ip=args.a_ip,
        ttl=args.ttl,
        txt_name=args.txt_name,
        txt_value=args.txt_value,
    )

    print(f"📋 GoDaddy DNS Plan for {args.name}.{args.domain} ({'APPLY' if args.apply else 'DRY-RUN'}):")
    for idx, op in enumerate(ops, 1):
        print(f"  {idx}. [{op['action']}] {op['path']} — {op['note']}")
        if "payload" in op:
            print(f"     payload: {json.dumps(op['payload'])}")

    if not args.apply:
        print("\nℹ️ Dry-run complete. Re-run with --apply (and GODADDY_API_KEY/GODADDY_API_SECRET set) to apply.")
        return 0

    if not api_key or not api_secret:
        print("❌ Missing GODADDY_API_KEY or GODADDY_API_SECRET.", file=sys.stderr)
        return 2

    for op in ops:
        try:
            status, body = _api_request(
                op["action"],
                op["path"],
                api_key,
                api_secret,
                payload=op.get("payload"),
            )
            print(f"✅ [{op['action']}] {op['path']} -> HTTP {status} {body or ''}".strip())
        except RuntimeError as exc:
            if op.get("optional") and "HTTP 404" in str(exc):
                print(f"ℹ️ Skipping optional delete (not present): {op['path']}")
                continue
            print(f"❌ {exc}", file=sys.stderr)
            return 1

    print("\n🎉 GoDaddy DNS updated! Verify propagation with:")
    print(f"   dig +short {args.name}.{args.domain}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
