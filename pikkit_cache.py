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
    """Returns canonical list of Pikkit archive .tar.gz paths (newest quarter first)."""
    archives = []
    resp_dir = os.path.expanduser("~/tmp/responses")
    if os.path.isdir(resp_dir):
        # Prioritize Pikkit response quarterly tar.gz archives first (avoid indexing prompt/AI tars unnecessarily)
        pikkit_tars = sorted(glob.glob(os.path.join(resp_dir, "pikkit_responses_*.tar.gz")), reverse=True)
        archives.extend(pikkit_tars)
        for p in sorted(glob.glob(os.path.join(resp_dir, "*.tar.gz")), reverse=True):
            base = os.path.basename(p)
            if base.startswith(("raw_prompts", "raw_responses", "todays_splits")):
                continue
            if p not in archives:
                archives.append(p)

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


PREGAME_STATUSES = {"not_started", "notstarted", "open", "scheduled", "pre_match", ""}


def _read_existing_json_gz(path: str) -> Optional[dict]:
    if not path or not os.path.isfile(path) or os.path.getsize(path) == 0:
        return None
    try:
        if path.endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8") as f:
                return json.load(f)
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _is_within_tipoff_window(info_dict: Optional[dict]) -> bool:
    """
    Returns True if the event is still pre-game OR within 20 minutes after
    scheduled start_time (45 minutes for 00:00:00 ET midnight games) and not already closed/final.
    """
    if not isinstance(info_dict, dict):
        return False
    status = str(info_dict.get("status") or "").strip().lower()
    if status in ("closed", "final", "finished", "completed", "ended"):
        return False
    if status in PREGAME_STATUSES:
        return True
    st_raw = info_dict.get("start_time")
    if not st_raw:
        return False
    try:
        from datetime import datetime, time as dtime, timedelta, timezone
        from zoneinfo import ZoneInfo
        dt_utc = datetime.fromisoformat(str(st_raw).replace("Z", "+00:00"))
        dt_et = dt_utc.astimezone(ZoneInfo("America/New_York"))
        grace_min = 45 if dt_et.time() == dtime(0, 0) else 20
        now_utc = datetime.now(timezone.utc)
        return now_utc <= (dt_utc + timedelta(minutes=grace_min))
    except Exception:
        return False


