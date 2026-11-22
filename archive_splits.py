#!/usr/bin/env python3
"""
archive_splits.py

Automated archival script for aging files in todays_splits/, pikkit_splits/,
and raw_prompts / raw_responses staging archives in ~/tmp/responses/.

Groups all archived snapshots, responses, and full prompts into true gzip-compressed
seasonal betting quarter .tar.gz archives:
  - Q1: Jan 01 - Apr 01  (YYYY_Q1_Jan01-Apr01)
  - Q2: Apr 02 - Jul 31  (YYYY_Q2_Apr02-Jul31)
  - Q3: Aug 01 - Oct 15  (YYYY_Q3_Aug01-Oct15)
  - Q4: Oct 16 - Dec 31  (YYYY_Q4_Oct16-Dec31)

Active slate files (vsin*, CBASE.md, SOCCER.md, TEN.md, UFC.splits.md, ufc.md)
and files modified within the threshold window are protected and never archived.
"""

import argparse
import gzip
import io
import json
import os
import re
import shutil
import sys
import tarfile
import time
from collections import defaultdict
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

DATE_DASH_RE = re.compile(r"(20[12]\d)-([01]\d)-([0-3]\d)")
DATE_COMPACT_RE = re.compile(r"(?<!\d)(20[12]\d)([01]\d)([0-3]\d)(?!\d)")


