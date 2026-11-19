#!/usr/bin/env python3
"""Unit tests for distributed AI inference safety, atomic claiming, and crash recovery."""

import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

REPO_DIR = Path(__file__).resolve().parent
DJANGO_DIR = REPO_DIR / "django"
for p in (str(DJANGO_DIR), str(REPO_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

import django
django.setup()

import neo_ai_worker  # noqa: E402
from sports import analysis  # noqa: E402
from sports.models import ModelAnalysisAttempt  # noqa: E402


class FakeCursor:
    def __init__(self, fetchone_results=None, fetchall_results=None):
        self.fetchone_results = list(fetchone_results or [])
        self.fetchall_results = list(fetchall_results or [])
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        if self.fetchone_results:
            return self.fetchone_results.pop(0)
        return None

    def fetchall(self):
        if self.fetchall_results:
            return self.fetchall_results.pop(0)
        return []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeConnection:
    def __init__(self, cursor_obj):
        self.cursor_obj = cursor_obj
        self.autocommit = False
        self.closed = False

    def cursor(self):
        return self.cursor_obj

    def close(self):
        self.closed = True


class TestRunAttemptAtomicClaimAndLock(unittest.TestCase):
    def _make_attempt(self, pk=42, provider="gemini", status=ModelAnalysisAttempt.STATUS_PENDING):
        snapshot = SimpleNamespace(
            pk="00000000-0000-0000-0000-000000000042",
            sports_data_id=999,
            selection_text="Team A -3.5",
            raw_data={"database": {"game": {"id": 999}}},
        )
        return SimpleNamespace(
            pk=pk,
            snapshot_id=snapshot.pk,
            snapshot=snapshot,
            provider=provider,
            status=status,
            requested_by=None,
        )

    def test_run_attempt_skips_when_already_claimed_by_peer_worker(self):
        attempt = self._make_attempt(pk=101, provider="gemini", status=ModelAnalysisAttempt.STATUS_PENDING)

        select_qs = MagicMock()
        select_qs.get.return_value = attempt

        claim_qs = MagicMock()
        claim_qs.update.return_value = 0  # Peer worker claimed it first

        with patch.object(analysis.ModelAnalysisAttempt.objects, "select_related", return_value=select_qs), \
             patch.object(analysis.ModelAnalysisAttempt.objects, "filter", return_value=claim_qs), \
             patch.object(analysis.subprocess, "Popen") as mock_popen, \
             patch.object(analysis, "generate_fundamental_markdown_from_context") as mock_ctx:
            analysis.run_attempt(101)

        mock_popen.assert_not_called()
        mock_ctx.assert_not_called()
        claim_qs.update.assert_called_once()

    def test_run_attempt_holds_agy_execution_lock_across_popen_and_communicate(self):
        attempt = self._make_attempt(pk=202, provider="gemini", status=ModelAnalysisAttempt.STATUS_PENDING)
        lock_state = {"held": False, "popen_inside_lock": False, "comm_inside_lock": False, "released": False}

        @contextmanager
        def spy_agy_lock():
            lock_state["held"] = True
            try:
                yield
            finally:
                lock_state["held"] = False
                lock_state["released"] = True

        select_qs = MagicMock()
        select_qs.get.return_value = attempt

        claim_qs = MagicMock()
        claim_qs.update.return_value = 1

        status_qs = MagicMock()
        status_qs.values_list.return_value.first.return_value = ModelAnalysisAttempt.STATUS_RUNNING

        empty_qs = MagicMock()
        empty_qs.exists.return_value = True

        def fake_filter(**kwargs):
            if kwargs == {"pk": 202, "status": ModelAnalysisAttempt.STATUS_PENDING}:
                return claim_qs
            if kwargs == {"pk": 202}:
                return status_qs
            return empty_qs

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0

        def fake_communicate(timeout=None):
            lock_state["comm_inside_lock"] = lock_state["held"]
            # Simulate script writing approval.md before exiting
            approval_file = analysis.REPO_DIR / "gemini" / "approval.md"
            approval_file.write_text("Prediction Score: 7.5/10\nStrong run edge.", encoding="utf-8")
            return (b"", b"")

        mock_proc.communicate.side_effect = fake_communicate

        def fake_popen(*args, **kwargs):
            lock_state["popen_inside_lock"] = lock_state["held"]
            return mock_proc

        with patch.object(analysis, "agy_execution_lock", side_effect=spy_agy_lock), \
             patch.object(analysis.ModelAnalysisAttempt.objects, "select_related", return_value=select_qs), \
             patch.object(analysis.ModelAnalysisAttempt.objects, "filter", side_effect=fake_filter), \
             patch.object(analysis, "generate_fundamental_markdown_from_context", return_value="# ctx"), \
             patch.object(analysis, "sync_snapshot_to_temp_picks"), \
             patch.object(analysis.subprocess, "Popen", side_effect=fake_popen):
            try:
                analysis.run_attempt(202)
            finally:
                approval_file = analysis.REPO_DIR / "gemini" / "approval.md"
                if approval_file.exists():
                    approval_file.unlink()

        self.assertTrue(lock_state["popen_inside_lock"], "Popen must run inside agy_execution_lock")
        self.assertTrue(lock_state["comm_inside_lock"], "proc.communicate() must run inside agy_execution_lock")
        self.assertTrue(lock_state["released"], "agy_execution_lock must be released after completion")

    def test_disabled_grok_returns_if_peer_already_transitioned(self):
        attempt = self._make_attempt(pk=303, provider="grok", status=ModelAnalysisAttempt.STATUS_PENDING)
        select_qs = MagicMock()
        select_qs.get.return_value = attempt

        claim_qs = MagicMock()
        claim_qs.update.return_value = 0

        with patch.object(analysis, "is_grok_disabled", return_value=True), \
             patch.object(analysis.ModelAnalysisAttempt.objects, "select_related", return_value=select_qs), \
             patch.object(analysis.ModelAnalysisAttempt.objects, "filter", return_value=claim_qs), \
             patch.object(analysis, "queue_provider") as mock_queue:
            analysis.run_attempt(303)

        mock_queue.assert_not_called()


class TestNeoAIWorkerPublisherGuardAndRecovery(unittest.TestCase):
    def test_publisher_guard_rejects_replica_database(self):
        cur = FakeCursor(fetchone_results=[(False,)])
        fake_conn = FakeConnection(cur)

        with self.assertRaises(neo_ai_worker.PrimaryDBVerificationError):
            neo_ai_worker.open_verified_primary_connection(
                "dbname='sports' user='postgres' host='127.0.0.1' port='15432'",
                connect_fn=lambda *_args, **_kwargs: fake_conn,
            )

        self.assertTrue(fake_conn.closed)

    def test_publisher_guard_accepts_primary_database(self):
        cur = FakeCursor(fetchone_results=[(True,)])
        fake_conn = FakeConnection(cur)

        conn = neo_ai_worker.open_verified_primary_connection(
            "dbname='sports' user='postgres' host='127.0.0.1' port='15432'",
            connect_fn=lambda *_args, **_kwargs: fake_conn,
        )

        self.assertIs(conn, fake_conn)
        self.assertFalse(fake_conn.closed)

    def test_inflight_recovery_resets_running_attempts_to_pending(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            inflight_file = Path(tmpdir) / "inflight.json"
            tracker = neo_ai_worker.InflightTracker(path=inflight_file)
            tracker.add(101)
            tracker.add(202)
            self.assertEqual(tracker.load_ids(), [101, 202])

            cur = FakeCursor(
                fetchone_results=[(True,)],
                fetchall_results=[[(101,), (202,)]],
            )
            fake_conn = FakeConnection(cur)

            reset_ids = tracker.recover_inflight_attempts(fake_conn)

            self.assertEqual(reset_ids, [101, 202])
            self.assertEqual(tracker.load_ids(), [])
            self.assertEqual(len(cur.executed), 2)
            self.assertIn("SET status = 'pending'", cur.executed[1][0])
            self.assertEqual(cur.executed[1][1], ([101, 202],))

    def test_inflight_recovery_preserves_ids_if_not_primary(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            inflight_file = Path(tmpdir) / "inflight.json"
            tracker = neo_ai_worker.InflightTracker(path=inflight_file)
            tracker.add(555)

            cur = FakeCursor(fetchone_results=[(False,)])
            fake_conn = FakeConnection(cur)

            with self.assertRaises(neo_ai_worker.PrimaryDBVerificationError):
                tracker.recover_inflight_attempts(fake_conn)

            self.assertEqual(tracker.load_ids(), [555])


if __name__ == "__main__":
    unittest.main()