def _preserve_pregame_fields(new_data: dict, existing_data: Optional[dict]) -> dict:
    """
    Preserves pre-game `popular_prop_markets`, `community`, `line_movement`, and `odds`
    when a live or completed Pikkit poll after the tipoff window would otherwise overwrite the
    tipoff snapshot. Also upgrades stale early-day `_pregame_snapshot` entries if they missed
    >15% of the game's handle (`snap_vol < 0.85 * new_vol`).
    """
    if not isinstance(new_data, dict) or not isinstance(existing_data, dict):
        return new_data

    new_info = new_data.get("info") if isinstance(new_data.get("info"), dict) else {}
    old_info = existing_data.get("info") if isinstance(existing_data.get("info"), dict) else {}
    new_status = str(new_info.get("status") or "").strip().lower()
    old_status = str(old_info.get("status") or "").strip().lower()
    new_is_pregame = _is_within_tipoff_window(new_info)
    old_is_pregame = (old_status in PREGAME_STATUSES) or _is_within_tipoff_window(old_info)

    merged = dict(new_data)

    # 1. Never wipe `popular_prop_markets` if the existing cache captured it before tipoff
    if not merged.get("popular_prop_markets") and existing_data.get("popular_prop_markets"):
        merged["popular_prop_markets"] = existing_data["popular_prop_markets"]

    # 2. If incoming data is still within the tipoff window, refresh `_pregame_snapshot`
    #    with the latest tipoff numbers so any post-window poll has the final tipoff snapshot.
    if new_is_pregame:
        merged["_pregame_snapshot"] = {
            "status": "not_started",
            "community": merged.get("community") or existing_data.get("community"),
            "line_movement": merged.get("line_movement") or existing_data.get("line_movement"),
            "odds": merged.get("odds") or existing_data.get("odds"),
            "popular_prop_markets": merged.get("popular_prop_markets") or existing_data.get("popular_prop_markets"),
            "popular_picks": merged.get("popular_picks") or existing_data.get("popular_picks"),
        }
    else:
        # Incoming poll is after the tipoff window (or final): preserve tipoff snapshot,
        # but upgrade community/line_movement if the prior snapshot was an early-day poll
        # that captured < 85% of current handle.
        new_comm = merged.get("community") if isinstance(merged.get("community"), dict) else {}
        new_vol = float(new_comm.get("total_wagered") or 0)
        existing_snap = existing_data.get("_pregame_snapshot") if isinstance(existing_data.get("_pregame_snapshot"), dict) else None

        if existing_snap and not merged.get("_pregame_snapshot"):
            snap_comm = existing_snap.get("community") if isinstance(existing_snap.get("community"), dict) else {}
            snap_vol = float(snap_comm.get("total_wagered") or 0)
            if new_comm and (not snap_comm or (new_vol > 0 and snap_vol < 0.85 * new_vol)):
                upgraded_snap = dict(existing_snap)
                upgraded_snap["community"] = new_comm
                if merged.get("line_movement"):
                    upgraded_snap["line_movement"] = merged.get("line_movement")
                merged["_pregame_snapshot"] = upgraded_snap
            else:
                merged["_pregame_snapshot"] = existing_snap
        elif old_is_pregame and not merged.get("_pregame_snapshot"):
            old_comm = existing_data.get("community") if isinstance(existing_data.get("community"), dict) else {}
            old_vol = float(old_comm.get("total_wagered") or 0)
            keep_old_comm = bool(old_comm and old_vol > 0 and (new_vol <= 0 or old_vol >= 0.85 * new_vol))
            merged["_pregame_snapshot"] = {
                "status": old_status or "not_started",
                "community": existing_data.get("community") if keep_old_comm else (new_comm or existing_data.get("community")),
                "line_movement": existing_data.get("line_movement") if keep_old_comm else (merged.get("line_movement") or existing_data.get("line_movement")),
                "odds": existing_data.get("odds"),
                "popular_prop_markets": existing_data.get("popular_prop_markets"),
                "popular_picks": existing_data.get("popular_picks"),
            }

        if merged.get("line_movement") is None and existing_data.get("line_movement") is not None:
            merged["line_movement"] = existing_data.get("line_movement")

    return merged


def save_cached_response(
    event_id: str,
    event_data: dict,
    target_dir: str = "pikkit_splits",
    mirror_clean: bool = False,
) -> str:
    """
    Saves an event response to disk as a compressed .json.gz file (never raw .json),
    which `archive_splits.py` subsequently rolls into quarterly `pikkit_responses_<YYYY>_Q*.tar.gz`.
    Automatically preserves pre-game prop markets & pre-kickoff splits inside
    `_pregame_snapshot` if an earlier pre-game file or `.tar.gz` archive entry exists.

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
    legacy_raw_json = os.path.join(primary_dir, f"response_{event_id_str}.json")
    clean_dir = os.path.join(REPO_DIR, "pikkit_db", "clean")
    clean_file = os.path.join(clean_dir, f"response_{event_id_str}.json.gz")

    existing_data = (
        _read_existing_json_gz(primary_file)
        or _read_existing_json_gz(legacy_raw_json)
        or _read_existing_json_gz(clean_file)
    )
    if existing_data is None:
        existing_data, _ = find_cached_response(event_id_str, check_archives=True)
    data_to_save = _preserve_pregame_fields(event_data, existing_data)

    tmp_file = primary_file + ".tmp"
    with gzip.open(tmp_file, "wt", encoding="utf-8") as f:
        json.dump(data_to_save, f, separators=(",", ":"))
    os.replace(tmp_file, primary_file)

    # Remove any legacy uncompressed .json duplicate if present
    if os.path.isfile(legacy_raw_json):
        try:
            os.remove(legacy_raw_json)
        except Exception:
            pass

    # Optional mirror to pikkit_db/clean (disabled by default to avoid loose duplicate files)
    if mirror_clean:
        try:
            os.makedirs(clean_dir, exist_ok=True)
            tmp_clean = clean_file + ".tmp"
            with gzip.open(tmp_clean, "wt", encoding="utf-8") as f_clean:
                json.dump(data_to_save, f_clean, separators=(",", ":"))
            os.replace(tmp_clean, clean_file)
        except Exception:
            pass

    return primary_file