def get_betting_quarter(dt: datetime) -> str:
    """
    Returns seasonal quarter bucket label:
      Q1: 01/01 - 04/01
      Q2: 04/02 - 07/31
      Q3: 08/01 - 10/15
      Q4: 10/16 - 12/31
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


def infer_item_datetime(name: str, mtime: float) -> datetime:
    """Infer item date from explicit YYYY-MM-DD / YYYYMMDD in filename, else mtime."""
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


def add_files_to_tar_gz(archive_path: Path, files_to_add: list[tuple[Path, str]]) -> list[Path]:
    """
    Safely adds a list of (src_path, arcname) files to a gzip-compressed tar.gz archive.
    If the archive already exists, merges existing members and appends new ones
    atomically via a temporary file.
    """
    if not files_to_add:
        return []

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_archive = archive_path.with_suffix(".tmp.tar.gz")

    successful_paths = []
    added_arcnames = {arcname for _, arcname in files_to_add}

    try:
        with tarfile.open(tmp_archive, "w:gz") as dst_tf:
            if archive_path.is_file() and archive_path.stat().st_size > 0:
                try:
                    with tarfile.open(archive_path, "r:*") as src_tf:
                        for member in src_tf.getmembers():
                            if member.name in added_arcnames:
                                continue
                            f_obj = src_tf.extractfile(member) if member.isfile() else None
                            dst_tf.addfile(member, f_obj)
                except Exception as read_err:
                    print(f"Warning reading existing archive {archive_path}: {read_err}")

            for src_p, arcname in files_to_add:
                try:
                    dst_tf.add(str(src_p), arcname=arcname)
                    successful_paths.append(src_p)
                except Exception as add_err:
                    print(f"Error adding {src_p} to archive: {add_err}", file=sys.stderr)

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


def add_raw_members_to_tar_gz(archive_path: Path, new_members: list[tuple[tarfile.TarInfo, bytes]]) -> int:
    """
    Merges in-memory (TarInfo, payload_bytes) entries into a true gzip-compressed .tar.gz archive.
    """
    if not new_members:
        return 0

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_archive = archive_path.with_suffix(".tmp.tar.gz")
    new_names = {ti.name for ti, _ in new_members}

    with tarfile.open(tmp_archive, "w:gz") as dst_tf:
        if archive_path.is_file() and archive_path.stat().st_size > 0:
            with tarfile.open(archive_path, "r:*") as src_tf:
                for member in src_tf.getmembers():
                    if not member.isfile() or member.name in new_names:
                        continue
                    f_obj = src_tf.extractfile(member)
                    dst_tf.addfile(member, f_obj)

        for ti, data in new_members:
            info = tarfile.TarInfo(name=ti.name)
            info.size = len(data)
            info.mtime = ti.mtime
            info.mode = ti.mode or 0o644
            dst_tf.addfile(info, io.BytesIO(data))

    os.replace(tmp_archive, archive_path)
    return len(new_members)


def archive_todays_splits(
    splits_dir: Path,
    dest_dir: Path,
    days: float = 3.0,
    dry_run: bool = False,
) -> dict:
    """
    Archives old files in todays_splits/ older than `days` into quarterly
    todays_splits_<YYYY>_Q<1..4>_*.tar.gz files.
    """
    now = time.time()
    threshold_seconds = days * 86400.0

    if not splits_dir.is_dir():
        print(f"Directory {splits_dir} not found.")
        return {"archived": 0, "moved": 0, "freed_bytes": 0}

    by_quarter: dict[str, list[tuple[Path, str]]] = defaultdict(list)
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
        if (now - mtime) < threshold_seconds:
            skipped_recent += 1
            continue

        size = item.stat().st_size
        if (item.name.endswith(".tar") or item.name.endswith(".tar.gz")) and size > 1024 * 1024:
            large_backups_to_move.append(item)
        else:
            qlabel = get_betting_quarter(infer_item_datetime(item.name, mtime))
            by_quarter[qlabel].append((item, item.name))

    total_to_tar = sum(len(v) for v in by_quarter.values())
    print(f"\n📁 Scanning {splits_dir}:")
    print(f"   Protected files kept: {skipped_protected}")
    print(f"   Recent files kept (<{days:.1f} days): {skipped_recent}")
    print(f"   Candidates to archive in quarterly tar.gz: {total_to_tar} ({dict((k, len(v)) for k, v in sorted(by_quarter.items()))})")
    print(f"   Large standalone backups to move: {len(large_backups_to_move)}")

    if dry_run:
        return {"candidates": total_to_tar + len(large_backups_to_move)}

    dest_dir.mkdir(parents=True, exist_ok=True)
    freed_bytes = 0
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

    archived_count = 0
    for qlabel, to_tar in sorted(by_quarter.items()):
        archive_file = dest_dir / f"todays_splits_{qlabel}.tar.gz"
        print(f"📦 Packaging {len(to_tar)} files into {archive_file.name}...")
        successful = add_files_to_tar_gz(archive_file, to_tar)
        for p in successful:
            sz = p.stat().st_size
            try:
                p.unlink()
                freed_bytes += sz
                archived_count += 1
            except Exception as e:
                print(f"Error removing {p}: {e}", file=sys.stderr)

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
    into quarterly pikkit_responses_<YYYY>_Q<1..4>_*.tar.gz files.
    """
    now = time.time()
    threshold_seconds = days * 86400.0
    cutoff_date_str = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

    if not splits_dir.is_dir():
        print(f"Directory {splits_dir} not found.")
        return {"archived": 0, "freed_bytes": 0}

    by_quarter: dict[str, list[tuple[Path, str]]] = defaultdict(list)
    for item in splits_dir.glob("response_*.json.gz"):
        mtime = item.stat().st_mtime
        ref_dt = None
        eligible = (now - mtime) >= threshold_seconds
        try:
            with gzip.open(item, "rt", encoding="utf-8") as fp:
                d = json.load(fp)
                info = d.get("info", {})
                st = (info.get("start_time") or "")[:10]
                tc = (info.get("time_created") or "")[:10]
                ref_date = st or tc
                if ref_date:
                    ref_dt = datetime.strptime(ref_date, "%Y-%m-%d")
                    if ref_date < cutoff_date_str:
                        eligible = True
        except Exception:
            pass

        if eligible:
            dt = ref_dt or datetime.fromtimestamp(mtime)
            by_quarter[get_betting_quarter(dt)].append((item, item.name))

    total_to_tar = sum(len(v) for v in by_quarter.values())
    print(f"\n📁 Scanning {splits_dir} for Pikkit responses older than {days:.1f} days:")
    print(f"   Candidates to archive: {total_to_tar} ({dict((k, len(v)) for k, v in sorted(by_quarter.items()))})")

    if dry_run or not total_to_tar:
        return {"candidates": total_to_tar, "archived": 0, "freed_bytes": 0}

    dest_dir.mkdir(parents=True, exist_ok=True)
    freed_bytes = 0
    archived_count = 0

    for qlabel, to_tar in sorted(by_quarter.items()):
        archive_file = dest_dir / f"pikkit_responses_{qlabel}.tar.gz"
        print(f"📦 Packaging {len(to_tar)} Pikkit files into {archive_file.name}...")
        successful = add_files_to_tar_gz(archive_file, to_tar)
        for p in successful:
            sz = p.stat().st_size
            try:
                p.unlink()
                freed_bytes += sz
                archived_count += 1
            except Exception as e:
                print(f"Error removing {p}: {e}", file=sys.stderr)

    print(f"🎉 Freed {freed_bytes / (1024*1024):.2f} MB in {splits_dir}.")
    return {"archived": archived_count, "freed_bytes": freed_bytes}


