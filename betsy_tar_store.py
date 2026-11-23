#!/usr/bin/env python3
"""
betsy_tar_store.py
==================
Library & CLI for storing and reading Betsy's archived payloads strictly inside
separate, true gzip-compressed seasonal `.tar.gz` archives in `~/tmp/responses/`:

  1. AI Prompts   -> `raw_prompts_<YYYY>_Q<1..4>_*.tar.gz`
  2. AI Responses -> `raw_responses_<YYYY>_Q<1..4>_*.tar.gz`
  3. Pikkit JSON  -> `pikkit_responses_<YYYY>_Q<1..4>_*.tar.gz`

Features:
- Separate `.tar.gz` archives for prompts vs responses (never mixed).
- True gzip compression (`tarfile.open(..., "w:gz", compresslevel=6)`) — replaces
  legacy `tar -rvf` which produced uncompressed plain `.tar` files.
- Exclusive per-archive `flock` locking so concurrent model runners (OpenAI, Claude,
  Gemini, GPT-OSS) never race when appending.
- `O(1)` lazy in-memory tar member indexing for fast library reads (`read_response`,
  `read_prompt`) without unpacking files to disk.

CLI Usage (drop-in replacement for `tar -rvf`):
  python3 betsy_tar_store.py response raw_response_12345.openai.txt
  python3 betsy_tar_store.py prompt full_prompt_12345.md
  python3 betsy_tar_store.py read-response 12345
  python3 betsy_tar_store.py read-prompt 12345
"""

from __future__ import annotations

import argparse
import atexit
import fcntl
import glob
import io
import os
import re
import sys
import tarfile
import tempfile
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

DEFAULT_DEST_DIR = Path(os.environ.get("BETSY_ARCHIVE_DIR", "~/tmp/responses")).expanduser()

DATE_DASH_RE = re.compile(r"(20[12]\d)-([01]\d)-([0-3]\d)")
DATE_COMPACT_RE = re.compile(r"(?<!\d)(20[12]\d)([01]\d)([0-3]\d)(?!\d)")

_INDEX_CACHE: Dict[str, Dict[str, object]] = {}


def close_tar_indexes() -> None:
    """Close any open TarFile handles cached by read_prompt / read_response."""
    global _INDEX_CACHE
    for entry in _INDEX_CACHE.values():
        tf = entry.get("tar")
        if tf is not None:
            try:
                tf.close()  # type: ignore[union-attr]
            except Exception:
                pass
    _INDEX_CACHE = {}


atexit.register(close_tar_indexes)


