#!/usr/bin/env python3
"""
pikkit_cache.py

Centralized cache lookup and storage helper for Pikkit API event responses.
Ensures responses are stored and read as compressed .json.gz files,
with fallbacks to raw .json and archived responses in ~/tmp/responses/*.tar.gz
and other historical archives.
"""

import atexit
import glob
import gzip
import json
import os
import tarfile
from typing import Optional, Tuple

REPO_DIR = os.path.dirname(os.path.abspath(__file__))

# In-memory index of open archive handles:
# path -> {"tar": tarfile.TarFile, "members": dict[basename -> tarfile.TarInfo]}
_OPEN_ARCHIVES = {}


def _get_archive_index(tar_path: str):
    """Lazily opens and indexes a tar archive's member names for O(1) lookup."""
    if tar_path in _OPEN_ARCHIVES:
        return _OPEN_ARCHIVES[tar_path]

    if not os.path.isfile(tar_path) or os.path.getsize(tar_path) == 0:
        return None

    try:
        tf = tarfile.open(tar_path, "r:*")
        members = {}
        for m in tf.getmembers():
            if m.isfile():
                base = os.path.basename(m.name)
                members[base] = m
        _OPEN_ARCHIVES[tar_path] = {"tar": tf, "members": members}
        return _OPEN_ARCHIVES[tar_path]
    except Exception as exc:
        print(f"[pikkit_cache] Warning: could not index archive {tar_path}: {exc}")
        return None


def close_cached_archives():
    """Closes all cached tar file handles."""
    global _OPEN_ARCHIVES
    for entry in _OPEN_ARCHIVES.values():
        try:
            entry["tar"].close()
        except Exception:
            pass
    _OPEN_ARCHIVES = {}


atexit.register(close_cached_archives)


def get_default_search_dirs() -> list[str]:
    """Returns canonical search directories for Pikkit response files."""
    return [
        os.path.join(REPO_DIR, "pikkit_splits"),
        os.path.join(REPO_DIR, "pikkit_db", "clean"),
        os.path.expanduser("~/tmp/pikkit_db_clean"),
    ]


def get_default_archive_paths() -> list[str]:
    """Returns canonical list of archive tar paths to search if not found on disk."""
    archives = []
    # 1. ~/tmp/responses/*.tar.gz and *.tar
    resp_dir = os.path.expanduser("~/tmp/responses")
    if os.path.isdir(resp_dir):
        archives.extend(sorted(glob.glob(os.path.join(resp_dir, "*.tar.gz"))))
        archives.extend(sorted(glob.glob(os.path.join(resp_dir, "*.tar"))))

    # 2. Known local archives
    extra_known = [
        os.path.expanduser("~/tmp/dk-and-circa-latest/pikkit_responses.tar.gz"),
        os.path.expanduser("~/tmp/pikkit_response.tar.gz"),
        os.path.expanduser("~/tmp/pikkit_responses.tar.gz"),
    ]
    for p in extra_known:
        if os.path.isfile(p) and p not in archives:
            archives.append(p)

    return archives


def find_cached_response(
    event_id: str,
    extra_dirs: Optional[list[str]] = None,
    check_archives: bool = True,
    archive_paths: Optional[list[str]] = None,
) -> Tuple[Optional[dict], Optional[str]]:
    """
    Searches for response_{event_id}.json.gz (or legacy .json) across standard
    cache directories and optional tar.gz archives.

    Returns:
        (event_data_dict, file_or_member_path) if found, else (None, None).
    """
    if not event_id:
        return None, None

    event_id_str = str(event_id).strip()

    # 1. Search filesystem directories (fastest)
    dirs = get_default_search_dirs()
    if extra_dirs:
        dirs.extend(extra_dirs)

    # Prioritize .json.gz over .json
    file_candidates = [
        f"response_{event_id_str}.json.gz",
        f"response_{event_id_str}.json",
    ]

    for sdir in dirs:
        if not os.path.isdir(sdir):
            continue
        for fname in file_candidates:
            full_p = os.path.join(sdir, fname)
            if os.path.isfile(full_p) and os.path.getsize(full_p) > 0:
                try:
                    if full_p.endswith(".gz"):
                        with gzip.open(full_p, "rt", encoding="utf-8") as f:
                            data = json.load(f)
                    else:
                        with open(full_p, "r", encoding="utf-8") as f:
                            data = json.load(f)
                    if data:
                        return data, full_p
                except Exception:
                    pass

    # 2. Search tar archives if requested
    if check_archives:
        arch_list = archive_paths or get_default_archive_paths()
        target_names = [
            f"response_{event_id_str}.json.gz",
            f"response_{event_id_str}.json",
            f"raw_response_{event_id_str}.json",
            f"raw_response_{event_id_str}.txt",
        ]

        for apath in arch_list:
            idx = _get_archive_index(apath)
            if not idx:
                continue

            tf = idx["tar"]
            members = idx["members"]

            matched_member = None
            for tname in target_names:
                if tname in members:
                    matched_member = members[tname]
                    break

            if matched_member:
                try:
                    f = tf.extractfile(matched_member)
                    if f:
                        if matched_member.name.endswith(".gz"):
                            with gzip.GzipFile(fileobj=f) as gz_f:
                                data = json.load(gz_f)
                        else:
                            content = f.read().decode("utf-8", errors="replace").strip()
                            # Handle raw responses that might contain markdown fences or text
                            if content.startswith("```"):
                                content = content.strip("`").strip()
                                if content.startswith("json"):
                                    content = content[4:].strip()
                            data = json.loads(content)
                        if data:
                            return data, f"{apath}:{matched_member.name}"
                except Exception:
                    pass

    return None, None


# Alias for backward compatibility with existing scripts
find_cached_response_file = find_cached_response


def save_cached_response(
    event_id: str,
    event_data: dict,
    target_dir: str = "pikkit_splits",
    mirror_clean: bool = True,
) -> str:
    """
    Saves an event response to disk as a compressed .json.gz file.
    Optionally mirrors to pikkit_db/clean/response_{event_id}.json.gz.

    Returns the absolute path to the primary saved .json.gz file.
    """
    if not event_id or not event_data:
        return ""

    event_id_str = str(event_id).strip()

    # Primary save to target_dir (default: pikkit_splits)
    if not os.path.isabs(target_dir):
        primary_dir = os.path.join(REPO_DIR, target_dir)
    else:
        primary_dir = target_dir

    os.makedirs(primary_dir, exist_ok=True)
    primary_file = os.path.join(primary_dir, f"response_{event_id_str}.json.gz")

    tmp_file = primary_file + ".tmp"
    with gzip.open(tmp_file, "wt", encoding="utf-8") as f:
        json.dump(event_data, f, indent=2)
    os.replace(tmp_file, primary_file)

    # Optional mirror to pikkit_db/clean
    if mirror_clean:
        clean_dir = os.path.join(REPO_DIR, "pikkit_db", "clean")
        try:
            os.makedirs(clean_dir, exist_ok=True)
            clean_file = os.path.join(clean_dir, f"response_{event_id_str}.json.gz")
            tmp_clean = clean_file + ".tmp"
            with gzip.open(tmp_clean, "wt", encoding="utf-8") as f_clean:
                json.dump(event_data, f_clean)
            os.replace(tmp_clean, clean_file)
        except Exception:
            pass

    return primary_file
