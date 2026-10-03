#!/usr/bin/env python3
"""
archive_splits.py

Automated archival script for aging files in todays_splits/ and optionally pikkit_splits/.
Packs stale files older than N days into compressed tar.gz archives in ~/tmp/responses/
(or ~/tmp/) and removes the originals from the active directory.

Active slate files (vsin*, CBASE.md, SOCCER.md, TEN.md, UFC.splits.md, ufc.md)
and files modified within the threshold window are protected and never archived.
"""

import argparse
import glob
import gzip
import io
import json
import os
import shutil
import sys
import tarfile
import time
from datetime import datetime, timedelta
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent

PROTECTED_NAMES = {
    "vsin_last_refreshed.json",
    "vsin_slate_status.json",
    "vsin.picks.html",
    "vsin.picks.html.gz",
    "vsin.picks.md",
    "CBASE.md",
    "SOCCER.md",
    "TEN.md",
    "UFC.splits.md",
    "ufc.md",
}


def add_files_to_tar_gz(archive_path: Path, files_to_add: list[tuple[Path, str]]) -> list[Path]:
    """
    Safely adds a list of (src_path, arcname) files to a tar.gz archive.
    If the archive already exists, merges existing members and appends new ones
    atomically via a temporary file.

    Returns the list of successfully added source paths.
    """
    if not files_to_add:
        return []

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_archive = archive_path.with_suffix(".tmp.tar.gz")

    successful_paths = []
    added_arcnames = {arcname for _, arcname in files_to_add}

    try:
        with tarfile.open(tmp_archive, "w:gz") as dst_tf:
            # 1. Copy existing members from old archive if it exists
            if archive_path.is_file() and archive_path.stat().st_size > 0:
                try:
                    # Open with r:* to support any prior compression
                    with tarfile.open(archive_path, "r:*") as src_tf:
                        for member in src_tf.getmembers():
                            # Don't duplicate if new file replaces old one
                            if member.name in added_arcnames:
                                continue
                            f_obj = src_tf.extractfile(member) if member.isfile() else None
                            dst_tf.addfile(member, f_obj)
                except Exception as read_err:
                    print(f"Warning reading existing archive {archive_path}: {read_err}")

            # 2. Add new files
            for src_p, arcname in files_to_add:
                try:
                    dst_tf.add(str(src_p), arcname=arcname)
                    successful_paths.append(src_p)
                except Exception as add_err:
                    print(f"Error adding {src_p} to archive: {add_err}", file=sys.stderr)

        # Atomic replace
        os.replace(tmp_archive, archive_path)
        return successful_paths

    except Exception as exc:
        print(f"Archive creation failed: {exc}", file=sys.stderr)
        if tmp_archive.is_file():
            try:
                tmp_archive.unlink()
            except Exception:
                pass
        return []


def archive_todays_splits(
    splits_dir: Path,
    dest_dir: Path,
    days: float = 3.0,
    dry_run: bool = False,
) -> dict:
    """
    Archives old files in todays_splits/ older than `days`.
    """
    now = time.time()
    threshold_seconds = days * 86400.0

    if not splits_dir.is_dir():
        print(f"Directory {splits_dir} not found.")
        return {"archived": 0, "moved": 0, "freed_bytes": 0}

    archive_file = dest_dir / "todays_splits_archive.tar.gz"

    to_tar = []
    large_backups_to_move = []
    skipped_protected = 0
    skipped_recent = 0

    for item in sorted(splits_dir.iterdir()):
        if item.is_dir():
            continue

        if item.name in PROTECTED_NAMES:
            skipped_protected += 1
            continue

        mtime = item.stat().st_mtime
        age_seconds = now - mtime

        if age_seconds < threshold_seconds:
            skipped_recent += 1
            continue

        size = item.stat().st_size
        # If the file is already a large backup archive (.tar or .tar.gz > 1MB),
        # move it directly to dest_dir instead of nesting inside another tar.gz
        if (item.name.endswith(".tar") or item.name.endswith(".tar.gz")) and size > 1024 * 1024:
            large_backups_to_move.append(item)
        else:
            to_tar.append((item, item.name))

    print(f"\n📁 Scanning {splits_dir}:")
    print(f"   Protected files kept: {skipped_protected}")
    print(f"   Recent files kept (<{days:.1f} days): {skipped_recent}")
    print(f"   Candidates to archive in tar.gz: {len(to_tar)}")
    print(f"   Large standalone backups to move: {len(large_backups_to_move)}")

    if dry_run:
        print("\n🔍 [DRY RUN] Would archive the following files:")
        for p, name in to_tar[:15]:
            age_d = (now - p.stat().st_mtime) / 86400.0
            print(f"   [TAR]  {name} ({p.stat().st_size / 1024:.1f} KB, {age_d:.1f}d old)")
        if len(to_tar) > 15:
            print(f"   ... and {len(to_tar) - 15} more files")
        for p in large_backups_to_move:
            print(f"   [MOVE] {p.name} ({p.stat().st_size / (1024*1024):.1f} MB) -> {dest_dir / p.name}")
        return {"candidates": len(to_tar) + len(large_backups_to_move)}

    dest_dir.mkdir(parents=True, exist_ok=True)
    freed_bytes = 0

    # 1. Move large standalone backups
    moved_count = 0
    for p in large_backups_to_move:
        dest_p = dest_dir / p.name
        try:
            sz = p.stat().st_size
            shutil.move(str(p), str(dest_p))
            freed_bytes += sz
            moved_count += 1
            print(f"📦 Moved large backup {p.name} ({sz / (1024*1024):.1f} MB) -> {dest_p}")
        except Exception as e:
            print(f"Error moving {p}: {e}", file=sys.stderr)

    # 2. Add files to tar.gz and remove originals
    archived_count = 0
    if to_tar:
        print(f"📦 Packaging {len(to_tar)} files into {archive_file}...")
        successful = add_files_to_tar_gz(archive_file, to_tar)
        for p in successful:
            sz = p.stat().st_size
            try:
                p.unlink()
                freed_bytes += sz
                archived_count += 1
            except Exception as e:
                print(f"Error removing {p}: {e}", file=sys.stderr)
        print(f"✅ Archived {archived_count}/{len(to_tar)} files into {archive_file}.")

    print(f"🎉 Freed {freed_bytes / (1024*1024):.2f} MB in {splits_dir}.")
    return {"archived": archived_count, "moved": moved_count, "freed_bytes": freed_bytes}