def get_betting_quarter(dt: datetime) -> str:
    """
    Seasonal quarter bucket label matching archive_splits.py:
      Q1: Jan 01 - Apr 01
      Q2: Apr 02 - Jul 31
      Q3: Aug 01 - Oct 15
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


def infer_item_datetime(name: str, mtime: Optional[float] = None) -> datetime:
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


def write_members_to_tar_gz(
    archive_path: Path,
    new_members: List[Tuple[str, bytes, float]],
    compresslevel: int = 6,
) -> int:
    """
    Atomically merges `(arcname, payload_bytes, mtime)` into a true gzip-compressed
    `.tar.gz` archive, protected by an exclusive file lock for safe concurrency.
    """
    if not new_members:
        return 0

    archive_path = Path(archive_path)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = Path(tempfile.gettempdir()) / f"betsy_tar_{archive_path.name}.lock"

    lock_fd = open(lock_file, "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)

        # Invalidate cached reader handle if open
        cached = _INDEX_CACHE.pop(str(archive_path), None)
        if cached and cached.get("tar"):
            try:
                cached["tar"].close()  # type: ignore[union-attr]
            except Exception:
                pass

        dedup_new: Dict[str, Tuple[bytes, float]] = {}
        for arcname, payload, mt in new_members:
            clean_name = os.path.basename(arcname)
            dedup_new[clean_name] = (payload, mt or time.time())

        tmp_archive = archive_path.with_name(f".{archive_path.name}.{os.getpid()}.tmp.tar.gz")
        try:
            with tarfile.open(tmp_archive, "w:gz", compresslevel=compresslevel) as dst_tf:
                if archive_path.is_file() and archive_path.stat().st_size > 0:
                    try:
                        with tarfile.open(archive_path, "r:*") as src_tf:
                            for member in src_tf.getmembers():
                                if not member.isfile():
                                    continue
                                base = os.path.basename(member.name)
                                if base in dedup_new:
                                    continue
                                f_obj = src_tf.extractfile(member)
                                if f_obj is not None:
                                    info = tarfile.TarInfo(name=base)
                                    info.size = member.size
                                    info.mtime = member.mtime
                                    info.mode = member.mode or 0o644
                                    dst_tf.addfile(info, f_obj)
                    except Exception as read_err:
                        print(f"[betsy_tar_store] Warning reading existing {archive_path}: {read_err}", file=sys.stderr)

                for base_name, (payload, mt) in dedup_new.items():
                    info = tarfile.TarInfo(name=base_name)
                    info.size = len(payload)
                    info.mtime = int(mt)
                    info.mode = 0o644
                    dst_tf.addfile(info, io.BytesIO(payload))

            os.replace(tmp_archive, archive_path)
            return len(dedup_new)
        finally:
            if tmp_archive.exists():
                try:
                    tmp_archive.unlink()
                except Exception:
                    pass
    finally:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fd.close()


def append_files_by_quarter(
    prefix: str,
    file_paths: Iterable[Path],
    dest_dir: Path = DEFAULT_DEST_DIR,
    remove_source: bool = False,
) -> int:
    """
    Appends one or more files into `<dest_dir>/<prefix>_<YYYY>_Q<1..4>_*.tar.gz`.
    `prefix` is e.g. `'raw_prompts'`, `'raw_responses'`, or `'pikkit_responses'`.
    """
    by_quarter: Dict[str, List[Tuple[str, bytes, float, Path]]] = defaultdict(list)
    for raw_p in file_paths:
        p = Path(raw_p)
        if not p.is_file():
            continue
        st = p.stat()
        if st.st_size == 0:
            if remove_source:
                try:
                    p.unlink()
                except Exception:
                    pass
            continue
        payload = p.read_bytes()
        qlabel = get_betting_quarter(infer_item_datetime(p.name, st.st_mtime))
        by_quarter[qlabel].append((p.name, payload, st.st_mtime, p))

    written_total = 0
    for qlabel, items in sorted(by_quarter.items()):
        archive_path = Path(dest_dir) / f"{prefix}_{qlabel}.tar.gz"
        cnt = write_members_to_tar_gz(
            archive_path,
            [(arc, data, mt) for arc, data, mt, _ in items],
        )
        written_total += cnt
        if remove_source and cnt > 0:
            for _, _, _, src_p in items:
                try:
                    src_p.unlink()
                except Exception:
                    pass
    return written_total


def save_prompt(name: str, content: str | bytes, dest_dir: Path = DEFAULT_DEST_DIR, dt: Optional[datetime] = None) -> Path:
    """Save an AI prompt directly into the current quarter's `raw_prompts_<Q>.tar.gz`."""
    now_dt = dt or datetime.now()
    qlabel = get_betting_quarter(now_dt)
    archive_path = Path(dest_dir) / f"raw_prompts_{qlabel}.tar.gz"
    raw_bytes = content.encode("utf-8") if isinstance(content, str) else content
    arcname = name if ("." in os.path.basename(name)) else f"full_prompt_{name}.md"
    write_members_to_tar_gz(archive_path, [(arcname, raw_bytes, now_dt.timestamp())])
    return archive_path


def save_response(name: str, content: str | bytes, dest_dir: Path = DEFAULT_DEST_DIR, dt: Optional[datetime] = None) -> Path:
    """Save an AI response directly into the current quarter's `raw_responses_<Q>.tar.gz`."""
    now_dt = dt or datetime.now()
    qlabel = get_betting_quarter(now_dt)
    archive_path = Path(dest_dir) / f"raw_responses_{qlabel}.tar.gz"
    raw_bytes = content.encode("utf-8") if isinstance(content, str) else content
    arcname = name if ("." in os.path.basename(name)) else f"raw_response_{name}.txt"
    write_members_to_tar_gz(archive_path, [(arcname, raw_bytes, now_dt.timestamp())])
    return archive_path


def _get_indexed_tar(tar_path: str) -> Optional[Dict[str, object]]:
    if not os.path.isfile(tar_path) or os.path.getsize(tar_path) == 0:
        return None
    mtime = os.path.getmtime(tar_path)
    cached = _INDEX_CACHE.get(tar_path)
    if cached and cached.get("mtime") == mtime:
        return cached
    if cached and cached.get("tar"):
        try:
            cached["tar"].close()  # type: ignore[union-attr]
        except Exception:
            pass
    try:
        tf = tarfile.open(tar_path, "r:*")
        members = {os.path.basename(m.name): m for m in tf.getmembers() if m.isfile()}
        entry: Dict[str, object] = {"tar": tf, "members": members, "mtime": mtime}
        _INDEX_CACHE[tar_path] = entry
        return entry
    except Exception:
        return None


def list_archives(prefix: str, dest_dir: Path = DEFAULT_DEST_DIR) -> List[str]:
    """Return quarterly `.tar.gz` archives for `prefix` ordered newest-first."""
    d = str(Path(dest_dir).expanduser())
    quarterly = sorted(glob.glob(os.path.join(d, f"{prefix}_*.tar.gz")), reverse=True)
    legacy = os.path.join(d, f"{prefix}.tar.gz")
    if os.path.isfile(legacy):
        return [legacy, *quarterly]
    return quarterly


