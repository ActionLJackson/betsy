import contextlib
import fcntl
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path


LOCK_FILE_PATH = os.path.join(tempfile.gettempdir(), "betsy_pikkit_api.lock")
TIMESTAMP_FILE_PATH = os.path.join(tempfile.gettempdir(), "betsy_pikkit_last_call.ts")
DEFAULT_MIN_INTERVAL = 10.0  # seconds between API requests system-wide (enforced minimum >= 10s)

_local_lock_mutex = threading.Lock()
# Maps lock_file (normalized abs path) -> {"fd": file_obj, "depth": int, "thread_id": int, "metadata": dict}
_local_lock_state = {}


class PikkitLockBusy(Exception):
    """Raised when the Pikkit API lock cannot be acquired in non-blocking mode."""
    pass


class PikkitLockTimeout(Exception):
    """Raised when waiting to acquire the Pikkit API lock times out."""
    pass


class PikkitLock:
    """
    Cross-process mutex lock for Pikkit API operations using fcntl.flock.
    Re-entrant within the same thread so nested calls (e.g. main() -> refresh_single_pikkit_event())
    do not deadlock or raise lock busy errors.
    Automatically released by the kernel if the holding process terminates or crashes.
    """

    def __init__(self, lock_file=LOCK_FILE_PATH, caller="unknown"):
        self.lock_file = os.path.abspath(lock_file)
        self.caller = caller
        self._fd = None
        self._is_owner = False

    def acquire(self, blocking=True, timeout=30.0, retry_interval=0.2):
        """
        Acquires exclusive lock.
        - blocking=False: Returns True if acquired, raises PikkitLockBusy if held by another process/thread.
        - blocking=True: Waits up to `timeout` seconds. Returns True if acquired, raises PikkitLockTimeout.
        """
        current_tid = threading.get_ident()
        start_time = time.monotonic()

        while True:
            need_sleep = False
            with _local_lock_mutex:
                if self.lock_file in _local_lock_state:
                    state = _local_lock_state[self.lock_file]
                    if state["thread_id"] == current_tid:
                        # Re-entrant acquisition within the same thread
                        state["depth"] += 1
                        self._fd = state["fd"]
                        self._is_owner = True
                        return True
                    else:
                        # Held by another thread in this process
                        if not blocking:
                            raise PikkitLockBusy(
                                f"Pikkit API is currently locked by another thread in this process."
                            )
                        elapsed = time.monotonic() - start_time
                        if elapsed >= timeout:
                            raise PikkitLockTimeout(
                                f"Timed out after {timeout:.1f}s waiting for Pikkit API lock."
                            )
                        need_sleep = True

            if need_sleep:
                time.sleep(retry_interval)
                continue

            # Attempt OS-level flock
            fd = open(self.lock_file, "a+")
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                metadata = {
                    "pid": os.getpid(),
                    "caller": self.caller,
                    "cmd": " ".join(sys.argv),
                    "started_at": time.time(),
                }
                try:
                    fd.seek(0)
                    fd.truncate()
                    fd.write(json.dumps(metadata) + "\n")
                    fd.flush()
                except Exception:
                    pass

                with _local_lock_mutex:
                    # Double check under mutex
                    if self.lock_file in _local_lock_state:
                        # Another thread just acquired it
                        fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
                        fd.close()
                        continue

                    _local_lock_state[self.lock_file] = {
                        "fd": fd,
                        "depth": 1,
                        "thread_id": current_tid,
                        "metadata": metadata,
                    }
                self._fd = fd
                self._is_owner = True
                return True
            except (BlockingIOError, OSError):
                try:
                    fd.close()
                except Exception:
                    pass

                if not blocking:
                    raise PikkitLockBusy(
                        f"Pikkit API is currently locked by another process (see {self.lock_file})."
                    )

                elapsed = time.monotonic() - start_time
                if elapsed >= timeout:
                    raise PikkitLockTimeout(
                        f"Timed out after {timeout:.1f}s waiting for Pikkit API lock."
                    )

                time.sleep(retry_interval)

    def release(self):
        """Releases the lock and closes the file descriptor when depth reaches 0."""
        if not self._is_owner:
            return

        with _local_lock_mutex:
            state = _local_lock_state.get(self.lock_file)
            if state is not None and state["thread_id"] == threading.get_ident():
                state["depth"] -= 1
                if state["depth"] <= 0:
                    fd = state["fd"]
                    try:
                        fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
                    except Exception:
                        pass
                    try:
                        fd.close()
                    except Exception:
                        pass
                    del _local_lock_state[self.lock_file]
            self._is_owner = False
            self._fd = None

    def __enter__(self):
        self.acquire(blocking=True)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()


@contextlib.contextmanager
def pikkit_lock(blocking=True, timeout=30.0, caller=None, lock_file=LOCK_FILE_PATH):
    """
    Context manager for Pikkit API lock.
    Example:
        with pikkit_lock(blocking=False):
            # perform Pikkit batch work
    """
    caller_str = caller or (Path(sys.argv[0]).name if sys.argv else "unknown")
    lock = PikkitLock(lock_file=lock_file, caller=caller_str)
    lock.acquire(blocking=blocking, timeout=timeout)
    try:
        yield lock
    finally:
        lock.release()


def is_pikkit_busy(lock_file=LOCK_FILE_PATH):
    """
    Checks if another process (or current process) currently holds the Pikkit lock without blocking.
    Returns (is_busy: bool, metadata: dict).
    """
    norm_path = os.path.abspath(lock_file)
    with _local_lock_mutex:
        if norm_path in _local_lock_state and _local_lock_state[norm_path]["depth"] > 0:
            return True, dict(_local_lock_state[norm_path].get("metadata", {}))

    try:
        fd = open(norm_path, "a+")
    except Exception:
        return False, {}

    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        # We were able to acquire it, so nobody else was holding it
        fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
        fd.close()
        return False, {}
    except (BlockingIOError, OSError):
        # Locked by another process. Try to read metadata
        metadata = {}
        try:
            fd.seek(0)
            content = fd.read().strip()
            if content:
                metadata = json.loads(content)
        except Exception:
            pass
        finally:
            try:
                fd.close()
            except Exception:
                pass
        return True, metadata


def enforce_pikkit_rate_limit(min_interval=DEFAULT_MIN_INTERVAL, ts_file=TIMESTAMP_FILE_PATH):
    """
    Guarantees at least `min_interval` seconds elapse between any two Pikkit HTTP calls
    system-wide across all processes. The shared system-wide timestamp always enforces a
    floor of DEFAULT_MIN_INTERVAL (10s), even if a caller asks for less.
    """
    if os.path.abspath(ts_file) == os.path.abspath(TIMESTAMP_FILE_PATH):
        min_interval = max(float(min_interval or 0), DEFAULT_MIN_INTERVAL)
    now = time.time()
    last_call = 0.0

    if os.path.exists(ts_file):
        try:
            with open(ts_file, "r") as f:
                content = f.read().strip()
                if content:
                    last_call = float(content)
        except Exception:
            last_call = 0.0

    elapsed = now - last_call
    if elapsed < min_interval:
        sleep_needed = min_interval - elapsed
        time.sleep(sleep_needed)

    # Record updated timestamp
    try:
        with open(ts_file, "w") as f:
            f.write(f"{time.time():.6f}\n")
    except Exception:
        pass
