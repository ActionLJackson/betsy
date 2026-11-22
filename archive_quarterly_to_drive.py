#!/usr/bin/env python3
"""
archive_quarterly_to_drive.py

Packages all Betsy archives, snapshots, AI responses, and full prompts older than
N days (default: 90 days) into true gzip-compressed seasonal quarter .tar.gz archives,
uploads them to Google Drive (`betsy` folder `1c3m1_r76g8DgpV5eucFt8-2uIciKMzYj`),
verifies byte size / MD5 via `gdrive readonly info`, and deletes local/remote originals
ONLY after verified upload.

Also splits & compresses active `~/tmp/responses/` archives into seasonal quarter
`.tar.gz` buckets on both Local Mac and `betsy`:
  - Q1: Jan 01 - Apr 01  (YYYY_Q1_Jan01-Apr01)
  - Q2: Apr 02 - Jul 31  (YYYY_Q2_Apr02-Jul31)
  - Q3: Aug 01 - Oct 15  (YYYY_Q3_Aug01-Oct15)
  - Q4: Oct 16 - Dec 31  (YYYY_Q4_Oct16-Dec31)
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_BETS_ROOT_FOLDER_ID = "1c3m1_r76g8DgpV5eucFt8-2uIciKMzYj"
STAGING_ROOT = Path("~/tmp/_gdrive_staging_90d").expanduser()
MANIFEST_PATH = STAGING_ROOT / "manifest.json"

DATE_DASH_RE = re.compile(r"(20[12]\d)-([01]\d)-([0-3]\d)")
DATE_COMPACT_RE = re.compile(r"(?<!\d)(20[12]\d)([01]\d)([0-3]\d)(?!\d)")

FORBIDDEN_EXTS = (".key", ".keys", ".asc", ".pem", ".p12", ".pfx")
FORBIDDEN_NAMES = {
    ".config",
    "gcloud_config.tar.gz",
    ".env",
    ".env.local",
    "ownertrust.txt",
    "some_token.txt",
    "zsh_history.bak",
    ".DS_Store",
}


def get_betting_quarter(dt: datetime) -> str:
    """
    Seasonal quarter definition:
      Q1: Jan 1 - Apr 1
      Q2: Apr 2 - Jul 31
      Q3: Aug 1 - Oct 15
      Q4: Oct 16 - Dec 31
    """
    y = dt.year
    md = (dt.month, dt.day)
    if md <= (4, 1):
        return f"{y}_Q1_Jan01-Apr01"
    if md <= (7, 31):
        return f"{y}_Q2_Apr02-Jul31"
    if md <= (10, 15):
        return f"{y}_Q3_Aug01-Oct15"
    return f"{y}_Q4_Oct16-Dec31"


def quarter_end_date(qlabel: str) -> datetime:
    year = int(qlabel[:4])
    if "_Q1_" in qlabel:
        return datetime(year, 4, 1, 23, 59, 59)
    if "_Q2_" in qlabel:
        return datetime(year, 7, 31, 23, 59, 59)
    if "_Q3_" in qlabel:
        return datetime(year, 10, 15, 23, 59, 59)
    return datetime(year, 12, 31, 23, 59, 59)


def format_old_archive_name(prefix: str, qlabel: str, cutoff_dt: datetime) -> str:
    """
    If the 90-day cutoff falls mid-quarter, append `_thru_YYYY-MM-DD` so it never
    collides when the rest of that quarter ages past 90 days later.
    """
    q_end = quarter_end_date(qlabel)
    if cutoff_dt <= q_end:
        last_included = (cutoff_dt - timedelta(days=1)).strftime("%Y-%m-%d")
        return f"{prefix}_{qlabel}_thru_{last_included}.tar.gz"
    return f"{prefix}_{qlabel}.tar.gz"


def infer_dt(name: str, mtime: float) -> datetime:
    m = DATE_DASH_RE.search(name)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    m2 = DATE_COMPACT_RE.search(name)
    if m2:
        try:
            return datetime(int(m2.group(1)), int(m2.group(2)), int(m2.group(3)))
        except ValueError:
            pass
    if mtime and mtime > 0:
        return datetime.fromtimestamp(mtime)
    return datetime.now()


def compute_md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fp:
        while chunk := fp.read(8 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def verify_tar_gz_readable(path: Path) -> int:
    """Verifies path is a valid gzip-compressed tar archive and returns file member count."""
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"Archive missing or empty: {path}")
    cnt = 0
    with tarfile.open(path, "r:gz") as tf:
        for m in tf:
            if m.isfile():
                cnt += 1
    return cnt


def verify_gzip_stream(path: Path) -> None:
    """Verifies gzip stream integrity without unpacking to disk."""
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"Gzip archive missing or empty: {path}")
    with gzip.open(path, "rb") as gz:
        while gz.read(16 * 1024 * 1024):
            pass


def load_manifest() -> dict[str, Any]:
    if MANIFEST_PATH.is_file():
        with open(MANIFEST_PATH, "r", encoding="utf-8") as fp:
            return json.load(fp)
    return {"items": {}}


def save_manifest(manifest: dict[str, Any]) -> None:
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST_PATH.with_suffix(".tmp.json")
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(manifest, fp, indent=2, sort_keys=True)
    os.replace(tmp, MANIFEST_PATH)


def register_staged_item(
    manifest: dict[str, Any],
    key: str,
    archive_path: Path,
    category: str,
    quarter: str,
    delete_local_paths: list[str] | None = None,
    delete_betsy_paths: list[str] | None = None,
    delete_archive_after_upload: bool = True,
) -> None:
    sz = archive_path.stat().st_size
    md5 = compute_md5(archive_path)
    prev = manifest["items"].get(key, {})
    manifest["items"][key] = {
        "key": key,
        "archive_path": str(archive_path),
        "archive_name": archive_path.name,
        "category": category,
        "quarter": quarter,
        "size_bytes": sz,
        "md5": md5,
        "delete_local_paths": delete_local_paths or prev.get("delete_local_paths", []),
        "delete_betsy_paths": delete_betsy_paths or prev.get("delete_betsy_paths", []),
        "delete_archive_after_upload": delete_archive_after_upload,
        "uploaded_file_id": prev.get("uploaded_file_id"),
        "cleaned_up": prev.get("cleaned_up", False),
    }


def write_members_to_tar_gz(dst_path: Path, entries: list[tuple[tarfile.TarInfo, bytes]]) -> int:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst_path.with_suffix(".tmp.tar.gz")
    existing_names = {ti.name for ti, _ in entries}
    total_written = 0

    with tarfile.open(tmp, "w:gz") as out_tf:
        if dst_path.is_file() and dst_path.stat().st_size > 0:
            with tarfile.open(dst_path, "r:*") as prev_tf:
                for m in prev_tf.getmembers():
                    if not m.isfile() or m.name in existing_names:
                        continue
                    f = prev_tf.extractfile(m)
                    out_tf.addfile(m, f)
                    total_written += 1

        for ti, data in entries:
            info = tarfile.TarInfo(name=ti.name)
            info.size = len(data)
            info.mtime = ti.mtime
            info.mode = ti.mode or 0o644
            out_tf.addfile(info, io.BytesIO(data))
            total_written += 1

    os.replace(tmp, dst_path)
    verify_cnt = verify_tar_gz_readable(dst_path)
    if verify_cnt < len(entries):
        raise RuntimeError(f"Verification mismatch on {dst_path}: expected >={len(entries)}, got {verify_cnt}")
    return verify_cnt


def repack_local_responses_dir(cutoff_dt: datetime, manifest: dict[str, Any]) -> None:
    """
    Splits /Users/joe/tmp/responses legacy archives into:
      - <=90d seasonal quarter .tar.gz archives inside /Users/joe/tmp/responses/
      - >90d seasonal quarter .tar.gz archives staged in STAGING_ROOT / 'local_responses'
    """
    resp_dir = Path("~/tmp/responses").expanduser()
    if not resp_dir.is_dir():
        return

    staging_sub = STAGING_ROOT / "local_responses"
    staging_sub.mkdir(parents=True, exist_ok=True)

    legacy_map = [
        ("dk-TEN_backup.tar.gz", "dk_TEN_backup", False),
        ("html_backups.tar", "html_backups", False),
        ("pikkit_responses_archive.tar.gz", "pikkit_responses", False),
        ("todays_splits_archive.tar.gz", "todays_splits", False),
        ("raw_prompts.tar.gz", "raw_prompts", False),
        ("raw_responses.tar.gz", "raw_responses", True),
    ]

    now_ts = time.time()
    recent_cutoff = now_ts - 36 * 3600.0

    print(f"\n=== Repacking Local {resp_dir} into Seasonal Quarters (cutoff {cutoff_dt:%Y-%m-%d}) ===")
    for src_name, prefix, keep_recent_plain in legacy_map:
        src_path = resp_dir / src_name
        if not src_path.is_file():
            continue

        dedup: dict[str, tuple[tarfile.TarInfo, bytes]] = {}
        with tarfile.open(src_path, "r:*") as tf:
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                f = tf.extractfile(m)
                if f is not None:
                    dedup[m.name] = (m, f.read())

        old_buckets: dict[str, list[tuple[tarfile.TarInfo, bytes]]] = defaultdict(list)
        new_buckets: dict[str, list[tuple[tarfile.TarInfo, bytes]]] = defaultdict(list)
        recent_plain: list[tuple[tarfile.TarInfo, bytes]] = []

        for name, (ti, data) in dedup.items():
            dt = infer_dt(name, ti.mtime)
            ql = get_betting_quarter(dt)
            if dt < cutoff_dt:
                old_buckets[ql].append((ti, data))
            else:
                new_buckets[ql].append((ti, data))
                if keep_recent_plain and ti.mtime and ti.mtime >= recent_cutoff:
                    recent_plain.append((ti, data))

        written_old = 0
        for ql, entries in sorted(old_buckets.items()):
            out_name = format_old_archive_name(f"local_{prefix}", ql, cutoff_dt)
            out_path = staging_sub / out_name
            write_members_to_tar_gz(out_path, entries)
            written_old += len(entries)
            register_staged_item(
                manifest,
                key=f"local_responses::{out_name}",
                archive_path=out_path,
                category="local_responses",
                quarter=ql,
                delete_archive_after_upload=True,
            )
            print(f"  [>90d STAGED] {out_name} ({len(entries)} files, {out_path.stat().st_size/(1024*1024):.2f} MB)")

        written_new = 0
        for ql, entries in sorted(new_buckets.items()):
            out_path = resp_dir / f"{prefix}_{ql}.tar.gz"
            write_members_to_tar_gz(out_path, entries)
            written_new += len(entries)
            print(f"  [<=90d KEPT ] {out_path.name} ({len(entries)} files, {out_path.stat().st_size/(1024*1024):.2f} MB)")

        if written_old + written_new != len(dedup):
            raise RuntimeError(f"Parity check failed for {src_path}")

        if keep_recent_plain and recent_plain:
            tmp_plain = src_path.with_suffix(".tmp.plain.tar")
            with tarfile.open(tmp_plain, "w") as ptf:
                for ti, data in recent_plain:
                    info = tarfile.TarInfo(name=ti.name)
                    info.size = len(data)
                    info.mtime = ti.mtime
                    info.mode = ti.mode or 0o644
                    ptf.addfile(info, io.BytesIO(data))
            os.replace(tmp_plain, src_path)
        else:
            src_path.unlink()


def stage_local_tmp_90d(cutoff_dt: datetime, manifest: dict[str, Any]) -> None:
    """
    Stages approved >90d archives and loose betsy snapshots/prompts/CSVs in /Users/joe/tmp
    and /Users/joe/tmp/dk-and-circa-latest WITHOUT deleting source files until Drive upload succeeds.
    """
    tmp_dir = Path("/Users/joe/tmp")
    staging_sub = STAGING_ROOT / "local_tmp"
    staging_sub.mkdir(parents=True, exist_ok=True)
    cutoff_ts = cutoff_dt.timestamp()

    print(f"\n=== Staging Local /Users/joe/tmp >90d Archives (cutoff {cutoff_dt:%Y-%m-%d}) ===")

    # 1. Compress 4.7 GB uncompressed pikkit_db_clean.tar -> .tar.gz using fast gzip -1
    pikkit_tar = tmp_dir / "pikkit_db_clean.tar"
    if pikkit_tar.is_file() and pikkit_tar.stat().st_mtime < cutoff_ts:
        ql = get_betting_quarter(datetime.fromtimestamp(pikkit_tar.stat().st_mtime))
        gz_out = staging_sub / f"local_pikkit_db_clean_{ql}.tar.gz"
        if not gz_out.is_file() or gz_out.stat().st_size == 0:
            print(f"  Compressing {pikkit_tar} ({pikkit_tar.stat().st_size/(1024*1024):.1f} MB) -> {gz_out.name}...")
            tmp_gz = gz_out.with_suffix(".tmp.gz")
            with open(tmp_gz, "wb") as out_f:
                subprocess.run(["gzip", "-1", "-c", str(pikkit_tar)], stdout=out_f, check=True)
            os.replace(tmp_gz, gz_out)
            verify_gzip_stream(gz_out)
        register_staged_item(
            manifest,
            key=f"local_tmp::{gz_out.name}",
            archive_path=gz_out,
            category="local_tmp",
            quarter=ql,
            delete_local_paths=[str(pikkit_tar)],
            delete_archive_after_upload=True,
        )
        print(f"  [STAGED] {gz_out.name} ({gz_out.stat().st_size/(1024*1024):.2f} MB)")

    # 2. Existing >90d .tar.gz / .tgz archives in /Users/joe/tmp and /Users/joe/tmp/dk-and-circa-latest
    existing_gz_candidates = [
        (tmp_dir / "selenium.tar.gz", "local_selenium"),
        (tmp_dir / "all.tar.gz", "local_all"),
        (tmp_dir / "transfer.tar.gz", "local_transfer"),
        (tmp_dir / "dk-and-circa-latest" / "dk-2026.tar.gz", "local_dk_2026"),
        (tmp_dir / "dk-and-circa-latest" / "circa-data-all.tar.gz", "local_circa_data_all"),
        (tmp_dir / "dk-and-circa-latest" / "dk-data-6-5-update.tar.gz", "local_dk_data_6_5_update"),
        (tmp_dir / "dk-and-circa-latest" / "pikkit_responses.tar.gz", "local_dk_circa_pikkit_responses"),
        (tmp_dir / "dk-and-circa-latest" / "pikkit_evensts.tgz", "local_dk_circa_pikkit_events"),
        (tmp_dir / "dk-and-circa-latest" / "run2.tar.gz", "local_dk_circa_run2"),
        (tmp_dir / "dk-and-circa-latest" / "responses" / "raw_prompts.tar.gz", "local_dk_circa_raw_prompts"),
        (tmp_dir / "dk-and-circa-latest" / "responses" / "raw_responses.tar.gz", "local_dk_circa_raw_responses"),
        (tmp_dir / "dk-and-circa-latest" / "responses" / "raw_response_pt2.tar.gz", "local_dk_circa_raw_response_pt2"),
    ]

    for src_p, label_prefix in existing_gz_candidates:
        if not src_p.is_file() or src_p.stat().st_mtime >= cutoff_ts:
            continue
        ql = get_betting_quarter(datetime.fromtimestamp(src_p.stat().st_mtime))
        # Ensure true gzip stream; if plain tar despite .tar.gz name, gzip-compress into staging!
        with open(src_p, "rb") as fh:
            magic = fh.read(2)
        is_gzip = (magic == b"\x1f\x8b")
        target_name = f"{label_prefix}_{ql}.tar.gz"
        staged_p = staging_sub / target_name
        if is_gzip:
            if not staged_p.exists():
                os.link(src_p, staged_p)
            register_staged_item(
                manifest,
                key=f"local_tmp::{target_name}",
                archive_path=staged_p,
                category="local_tmp",
                quarter=ql,
                delete_local_paths=[str(src_p)],
                delete_archive_after_upload=True,
            )
            print(f"  [LINKED .tar.gz] {target_name} ({staged_p.stat().st_size/(1024*1024):.2f} MB)")
        else:
            if not staged_p.is_file() or staged_p.stat().st_size == 0:
                print(f"  Compressing plain-tar {src_p.name} -> {target_name}...")
                tmp_gz = staged_p.with_suffix(".tmp.gz")
                with open(tmp_gz, "wb") as out_f:
                    subprocess.run(["gzip", "-1", "-c", str(src_p)], stdout=out_f, check=True)
                os.replace(tmp_gz, staged_p)
                verify_gzip_stream(staged_p)
            register_staged_item(
                manifest,
                key=f"local_tmp::{target_name}",
                archive_path=staged_p,
                category="local_tmp",
                quarter=ql,
                delete_local_paths=[str(src_p)],
                delete_archive_after_upload=True,
            )
            print(f"  [COMPRESSED -> .tar.gz] {target_name} ({staged_p.stat().st_size/(1024*1024):.2f} MB)")

    # 3. Loose >90d betsy snapshots, CSVs, prompts, logs, and small snapshot subdirs
    loose_by_quarter: dict[str, list[tuple[Path, str]]] = defaultdict(list)

    betsy_loose_patterns = [
        "circa-202*.mhtml",
        "circa-202*.html*",
        "dk-202*.mhtml",
        "dk-202*.html*",
        "pikkit_*.csv",
        "pikkit_backfill.py",
        "pikkit_get_all.py",
        "prompt_*.txt",
        "file_list.txt",
        "run.log",
        "run.log.error.gz1",
        "sports.picks.sql.bak2",
        "sports.tmp.sql",
        "sports.tmp.sql.bak2",
        "temp_picks.csv",
        "fable_backfill_jul10-12.sql",
        "fable_flag_reconstruction_jul10-12.csv",
    ]
    for pat in betsy_loose_patterns:
        for p in sorted(tmp_dir.glob(pat)):
            if not p.is_file() or p.name in FORBIDDEN_NAMES or p.name.endswith(FORBIDDEN_EXTS):
                continue
            st = p.stat()
            if st.st_mtime < cutoff_ts:
                ql = get_betting_quarter(infer_dt(p.name, st.st_mtime))
                loose_by_quarter[ql].append((p, f"tmp/{p.name}"))

    for sub_name in ("old_tennis_html", "old_CBASE_heml", "game_splits"):
        sub_p = tmp_dir / sub_name
        if sub_p.is_dir():
            for p in sorted(sub_p.rglob("*")):
                if p.is_file() and p.name not in FORBIDDEN_NAMES and not p.name.endswith(FORBIDDEN_EXTS):
                    st = p.stat()
                    if st.st_mtime < cutoff_ts:
                        ql = get_betting_quarter(infer_dt(p.name, st.st_mtime))
                        loose_by_quarter[ql].append((p, f"tmp/{sub_name}/{p.relative_to(sub_p)}"))

    dk_resp_dir = tmp_dir / "dk-and-circa-latest" / "responses"
    if dk_resp_dir.is_dir():
        for p in sorted(dk_resp_dir.iterdir()):
            if p.is_file() and not p.name.endswith((".tar.gz", ".tar", ".tgz")):
                st = p.stat()
                if st.st_mtime < cutoff_ts:
                    ql = get_betting_quarter(infer_dt(p.name, st.st_mtime))
                    loose_by_quarter[ql].append((p, f"dk-and-circa-latest/responses/{p.name}"))

    dk_latest_dir = tmp_dir / "dk-and-circa-latest"
    if dk_latest_dir.is_dir():
        for fn in ("restart.log", "run.log", "run.log.error", "restart_all.sh", "restart_postgresql.sh", "rs.sh"):
            p = dk_latest_dir / fn
            if p.is_file() and p.stat().st_mtime < cutoff_ts:
                ql = get_betting_quarter(infer_dt(p.name, p.stat().st_mtime))
                loose_by_quarter[ql].append((p, f"dk-and-circa-latest/{p.name}"))

    for ql, pairs in sorted(loose_by_quarter.items()):
        bundle_name = format_old_archive_name("local_tmp_snapshots_prompts", ql, cutoff_dt)
        bundle_path = staging_sub / bundle_name
        tmp_bundle = bundle_path.with_suffix(".tmp.tar.gz")
        with tarfile.open(tmp_bundle, "w:gz") as tf:
            for src_p, arcname in pairs:
                tf.add(str(src_p), arcname=arcname)
        os.replace(tmp_bundle, bundle_path)
        verify_tar_gz_readable(bundle_path)
        register_staged_item(
            manifest,
            key=f"local_tmp::{bundle_name}",
            archive_path=bundle_path,
            category="local_tmp",
            quarter=ql,
            delete_local_paths=[str(p) for p, _ in pairs],
            delete_archive_after_upload=True,
        )
        print(f"  [BUNDLED] {bundle_name} ({len(pairs)} loose files -> {bundle_path.stat().st_size/(1024*1024):.2f} MB)")


REMOTE_STAGE_SCRIPT = r'''
import io, json, os, re, sys, tarfile, time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

cutoff_str = sys.argv[1]
cutoff_dt = datetime.strptime(cutoff_str, "%Y-%m-%d")
cutoff_ts = cutoff_dt.timestamp()

DATE_DASH_RE = re.compile(r"(20[12]\d)-([01]\d)-([0-3]\d)")
DATE_COMPACT_RE = re.compile(r"(?<!\d)(20[12]\d)([01]\d)([0-3]\d)(?!\d)")

def get_betting_quarter(dt):
    y = dt.year
    md = (dt.month, dt.day)
    if md <= (4, 1): return f"{y}_Q1_Jan01-Apr01"
    if md <= (7, 31): return f"{y}_Q2_Apr02-Jul31"
    if md <= (10, 15): return f"{y}_Q3_Aug01-Oct15"
    return f"{y}_Q4_Oct16-Dec31"

def quarter_end_date(ql):
    y = int(ql[:4])
    if "_Q1_" in ql: return datetime(y, 4, 1, 23, 59, 59)
    if "_Q2_" in ql: return datetime(y, 7, 31, 23, 59, 59)
    if "_Q3_" in ql: return datetime(y, 10, 15, 23, 59, 59)
    return datetime(y, 12, 31, 23, 59, 59)

def format_old_name(prefix, ql):
    if cutoff_dt <= quarter_end_date(ql):
        last_d = (cutoff_dt - timedelta(days=1)).strftime("%Y-%m-%d")
        return f"{prefix}_{ql}_thru_{last_d}.tar.gz"
    return f"{prefix}_{ql}.tar.gz"

def infer_dt(name, mtime):
    m = DATE_DASH_RE.search(name)
    if m:
        try: return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError: pass
    m2 = DATE_COMPACT_RE.search(name)
    if m2:
        try: return datetime(int(m2.group(1)), int(m2.group(2)), int(m2.group(3)))
        except ValueError: pass
    return datetime.fromtimestamp(mtime) if mtime and mtime > 0 else datetime.now()

staging_dir = Path("/home/ubuntu/tmp/_gdrive_staging_90d")
staging_dir.mkdir(parents=True, exist_ok=True)
remote_manifest = {}

def write_members_gz(dst_path, entries):
    tmp = dst_path.with_suffix(".tmp.tar.gz")
    names = {ti.name for ti, _ in entries}
    with tarfile.open(tmp, "w:gz") as out_tf:
        if dst_path.is_file() and dst_path.stat().st_size > 0:
            with tarfile.open(dst_path, "r:*") as prev_tf:
                for m in prev_tf.getmembers():
                    if not m.isfile() or m.name in names: continue
                    out_tf.addfile(m, prev_tf.extractfile(m))
        for ti, data in entries:
            info = tarfile.TarInfo(name=ti.name)
            info.size = len(data)
            info.mtime = ti.mtime
            info.mode = ti.mode or 0o644
            out_tf.addfile(info, io.BytesIO(data))
    os.replace(tmp, dst_path)
    with tarfile.open(dst_path, "r:gz") as vtf:
        cnt = sum(1 for m in vtf if m.isfile())
    if cnt < len(entries):
        raise RuntimeError(f"Verify failed for {dst_path}")
    return cnt

# 1. Repack /home/ubuntu/tmp/responses into quarterly .tar.gz (<90d kept in place, >90d staged)
resp_dir = Path("/home/ubuntu/tmp/responses")
recent_cutoff = time.time() - 36 * 3600.0
legacy_map = [
    ("dk-TEN_backup.tar.gz", "dk_TEN_backup", False),
    ("pikkit_responses_archive.tar.gz", "pikkit_responses", False),
    ("todays_splits_archive.tar.gz", "todays_splits", False),
    ("sharpapi_responses.tar.gz", "sharpapi_responses", False),
    ("raw_prompts.tar.gz", "raw_prompts", False),
    ("raw_responses.tar.gz", "raw_responses", True),
]
for src_name, prefix, keep_recent_plain in legacy_map:
    src_p = resp_dir / src_name
    if not src_p.is_file(): continue
    dedup = {}
    with tarfile.open(src_p, "r:*") as tf:
        for m in tf.getmembers():
            if not m.isfile(): continue
            f = tf.extractfile(m)
            if f is not None:
                dedup[m.name] = (m, f.read())
    old_b, new_b, recent_plain = defaultdict(list), defaultdict(list), []
    for name, (ti, data) in dedup.items():
        dt = infer_dt(name, ti.mtime)
        ql = get_betting_quarter(dt)
        if dt < cutoff_dt:
            old_b[ql].append((ti, data))
        else:
            new_b[ql].append((ti, data))
            if keep_recent_plain and ti.mtime and ti.mtime >= recent_cutoff:
                recent_plain.append((ti, data))
    for ql, entries in sorted(old_b.items()):
        out_name = format_old_name(f"betsy_{prefix}", ql)
        out_p = staging_dir / out_name
        write_members_gz(out_p, entries)
        remote_manifest[out_name] = {"quarter": ql, "delete_paths": [str(out_p)]}
        print(f"  [BETSY >90d STAGED] {out_name} ({len(entries)} files, {out_p.stat().st_size/(1024*1024):.2f} MB)")
    for ql, entries in sorted(new_b.items()):
        out_p = resp_dir / f"{prefix}_{ql}.tar.gz"
        write_members_gz(out_p, entries)
        print(f"  [BETSY <=90d KEPT ] {out_p.name} ({len(entries)} files, {out_p.stat().st_size/(1024*1024):.2f} MB)")
    if keep_recent_plain and recent_plain:
        tmp_plain = src_p.with_suffix(".tmp.plain.tar")
        with tarfile.open(tmp_plain, "w") as ptf:
            for ti, data in recent_plain:
                info = tarfile.TarInfo(name=ti.name)
                info.size = len(data)
                info.mtime = ti.mtime
                info.mode = ti.mode or 0o644
                ptf.addfile(info, io.BytesIO(data))
        os.replace(tmp_plain, src_p)
    else:
        src_p.unlink()

# 2. Package /home/ubuntu/git/betsy/selenium, pikkit_splits, todays_splits >90d files
PROTECTED = {
    "vsin_last_refreshed.json", "vsin_slate_status.json", "vsin.picks.html",
    "vsin.picks.html.gz", "vsin.picks.md", "CBASE.md", "SOCCER.md",
    "TEN.md", "UFC.splits.md", "ufc.md",
}
for dir_path, prefix in (
    ("/home/ubuntu/git/betsy/selenium", "betsy_selenium"),
    ("/home/ubuntu/git/betsy/pikkit_splits", "betsy_pikkit_splits"),
    ("/home/ubuntu/git/betsy/todays_splits", "betsy_todays_splits_dir"),
):
    base = Path(dir_path)
    if not base.is_dir(): continue
    by_q = defaultdict(list)
    for dp, _, fns in os.walk(base):
        for fn in sorted(fns):
            if fn in PROTECTED or fn.endswith(".py"): continue
            fp = Path(dp) / fn
            try:
                st = fp.lstat()
            except OSError:
                continue
            if not fp.is_file() or fp.is_symlink(): continue
            dt = infer_dt(fn, st.st_mtime)
            if (dt < cutoff_dt and st.st_mtime < cutoff_ts + 86400 * 2) or (st.st_mtime < cutoff_ts and dt < cutoff_dt):
                by_q[get_betting_quarter(dt)].append(fp)
            elif st.st_mtime < cutoff_ts:
                by_q[get_betting_quarter(datetime.fromtimestamp(st.st_mtime))].append(fp)

    for ql, files in sorted(by_q.items()):
        out_name = format_old_name(prefix, ql)
        out_p = staging_dir / out_name
        if not out_p.is_file() or out_p.stat().st_size == 0:
            tmp_p = out_p.with_suffix(".tmp.tar.gz")
            with tarfile.open(tmp_p, "w:gz") as tf:
                for fp in files:
                    tf.add(str(fp), arcname=str(fp.relative_to(base)))
            os.replace(tmp_p, out_p)
            with tarfile.open(out_p, "r:gz") as vtf:
                cnt = sum(1 for m in vtf if m.isfile())
            if cnt != len(files):
                raise RuntimeError(f"Count mismatch for {out_p}: {cnt} != {len(files)}")
        remote_manifest[out_name] = {
            "quarter": ql,
            "delete_paths": [str(fp) for fp in files] + [str(out_p)],
        }
        print(f"  [BETSY >90d PACKED] {out_name} ({len(files)} files -> {out_p.stat().st_size/(1024*1024):.2f} MB)")

with open(staging_dir / "betsy_manifest.json", "w") as mf:
    json.dump(remote_manifest, mf, indent=2)
'''


def stage_betsy_90d(cutoff_dt: datetime, manifest: dict[str, Any]) -> None:
    print(f"\n=== Staging Remote `betsy` >90d Snapshots & Repacking ~/tmp/responses (cutoff {cutoff_dt:%Y-%m-%d}) ===")
    cutoff_str = cutoff_dt.strftime("%Y-%m-%d")
    subprocess.run(
        ["ssh", "betsy", f"/home/ubuntu/git/betsy/.venv/bin/python - {cutoff_str}"],
        input=REMOTE_STAGE_SCRIPT.encode("utf-8"),
        check=True,
    )

    local_betsy_stage = STAGING_ROOT / "betsy"
    local_betsy_stage.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["rsync", "-az", "--partial", "betsy:/home/ubuntu/tmp/_gdrive_staging_90d/", f"{local_betsy_stage}/"],
        check=True,
    )

    betsy_mf_path = local_betsy_stage / "betsy_manifest.json"
    with open(betsy_mf_path, "r", encoding="utf-8") as fp:
        remote_mf = json.load(fp)

    for out_name, info in sorted(remote_mf.items()):
        local_arch = local_betsy_stage / out_name
        verify_gzip_stream(local_arch)
        register_staged_item(
            manifest,
            key=f"betsy::{out_name}",
            archive_path=local_arch,
            category="betsy_lightsail",
            quarter=info["quarter"],
            delete_betsy_paths=info["delete_paths"],
            delete_archive_after_upload=True,
        )
        print(f"  [PULLED & VERIFIED] {out_name} ({local_arch.stat().st_size/(1024*1024):.2f} MB)")


REMOTE_DATALAKE_SCRIPT = r'''
import json, os, re, subprocess, sys, tarfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

cutoff_str = sys.argv[1]
force_flag = sys.argv[2] == "1"
cutoff_dt = datetime.strptime(cutoff_str, "%Y-%m-%d")

def get_betting_quarter(dt):
    y = dt.year
    md = (dt.month, dt.day)
    if md <= (4, 1): return f"{y}_Q1_Jan01-Apr01"
    if md <= (7, 31): return f"{y}_Q2_Apr02-Jul31"
    if md <= (10, 15): return f"{y}_Q3_Aug01-Oct15"
    return f"{y}_Q4_Oct16-Dec31"

def quarter_end_date(ql):
    y = int(ql[:4])
    if "_Q1_" in ql: return datetime(y, 4, 1, 23, 59, 59)
    if "_Q2_" in ql: return datetime(y, 7, 31, 23, 59, 59)
    if "_Q3_" in ql: return datetime(y, 10, 15, 23, 59, 59)
    return datetime(y, 12, 31, 23, 59, 59)

def format_old_name(prefix, ql):
    if cutoff_dt <= quarter_end_date(ql):
        last_d = (cutoff_dt - timedelta(days=1)).strftime("%Y-%m-%d")
        return f"{prefix}_{ql}_thru_{last_d}.tar.gz"
    return f"{prefix}_{ql}.tar.gz"

staging_dir = Path("/home/ubuntu/tmp/_gdrive_staging_datalake")
staging_dir.mkdir(parents=True, exist_ok=True)
dl_manifest = {}

ps_out = subprocess.run(["pgrep", "-af", "backfill_covers|backfill_action_network"], capture_output=True, text=True).stdout
covers_running = "backfill_covers_consensus.py" in ps_out
an_running = "backfill_action_network.py" in ps_out

sources = [
    ("covers", "/home/ubuntu/git/betsy/data_lake/covers/raw_html", covers_running, "covers_raw_html"),
    ("action_network", "/home/ubuntu/git/betsy/data_lake/action_network/raw_json", an_running, "action_network_raw_json"),
]

DATE_RE = re.compile(r"(20[12]\d)-([01]\d)-([0-3]\d)")

for label, raw_root, is_running, prefix in sources:
    if is_running and not force_flag:
        print(f"  [DEFERRED] {label} backfill is still running on betsy; skipping raw_html/raw_json removal until finished.")
        continue
    root_p = Path(raw_root)
    if not root_p.is_dir():
        continue
    by_q = defaultdict(list)
    for dp, _, fns in os.walk(root_p):
        for fn in sorted(fns):
            fp = Path(dp) / fn
            if not fp.is_file(): continue
            m = DATE_RE.search(str(fp))
            if not m: continue
            dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if dt < cutoff_dt:
                by_q[get_betting_quarter(dt)].append(fp)

    for ql, files in sorted(by_q.items()):
        out_name = format_old_name(prefix, ql)
        out_p = staging_dir / out_name
        tmp_p = out_p.with_suffix(".tmp.tar.gz")
        with tarfile.open(tmp_p, "w:gz") as tf:
            for fp in files:
                tf.add(str(fp), arcname=str(fp.relative_to(root_p)))
        os.replace(tmp_p, out_p)
        dl_manifest[out_name] = {
            "quarter": ql,
            "delete_paths": [str(fp) for fp in files] + [str(out_p)],
        }
        print(f"  [DATALAKE >90d PACKED] {out_name} ({len(files)} files -> {out_p.stat().st_size/(1024*1024):.2f} MB)")

with open(staging_dir / "datalake_manifest.json", "w") as mf:
    json.dump(dl_manifest, mf, indent=2)
'''


def stage_datalake_90d(cutoff_dt: datetime, manifest: dict[str, Any], force: bool = False) -> None:
    print(f"\n=== Checking Set 3: data_lake/covers & data_lake/action_network >90d Archives ===")
    cutoff_str = cutoff_dt.strftime("%Y-%m-%d")
    subprocess.run(
        ["ssh", "betsy", f"/home/ubuntu/git/betsy/.venv/bin/python - {cutoff_str} {'1' if force else '0'}"],
        input=REMOTE_DATALAKE_SCRIPT.encode("utf-8"),
        check=True,
    )
    local_dl_stage = STAGING_ROOT / "data_lake"
    local_dl_stage.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["rsync", "-az", "--partial", "betsy:/home/ubuntu/tmp/_gdrive_staging_datalake/", f"{local_dl_stage}/"],
        check=True,
    )
    dl_mf_path = local_dl_stage / "datalake_manifest.json"
    if not dl_mf_path.is_file():
        return
    with open(dl_mf_path, "r", encoding="utf-8") as fp:
        dl_mf = json.load(fp)
    for out_name, info in sorted(dl_mf.items()):
        local_arch = local_dl_stage / out_name
        verify_gzip_stream(local_arch)
        register_staged_item(
            manifest,
            key=f"data_lake::{out_name}",
            archive_path=local_arch,
            category="data_lake",
            quarter=info["quarter"],
            delete_betsy_paths=info["delete_paths"],
            delete_archive_after_upload=True,
        )


def run_gdrive_json(args: list[str]) -> Any:
    proc = subprocess.run(["gdrive", *args, "--json"], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"gdrive {' '.join(args)} failed:\n{proc.stderr or proc.stdout}")
    return json.loads(proc.stdout)


def ensure_drive_folder(parent_id: str, name: str) -> str:
    listing = run_gdrive_json(["readonly", "ls", parent_id])
    items = listing if isinstance(listing, list) else listing.get("files", listing.get("items", []))
    for it in items:
        if it.get("name") == name and "folder" in (it.get("mimeType") or it.get("type") or "").lower():
            return it["id"]
    created = run_gdrive_json(["mutate", "mkdir", name, "--parent", parent_id])
    if isinstance(created, dict) and created.get("id"):
        return created["id"]
    raise RuntimeError(f"Could not resolve created folder ID for {name}: {created}")


def upload_and_cleanup(manifest: dict[str, Any], root_folder_id: str) -> None:
    print(f"\n=== Uploading Staged >90d Quarterly .tar.gz Archives to Google Drive ({root_folder_id}) ===")
    q_root_id = ensure_drive_folder(root_folder_id, "archives_quarterly_90d")

    # Map existing files in root_folder_id and q_root_id for dedup (e.g. selenium.tar.gz)
    existing_by_md5: dict[str, dict[str, Any]] = {}
    for fid_dir in (root_folder_id, q_root_id):
        listing = run_gdrive_json(["readonly", "ls", fid_dir])
        items = listing if isinstance(listing, list) else listing.get("files", listing.get("items", []))
        for it in items:
            fid = it.get("id")
            if not fid or "folder" in (it.get("mimeType") or it.get("type") or "").lower():
                continue
            try:
                info = run_gdrive_json(["readonly", "info", fid])
                if info.get("md5Checksum"):
                    existing_by_md5[info["md5Checksum"]] = info
            except Exception:
                pass

    cat_folders: dict[str, str] = {}
    for key, item in sorted(manifest.get("items", {}).items()):
        if item.get("cleaned_up"):
            continue
        arch_p = Path(item["archive_path"])
        cat = item["category"]
        if cat not in cat_folders:
            cat_folders[cat] = ensure_drive_folder(q_root_id, cat)
        parent_id = cat_folders[cat]

        uploaded_id = item.get("uploaded_file_id")
        if not uploaded_id:
            if item["md5"] in existing_by_md5 and int(existing_by_md5[item["md5"]].get("size", 0)) == item["size_bytes"]:
                uploaded_id = existing_by_md5[item["md5"]]["id"]
                print(f"  [DEDUP VERIFIED] {item['archive_name']} already on Drive (id={uploaded_id}, md5={item['md5']})")
            else:
                if not arch_p.is_file():
                    raise RuntimeError(f"Staged archive missing before upload: {arch_p}")
                print(f"  [UPLOADING] {item['archive_name']} ({item['size_bytes']/(1024*1024):.2f} MB) -> {cat}/ ...")
                up_res = run_gdrive_json(
                    ["mutate", "upload", str(arch_p), "--parent", parent_id, "--mime-type", "application/gzip"]
                )
                uploaded_id = up_res.get("id")
                if not uploaded_id:
                    raise RuntimeError(f"Upload returned no file ID for {arch_p}: {up_res}")

        # Strict remote verification before ANY deletion!
        info = run_gdrive_json(["readonly", "info", uploaded_id])
        remote_sz = int(info.get("size") or 0)
        remote_md5 = info.get("md5Checksum")
        if remote_sz != item["size_bytes"]:
            raise RuntimeError(
                f"Size mismatch on Drive for {item['archive_name']} ({uploaded_id}): remote={remote_sz} != local={item['size_bytes']}"
            )
        if remote_md5 and remote_md5 != item["md5"]:
            raise RuntimeError(
                f"MD5 mismatch on Drive for {item['archive_name']} ({uploaded_id}): remote={remote_md5} != local={item['md5']}"
            )

        item["uploaded_file_id"] = uploaded_id
        save_manifest(manifest)
        print(f"  ✅ Verified on Drive: {item['archive_name']} -> id={uploaded_id} ({remote_sz/(1024*1024):.2f} MB)")

        # Delete local originals
        for lp_str in item.get("delete_local_paths", []):
            lp = Path(lp_str)
            if lp.is_file():
                lp.unlink()

        # Delete betsy originals in a single batch call
        b_paths = item.get("delete_betsy_paths", [])
        if b_paths:
            del_payload = json.dumps(b_paths).encode("utf-8")
            del_code = (
                "import json, os, sys\n"
                "for p in json.loads(sys.stdin.read()):\n"
                "    if os.path.isfile(p): os.unlink(p)\n"
            )
            subprocess.run(
                ["ssh", "betsy", f"/home/ubuntu/git/betsy/.venv/bin/python -c {json.dumps(del_code)}"],
                input=del_payload,
                check=True,
            )

        if item.get("delete_archive_after_upload") and arch_p.is_file():
            arch_p.unlink()

        item["cleaned_up"] = True
        save_manifest(manifest)
        print(f"  🧹 Cleaned up >90d originals for {item['archive_name']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Package >90d Betsy archives into quarterly .tar.gz and move to Google Drive.")
    parser.add_argument("--days", type=int, default=90, help="Cutoff age in days (default: 90)")
    parser.add_argument("--drive-folder-id", default=DEFAULT_BETS_ROOT_FOLDER_ID, help="Target Google Drive root folder ID")
    parser.add_argument("--stage-local", action="store_true", help="Repack local ~/tmp/responses and stage local ~/tmp >90d archives")
    parser.add_argument("--stage-betsy", action="store_true", help="Repack betsy ~/tmp/responses and stage betsy >90d snapshots")
    parser.add_argument("--stage-datalake", action="store_true", help="Stage >90d data_lake raw archives once backfills complete")
    parser.add_argument("--force-datalake", action="store_true", help="Package >90d data_lake files even if backfill is running")
    parser.add_argument("--upload-and-cleanup", action="store_true", help="Upload staged .tar.gz archives to Drive, verify, and delete originals")
    args = parser.parse_args()

    cutoff_dt = (datetime.now() - timedelta(days=args.days)).replace(hour=0, minute=0, second=0, microsecond=0)
    manifest = load_manifest()

    if args.stage_local:
        repack_local_responses_dir(cutoff_dt, manifest)
        stage_local_tmp_90d(cutoff_dt, manifest)
        save_manifest(manifest)

    if args.stage_betsy:
        stage_betsy_90d(cutoff_dt, manifest)
        save_manifest(manifest)

    if args.stage_datalake:
        stage_datalake_90d(cutoff_dt, manifest, force=args.force_datalake)
        save_manifest(manifest)

    if args.upload_and_cleanup:
        upload_and_cleanup(manifest, args.drive_folder_id)


if __name__ == "__main__":
    main()