def read_member_from_archives(
    prefix: str,
    candidates: List[str],
    substring_fallback: Optional[str] = None,
    suffix_filter: Optional[str] = None,
    dest_dir: Path = DEFAULT_DEST_DIR,
    extra_archives: Optional[List[str]] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Search `<prefix>_*.tar.gz` archives in `O(1)` per archive and return `(text, source_ref)`.
    """
    archives = list_archives(prefix, dest_dir=dest_dir)
    if extra_archives:
        for ea in extra_archives:
            if ea and os.path.isfile(ea) and ea not in archives:
                archives.append(ea)

    for apath in archives:
        idx = _get_indexed_tar(apath)
        if not idx:
            continue
        tf: tarfile.TarFile = idx["tar"]  # type: ignore[assignment]
        members: Dict[str, tarfile.TarInfo] = idx["members"]  # type: ignore[assignment]

        chosen_info = None
        for cand in candidates:
            if cand in members:
                chosen_info = members[cand]
                break

        if chosen_info is None and substring_fallback:
            for mname, minfo in members.items():
                if substring_fallback in mname and (not suffix_filter or mname.endswith(suffix_filter)):
                    chosen_info = minfo
                    break

        if chosen_info is not None:
            f = tf.extractfile(chosen_info)
            if f is not None:
                text = f.read().decode("utf-8", errors="replace")
                if text.strip():
                    return text, f"{apath}:{chosen_info.name}"
    return None, None


def read_response(
    mid_or_name: str | int,
    ext: Optional[str] = None,
    dest_dir: Path = DEFAULT_DEST_DIR,
    extra_archives: Optional[List[str]] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Read an AI response by `mid` or filename from `raw_responses_*.tar.gz`."""
    key = str(mid_or_name).strip()
    if "." in os.path.basename(key):
        cands = [os.path.basename(key)]
        return read_member_from_archives("raw_responses", cands, dest_dir=dest_dir, extra_archives=extra_archives)

    padded = key.zfill(7)
    if ext == ".json":
        cands = [f"raw_response_{key}.json", f"raw_response_{padded}.json"]
        sfx = ".json"
    else:
        cands = [
            f"raw_response_{key}.txt",
            f"raw_response_{key}.openai.txt",
            f"raw_response_{key}.claude.txt",
            f"raw_response_{key}.gemini.txt",
            f"raw_response_{padded}.txt",
            f"raw_response_{padded}.openai.txt",
            f"raw_response_{key}.json",
        ]
        sfx = ext
    return read_member_from_archives(
        "raw_responses",
        cands,
        substring_fallback=key,
        suffix_filter=sfx,
        dest_dir=dest_dir,
        extra_archives=extra_archives,
    )


def read_prompt(
    mid_or_name: str | int,
    dest_dir: Path = DEFAULT_DEST_DIR,
) -> Tuple[Optional[str], Optional[str]]:
    """Read an AI prompt by `mid`/`game_id` or filename from `raw_prompts_*.tar.gz`."""
    key = str(mid_or_name).strip()
    if "." in os.path.basename(key):
        cands = [os.path.basename(key)]
    else:
        cands = [f"full_prompt_{key}.md", f"full_prompt_{key}.txt", f"prompt_{key}.md"]
    return read_member_from_archives(
        "raw_prompts",
        cands,
        substring_fallback=key,
        dest_dir=dest_dir,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Append or read separate true .tar.gz archives for prompts and responses.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    for cmd_name, prefix_help in (
        ("prompt", "Append prompt file(s) to raw_prompts_<YYYY>_Q*.tar.gz"),
        ("response", "Append response file(s) to raw_responses_<YYYY>_Q*.tar.gz"),
    ):
        p_app = sub.add_parser(cmd_name, help=prefix_help)
        p_app.add_argument("files", nargs="+", help="File path(s) to append into the quarterly .tar.gz")
        p_app.add_argument("--rm", action="store_true", help="Remove source file(s) after archiving")
        p_app.add_argument("--dest-dir", type=Path, default=DEFAULT_DEST_DIR)

    p_rr = sub.add_parser("read-response", help="Print a stored AI response from raw_responses_*.tar.gz")
    p_rr.add_argument("target", help="MID or filename")

    p_rp = sub.add_parser("read-prompt", help="Print a stored AI prompt from raw_prompts_*.tar.gz")
    p_rp.add_argument("target", help="Game/Pick ID or filename")

    args = parser.parse_args()
    if args.cmd in ("prompt", "response"):
        prefix = "raw_prompts" if args.cmd == "prompt" else "raw_responses"
        paths = [Path(f) for f in args.files if os.path.isfile(f)]
        if not paths:
            return 0
        append_files_by_quarter(prefix, paths, dest_dir=args.dest_dir, remove_source=args.rm)
        return 0

    if args.cmd == "read-response":
        txt, src = read_response(args.target)
        if txt is None:
            print(f"Not found: {args.target}", file=sys.stderr)
            return 1
        sys.stdout.write(txt)
        return 0

    if args.cmd == "read-prompt":
        txt, src = read_prompt(args.target)
        if txt is None:
            print(f"Not found: {args.target}", file=sys.stderr)
            return 1
        sys.stdout.write(txt)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
