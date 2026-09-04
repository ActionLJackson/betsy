import multiprocessing
import os
import tempfile
import time
import unittest

from pikkit_lock import (
    PikkitLock,
    PikkitLockBusy,
    PikkitLockTimeout,
    enforce_pikkit_rate_limit,
    is_pikkit_busy,
    pikkit_lock,
)


def _child_hold_lock(lock_file, hold_seconds, ready_event):
    with pikkit_lock(blocking=True, timeout=5.0, caller="test_child", lock_file=lock_file):
        ready_event.set()
        time.sleep(hold_seconds)


class TestPikkitLock(unittest.TestCase):
    def setUp(self):
        self.tmp_lock = tempfile.mktemp(suffix=".lock")
        self.tmp_ts = tempfile.mktemp(suffix=".ts")

    def tearDown(self):
        for p in (self.tmp_lock, self.tmp_ts):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass

    def test_basic_acquire_and_release(self):
        lock = PikkitLock(lock_file=self.tmp_lock, caller="unit_test")
        self.assertTrue(lock.acquire(blocking=False))
        self.assertTrue(os.path.exists(self.tmp_lock))
        lock.release()

        # Should be able to acquire again
        self.assertTrue(lock.acquire(blocking=False))
        lock.release()

    def test_context_manager(self):
        lock = PikkitLock(lock_file=self.tmp_lock, caller="unit_test")
        with lock:
            busy, meta = is_pikkit_busy(lock_file=self.tmp_lock)
            self.assertTrue(busy)
            self.assertEqual(meta.get("caller"), "unit_test")

        busy, _ = is_pikkit_busy(lock_file=self.tmp_lock)
        self.assertFalse(busy)

    def test_reentrancy_same_process(self):
        lock1 = PikkitLock(lock_file=self.tmp_lock, caller="outer")
        lock2 = PikkitLock(lock_file=self.tmp_lock, caller="inner")
        with lock1:
            # Re-entrant acquire should succeed without error or deadlock
            with lock2:
                busy, _ = is_pikkit_busy(lock_file=self.tmp_lock)
                self.assertTrue(busy)
            # lock1 still held
            busy, _ = is_pikkit_busy(lock_file=self.tmp_lock)
            self.assertTrue(busy)
        # Fully released
        busy, _ = is_pikkit_busy(lock_file=self.tmp_lock)
        self.assertFalse(busy)

    def test_non_blocking_conflict_raises_busy(self):
        import threading
        lock1 = PikkitLock(lock_file=self.tmp_lock, caller="thread1")
        lock1.acquire(blocking=False)
        
        result = []
        def try_lock2():
            lock2 = PikkitLock(lock_file=self.tmp_lock, caller="thread2")
            try:
                lock2.acquire(blocking=False)
                result.append("acquired")
            except PikkitLockBusy:
                result.append("busy")
            except Exception as e:
                result.append(str(e))

        t = threading.Thread(target=try_lock2)
        t.start()
        t.join()

        lock1.release()
        self.assertEqual(result, ["busy"])

        # Once released, lock2 succeeds
        lock2 = PikkitLock(lock_file=self.tmp_lock, caller="thread2")
        self.assertTrue(lock2.acquire(blocking=False))
        lock2.release()

    def test_timed_wait_timeout(self):
        import threading
        lock1 = PikkitLock(lock_file=self.tmp_lock, caller="thread1")
        lock1.acquire(blocking=False)

        result = []
        def try_lock2():
            lock2 = PikkitLock(lock_file=self.tmp_lock, caller="thread2")
            try:
                lock2.acquire(blocking=True, timeout=0.4, retry_interval=0.1)
                result.append("acquired")
            except PikkitLockTimeout:
                result.append("timeout")
            except Exception as e:
                result.append(str(e))

        t = threading.Thread(target=try_lock2)
        t.start()
        t.join()

        lock1.release()
        self.assertEqual(result, ["timeout"])

    def test_multi_process_mutual_exclusion(self):
        ready_event = multiprocessing.Event()
        proc = multiprocessing.Process(
            target=_child_hold_lock,
            args=(self.tmp_lock, 1.0, ready_event),
        )
        proc.start()
        try:
            # Wait for child to grab lock
            self.assertTrue(ready_event.wait(timeout=5.0))

            # Non-blocking should fail
            busy, meta = is_pikkit_busy(lock_file=self.tmp_lock)
            self.assertTrue(busy)
            self.assertEqual(meta.get("caller"), "test_child")

            lock = PikkitLock(lock_file=self.tmp_lock, caller="parent")
            with self.assertRaises(PikkitLockBusy):
                lock.acquire(blocking=False)

            proc.join(timeout=3.0)
            # After child finishes, should be free
            busy, _ = is_pikkit_busy(lock_file=self.tmp_lock)
            self.assertFalse(busy)
        finally:
            if proc.is_alive():
                proc.terminate()

    def test_rate_limiter_spacing(self):
        start = time.time()
        enforce_pikkit_rate_limit(min_interval=0.3, ts_file=self.tmp_ts)
        enforce_pikkit_rate_limit(min_interval=0.3, ts_file=self.tmp_ts)
        elapsed = time.time() - start
        self.assertGreaterEqual(elapsed, 0.28)


if __name__ == "__main__":
    unittest.main()