def archive_pikkit_splits(
    splits_dir: Path,
    dest_dir: Path,
    days: float = 7.0,
    dry_run: bool = False,
) -> dict:
    """
    Archives aged response_*.json.gz in pikkit_splits/ older than `days`
    into ~/tmp/responses/pikkit_responses_archive.tar.gz.
    """
    now = time.time()
    threshold_seconds = days * 86400.0
    cutoff_date_str = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

    if not splits_dir.is_dir():
        print(f"Directory {splits_dir} not found.")
        return {"archived": 0, "freed_bytes": 0}

    archive_file = dest_dir / "pikkit_responses_archive.tar.gz"

    to_tar = []
    for item in splits_dir.glob("response_*.json.gz"):
        mtime = item.stat().st_mtime
        if (now - mtime) >= threshold_seconds:
            to_tar.append((item, item.name))
        else:
            # Check internal event date if file was modified recently (e.g. just gzipped)
            try:
                with gzip.open(item, "rt", encoding="utf-8") as fp:
                    d = json.load(fp)
                    info = d.get("info", {})
                    st = (info.get("start_time") or "")[:10]
                    tc = (info.get("time_created") or "")[:10]
                    ref_date = st or tc
                    if ref_date and ref_date < cutoff_date_str:
                        to_tar.append((item, item.name))
            except Exception:
                pass

    print(f"\n📁 Scanning {splits_dir} for Pikkit responses older than {days:.1f} days (or event before {cutoff_date_str}):")
    print(f"   Candidates to archive: {len(to_tar)}")

    if dry_run:
        print("\n🔍 [DRY RUN] Would archive the following Pikkit response files:")
        for p, name in to_tar[:15]:
            age_d = (now - p.stat().st_mtime) / 86400.0
            print(f"   [TAR] {name} ({p.stat().st_size / 1024:.1f} KB, {age_d:.1f}d old)")
        if len(to_tar) > 15:
            print(f"   ... and {len(to_tar) - 15} more files")
        return {"candidates": len(to_tar)}

    if not to_tar:
        print("   No Pikkit response files meet the age threshold.")
        return {"archived": 0, "freed_bytes": 0}

    dest_dir.mkdir(parents=True, exist_ok=True)
    freed_bytes = 0
    archived_count = 0

    print(f"📦 Packaging {len(to_tar)} Pikkit files into {archive_file}...")
    successful = add_files_to_tar_gz(archive_file, to_tar)
    for p in successful:
        sz = p.stat().st_size
        try:
            p.unlink()
            freed_bytes += sz
            archived_count += 1
        except Exception as e:
            print(f"Error removing {p}: {e}", file=sys.stderr)

    print(f"✅ Archived {archived_count}/{len(to_tar)} files into {archive_file}.")
    print(f"🎉 Freed {freed_bytes / (1024*1024):.2f} MB in {splits_dir}.")
    return {"archived": archived_count, "freed_bytes": freed_bytes}


def main():
    parser = argparse.ArgumentParser(description="Archive aged files in todays_splits/ and pikkit_splits/.")
    parser.add_argument(
        "--todays-dir",
        type=Path,
        default=REPO_DIR / "todays_splits",
        help="Path to todays_splits directory (default: ./todays_splits)",
    )
    parser.add_argument(
        "--pikkit-dir",
        type=Path,
        default=REPO_DIR / "pikkit_splits",
        help="Path to pikkit_splits directory (default: ./pikkit_splits)",
    )
    parser.add_argument(
        "--dest-dir",
        type=Path,
        default=Path("~/tmp/responses").expanduser(),
        help="Target archive directory (default: ~/tmp/responses)",
    )
    parser.add_argument(
        "--days",
        type=float,
        default=3.0,
        help="Age threshold in days for todays_splits (default: 3.0)",
    )
    parser.add_argument(
        "--archive-pikkit",
        action="store_true",
        help="Also archive aged pikkit_splits responses older than --pikkit-days",
    )
    parser.add_argument(
        "--pikkit-days",
        type=float,
        default=7.0,
        help="Age threshold in days for pikkit_splits responses (default: 7.0)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate run without creating archives or deleting files",
    )

    args = parser.parse_args()

    # 1. Archive todays_splits
    archive_todays_splits(
        splits_dir=args.todays_dir,
        dest_dir=args.dest_dir,
        days=args.days,
        dry_run=args.dry_run,
    )

    # 2. Optionally archive pikkit_splits
    if args.archive_pikkit:
        archive_pikkit_splits(
            splits_dir=args.pikkit_dir,
            dest_dir=args.dest_dir,
            days=args.pikkit_days,
            dry_run=args.dry_run,
        )


if __name__ == "__main__":
    main()
