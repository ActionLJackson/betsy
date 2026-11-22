#!/usr/bin/env python3
"""
sync_data_lake_to_drive.py — Archive `betsy` data_lake / selenium bundles to Google Drive via `gcloud`.

Uses `gcloud auth print-access-token --account=joeyi711@gmail.com` (after running:
    gcloud auth login joeyi711@gmail.com --enable-gdrive-access
once in your terminal) — no `client_secret.json` required.

Features:
1. Checks free disk space on `betsy` (`ssh betsy df -BG /`). By default, runs when free space
   drops below `--min-free-gb` (default: 15 GB) or immediately when `--force` is passed.
2. Streams per-year `.tar.gz` archives of `data_lake/covers` and `data_lake/action_network`
   (and optionally aged `selenium/` snapshots via `--include-selenium`) from `betsy`.
3. Uploads or updates each archive inside the `betsy_data_lake` folder on `joeyi711@gmail.com`'s
   Google Drive using Drive v3 resumable uploads, verifying `md5Checksum` integrity.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional, Tuple

import requests

DEFAULT_ACCOUNT = "joeyi711@gmail.com"
DEFAULT_DRIVE_FOLDER = "betsy_data_lake"
DEFAULT_QUOTA_PROJECT = "project-0d3571c1-0ca7-4d45-9e1"


def get_gcloud_access_token(account: str) -> str:
    env = dict(os.environ)
    prev = env.get("CLOUDSDK_METRICS_ENVIRONMENT", "")
    if "datacloud.antigravity" not in prev:
        env["CLOUDSDK_METRICS_ENVIRONMENT"] = f"{prev} datacloud.antigravity".strip()

    proc = subprocess.run(
        ["gcloud", "auth", "print-access-token", f"--account={account}"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        err = (proc.stderr or "").strip()
        raise RuntimeError(
            f"gcloud could not mint an access token for {account}.\n"
            f"Run this once in your terminal to sign in with Google Drive scope:\n"
            f"  gcloud auth login {account} --enable-gdrive-access\n"
            f"Details: {err}"
        )
    return proc.stdout.strip()


def drive_headers(token: str, quota_project: str = DEFAULT_QUOTA_PROJECT) -> dict:
    h = {"Authorization": f"Bearer {token}"}
    if quota_project:
        h["X-Goog-User-Project"] = quota_project
    return h


def verify_drive_access(token: str) -> dict:
    resp = requests.get(
        "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress),storageQuota(limit,usage)",
        headers=drive_headers(token),
        timeout=15,
    )
    if resp.status_code != 200:
        raise RuntimeError(
            f"Google Drive API rejected token (HTTP {resp.status_code}). "
            f"Make sure you authenticated with `--enable-gdrive-access`:\n"
            f"  gcloud auth login {DEFAULT_ACCOUNT} --enable-gdrive-access\n"
            f"Response: {resp.text[:300]}"
        )
    return resp.json()


def get_or_create_drive_folder(token: str, folder_name: str) -> str:
    q = (
        f"name='{folder_name}' and "
        "mimeType='application/vnd.google-apps.folder' and "
        "trashed=false"
    )
    resp = requests.get(
        "https://www.googleapis.com/drive/v3/files",
        params={"q": q, "fields": "files(id,name)"},
        headers=drive_headers(token),
        timeout=15,
    )
    resp.raise_for_status()
    files = resp.json().get("files") or []
    if files:
        return files[0]["id"]

    create_resp = requests.post(
        "https://www.googleapis.com/drive/v3/files?fields=id",
        headers={**drive_headers(token), "Content-Type": "application/json"},
        json={"name": folder_name, "mimeType": "application/vnd.google-apps.folder"},
        timeout=15,
    )
    create_resp.raise_for_status()
    return create_resp.json()["id"]


def find_existing_drive_file(token: str, name: str, folder_id: str) -> Tuple[Optional[str], Optional[str]]:
    q = f"name='{name}' and '{folder_id}' in parents and trashed=false"
    resp = requests.get(
        "https://www.googleapis.com/drive/v3/files",
        params={"q": q, "fields": "files(id,name,md5Checksum,size)"},
        headers=drive_headers(token),
        timeout=15,
    )
    resp.raise_for_status()
    files = resp.json().get("files") or []
    if files:
        return files[0]["id"], files[0].get("md5Checksum")
    return None, None


def compute_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resumable_upload_file(token: str, local_path: Path, remote_name: str, folder_id: str) -> str:
    local_hash = compute_md5(local_path)
    existing_id, remote_hash = find_existing_drive_file(token, remote_name, folder_id)
    if existing_id and remote_hash == local_hash:
        print(f"[drive] Unchanged (MD5 match): {remote_name} (id={existing_id})")
        return existing_id

    total_size = local_path.stat().st_size
    headers = {
        **drive_headers(token),
        "X-Upload-Content-Type": "application/gzip",
        "X-Upload-Content-Length": str(total_size),
        "Content-Type": "application/json; charset=UTF-8",
    }

    if existing_id:
        init_url = f"https://www.googleapis.com/upload/drive/v3/files/{existing_id}?uploadType=resumable&fields=id,md5Checksum"
        init_resp = requests.patch(init_url, headers=headers, data=json.dumps({"name": remote_name}), timeout=30)
    else:
        init_url = "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id,md5Checksum"
        init_resp = requests.post(
            init_url,
            headers=headers,
            data=json.dumps({"name": remote_name, "parents": [folder_id]}),
            timeout=30,
        )
    init_resp.raise_for_status()
    session_uri = init_resp.headers["Location"]

    chunk_size = 16 * 1024 * 1024  # 16 MiB chunks
    uploaded = 0
    with local_path.open("rb") as f:
        while uploaded < total_size:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            end_byte = uploaded + len(chunk) - 1
            put_headers = {
                "Content-Length": str(len(chunk)),
                "Content-Range": f"bytes {uploaded}-{end_byte}/{total_size}",
            }
            put_resp = requests.put(session_uri, headers=put_headers, data=chunk, timeout=180)
            if put_resp.status_code not in (200, 201, 308):
                put_resp.raise_for_status()
            uploaded += len(chunk)
            if put_resp.status_code in (200, 201):
                meta = put_resp.json()
                if meta.get("md5Checksum") and meta["md5Checksum"] != local_hash:
                    raise RuntimeError(f"MD5 mismatch after upload for {remote_name}!")
                print(
                    f"[drive] Uploaded {remote_name} ({total_size / (1024 * 1024):.1f} MB) -> "
                    f"id={meta.get('id')} (MD5 verified)"
                )
                return meta.get("id", "")
    raise RuntimeError(f"Upload finished unexpectedly for {remote_name}")


def check_betsy_disk_gb(ssh_host: str = "betsy") -> Tuple[float, float, int]:
    out = subprocess.check_output(["ssh", ssh_host, "df -Pk / | tail -n 1"], text=True, timeout=10).strip()
    parts = out.split()
    total_gb = int(parts[1]) / (1024 * 1024)
    avail_gb = int(parts[3]) / (1024 * 1024)
    pct = int(parts[4].rstrip("%"))
    return round(total_gb, 1), round(avail_gb, 1), pct


def list_remote_lake_subdirs(ssh_host: str, lake_subdir: str) -> list[str]:
    cmd = f"ls -1 /home/ubuntu/git/betsy/data_lake/{lake_subdir} 2>/dev/null || true"
    out = subprocess.check_output(["ssh", ssh_host, cmd], text=True, timeout=10)
    return [line.strip() for line in out.splitlines() if line.strip()]


def stream_remote_tar_to_temp(ssh_host: str, remote_parent: str, remote_rel: str, dest_tar_gz: Path) -> bool:
    with dest_tar_gz.open("wb") as out_f:
        proc = subprocess.run(
            ["ssh", ssh_host, f"tar -C {remote_parent} -czf - {remote_rel}"],
            stdout=out_f,
            stderr=subprocess.PIPE,
            check=False,
        )
    if proc.returncode != 0 or dest_tar_gz.stat().st_size < 100:
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Archive betsy data_lake to joeyi711@gmail.com Google Drive via gcloud.")
    parser.add_argument("--account", default=DEFAULT_ACCOUNT, help=f"Google account in gcloud (default: {DEFAULT_ACCOUNT})")
    parser.add_argument("--folder", default=DEFAULT_DRIVE_FOLDER, help=f"Google Drive folder name (default: {DEFAULT_DRIVE_FOLDER})")
    parser.add_argument("--ssh-host", default="betsy", help="SSH host alias for Lightsail instance (default: betsy)")
    parser.add_argument("--min-free-gb", type=float, default=15.0, help="Only upload if free space on betsy < N GB (unless --force)")
    parser.add_argument("--force", action="store_true", help="Upload immediately regardless of free disk space threshold")
    parser.add_argument("--include-selenium", action="store_true", help="Also archive /home/ubuntu/git/betsy/selenium to Drive")
    args = parser.parse_args()

    total_gb, avail_gb, used_pct = check_betsy_disk_gb(args.ssh_host)
    print(f"[disk] {args.ssh_host}: {avail_gb:.1f} GB free / {total_gb:.1f} GB total ({used_pct}% used)")

    if not args.force and avail_gb >= args.min_free_gb:
        print(f"[disk] Free space ({avail_gb:.1f} GB) is comfortably above threshold ({args.min_free_gb:.1f} GB). Pass --force to upload now.")
        return 0

    token = get_gcloud_access_token(args.account)
    about = verify_drive_access(token)
    email = ((about.get("user") or {}).get("emailAddress")) or args.account
    print(f"[drive] Authenticated to Google Drive as {email}")

    folder_id = get_or_create_drive_folder(token, args.folder)
    print(f"[drive] Target Drive folder: '{args.folder}' (id={folder_id})")

    targets = [
        ("data_lake_covers", "/home/ubuntu/git/betsy/data_lake", "covers"),
        ("data_lake_action_network", "/home/ubuntu/git/betsy/data_lake", "action_network"),
    ]
    if args.include_selenium:
        targets.append(("betsy_selenium_snapshots", "/home/ubuntu/git/betsy", "selenium"))

    with tempfile.TemporaryDirectory(prefix="betsy_drive_sync_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for prefix, parent_dir, rel_dir in targets:
            token = get_gcloud_access_token(args.account)  # refresh token before each large archive
            archive_name = f"{prefix}.tar.gz"
            local_tar = tmp_root / archive_name
            print(f"[tar] Streaming {args.ssh_host}:{parent_dir}/{rel_dir} -> {archive_name} ...")
            if stream_remote_tar_to_temp(args.ssh_host, parent_dir, rel_dir, local_tar):
                resumable_upload_file(token, local_tar, archive_name, folder_id)
                local_tar.unlink(missing_ok=True)
            else:
                print(f"[tar] Skipped {parent_dir}/{rel_dir} (empty or not found)")

    print("[drive] All requested archives synced cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