def roll_prompt_and_response_tars(
    dest_dir: Path,
    keep_recent_hours: float = 36.0,
    dry_run: bool = False,
) -> dict:
    """
    Drains uncompressed staging archives created by `tar -rvf` (raw_prompts.tar.gz
    and raw_responses.tar.gz) into true gzip-compressed seasonal quarter archives:
      - raw_prompts_<YYYY>_Q<1..4>_*.tar.gz
      - raw_responses_<YYYY>_Q<1..4>_*.tar.gz
    Leaves only recent (<keep_recent_hours) entries in uncompressed raw_responses.tar.gz
    so `tar -rvf` and same-day Slack pick readers continue working seamlessly.
    """
    now = time.time()
    recent_cutoff = now - (keep_recent_hours * 3600.0)
    rolled_total = 0

    for prefix, staging_name, keep_recent_staging in (
        ("raw_prompts", "raw_prompts.tar.gz", False),
        ("raw_responses", "raw_responses.tar.gz", True),
    ):
        staging_path = dest_dir / staging_name
        if not staging_path.is_file() or staging_path.stat().st_size == 0:
            continue

        dedup: dict[str, tuple[tarfile.TarInfo, bytes]] = {}
        try:
            with tarfile.open(staging_path, "r:*") as tf:
                for m in tf.getmembers():
                    if not m.isfile():
                        continue
                    f = tf.extractfile(m)
                    if f is None:
                        continue
                    dedup[m.name] = (m, f.read())
        except Exception as err:
            print(f"Warning reading staging archive {staging_path}: {err}", file=sys.stderr)
            continue

        if not dedup:
            continue

        by_quarter: dict[str, list[tuple[tarfile.TarInfo, bytes]]] = defaultdict(list)
        recent_entries: list[tuple[tarfile.TarInfo, bytes]] = []
        for name, (ti, data) in dedup.items():
            dt = infer_item_datetime(name, ti.mtime)
            by_quarter[get_betting_quarter(dt)].append((ti, data))
            if keep_recent_staging and ti.mtime and ti.mtime >= recent_cutoff:
                recent_entries.append((ti, data))

        print(
            f"\n📁 Rolling {staging_name} ({len(dedup)} unique files) -> quarterly .tar.gz: "
            f"{dict((k, len(v)) for k, v in sorted(by_quarter.items()))}"
        )
        if dry_run:
            continue

        for qlabel, entries in sorted(by_quarter.items()):
            q_archive = dest_dir / f"{prefix}_{qlabel}.tar.gz"
            cnt = add_raw_members_to_tar_gz(q_archive, entries)
            rolled_total += cnt
            print(f"   ✅ Compressed {cnt} entries into {q_archive.name}")

        # Update or remove uncompressed staging file so `tar -rvf` continues working
        if recent_entries:
            tmp_plain = staging_path.with_suffix(".tmp.plain.tar")
            with tarfile.open(tmp_plain, "w") as plain_tf:
                for ti, data in recent_entries:
                    info = tarfile.TarInfo(name=ti.name)
                    info.size = len(data)
                    info.mtime = ti.mtime
                    info.mode = ti.mode or 0o644
                    plain_tf.addfile(info, io.BytesIO(data))
            os.replace(tmp_plain, staging_path)
        else:
            staging_path.unlink()

    return {"rolled": rolled_total}


def main():
    parser = argparse.ArgumentParser(
        description="Archive aged splits, prompts, and responses into seasonal quarter .tar.gz archives."
    )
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
        "--skip-prompts",
        action="store_true",
        help="Skip rolling raw_prompts.tar.gz and raw_responses.tar.gz into quarterly .tar.gz archives",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate run without creating archives or deleting files",
    )

    args = parser.parse_args()

    archive_todays_splits(
        splits_dir=args.todays_dir,
        dest_dir=args.dest_dir,
        days=args.days,
        dry_run=args.dry_run,
    )

    if args.archive_pikkit:
        archive_pikkit_splits(
            splits_dir=args.pikkit_dir,
            dest_dir=args.dest_dir,
            days=args.pikkit_days,
            dry_run=args.dry_run,
        )

    if not args.skip_prompts:
        roll_prompt_and_response_tars(
            dest_dir=args.dest_dir,
            dry_run=args.dry_run,
        )


if __name__ == "__main__":
    main()
