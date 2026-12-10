#!/usr/bin/env python3
"""Unit tests for Watchdog <-> Slack Listener <-> #betsy-watchfrog integration."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

import betsy_watchdog as bw
import watchdog_ai_agent as wai


class WatchdogWatchfrogIntegrationTests(unittest.TestCase):
    def test_openai_api_key_not_required_for_codex_only(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            env_file.write_text(
                "PICKALERTS_SLACK_TOKEN=xoxb-fake\n"
                "DJANGO_SECRET_KEY=secret\n"
                "PIKKIT_SESSION_ID=sess\n"
                "GEMINI_API_KEY=gem\n"
                "SHARP_API_KEY=sharp\n",
                encoding="utf-8",
            )
            env_file.chmod(0o600)
            with patch.object(bw, "REPO_DIR", td), patch.dict(os.environ, {}, clear=True):
                res = bw.get_credentials_and_env_health()
            missing_ids = [m["id"] for m in res["missing_credentials"]]
            self.assertNotIn("openai_api_key", missing_ids)
            self.assertTrue(res["ok"], f"Expected creds ok without OPENAI_API_KEY, got: {res}")

    def test_playbook_exists_and_documents_codex_only(self):
        self.assertTrue(wai.PLAYBOOK_PATH.is_file(), "watchdog_playbook.md must exist")
        txt = wai.PLAYBOOK_PATH.read_text(encoding="utf-8")
        self.assertIn("OPENAI_API_KEY", txt)
        self.assertIn("restart_service", txt)
        self.assertIn("PB-01", txt)

    def test_ai_triage_handled_slack_prevents_duplicate_layman_post(self):
        self.assertTrue(bw._ai_triage_handled_slack({"asked_in_slack": True}))
        self.assertTrue(bw._ai_triage_handled_slack({"skipped": True, "last_triage": {"asked_in_slack": True}}))
        self.assertFalse(bw._ai_triage_handled_slack({"skipped": True, "last_triage": {"asked_in_slack": False}}))
        self.assertFalse(bw._ai_triage_handled_slack({"ok": False, "error": "boom"}))
        self.assertFalse(bw._ai_triage_handled_slack(None))

    def test_summary_run_does_not_suppress_subsequent_slack_triage(self):
        with tempfile.TemporaryDirectory() as td:
            ai_state_file = Path(td) / "watchdog_ai_state.json"
            mem_file = Path(td) / "watchdog_incident_memory.json"
            lock_file = Path(td) / "ai.lock"
            local_inc = Path(td) / "local_inc.json"
            warnings = [{"key": "svc:inactive:betsy-slack-listener", "level": "critical", "message": "inactive"}]
            cluster = {"anomalies": []}
            sig = wai.compute_issue_signature(warnings, cluster)

            # Simulate a recent --summary run where asked_in_slack=False
            ai_state_file.write_text(
                json.dumps({
                    "last_signature": sig,
                    "last_run_ts": 9999999999.0,
                    "last_result": {"ok": True, "asked_in_slack": False},
                }),
                encoding="utf-8",
            )
            fake_parsed = {
                "summary": "Listener inactive",
                "playbook_rule": "PB-01",
                "root_cause": "Service stopped",
                "severity": "critical",
                "proposed_actions": [{"action": "restart_service", "target": "betsy-slack-listener", "reason": "Restart"}],
                "question_for_joe": "Restart listener?",
                "memory_lesson": "Watch listener",
            }
            with (
                patch.object(wai, "AI_STATE_PATH", ai_state_file),
                patch.object(wai, "MEMORY_PATH", mem_file),
                patch.object(wai, "AI_LOCK_PATH", lock_file),
                patch.object(wai, "LOCAL_INCIDENTS_PATH", local_inc),
                patch.object(wai, "_run_agy_hydrogen", return_value=(fake_parsed, "gemini-4-hydrogen-high", "")),
                patch.object(wai, "_post_watchfrog_question", return_value=(True, "1700000000.123456", "C0CKXSZFC4A")) as mock_post,
                patch.object(wai, "_save_pending_incident_db") as mock_save,
            ):
                res = wai.run_ai_watchdog_triage(
                    warnings=warnings,
                    system={},
                    pg={},
                    cron_logs={},
                    cluster_health=cluster,
                    dry_run=False,
                    force=False,
                    ask_joe_in_slack=True,
                )
            self.assertTrue(res["ok"])
            self.assertTrue(res["asked_in_slack"])
            mock_post.assert_called_once()
            mock_save.assert_called_once()

    def test_local_incident_fallback_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            local_inc = Path(td) / "local_inc.json"
            report = {
                "severity": "critical",
                "playbook_rule": "PB-01",
                "summary": "Listener down",
                "root_cause": "Stopped",
                "question_for_joe": "Restart?",
                "proposed_actions": [{"action": "restart_service", "target": "betsy-slack-listener"}],
            }
            with (
                patch.object(wai, "LOCAL_INCIDENTS_PATH", local_inc),
                patch.dict(sys.modules, {"psycopg2": None}),
            ):
                wai._save_pending_incident_db("sig1", "standalone_primary", "C0CKXSZFC4A", "1999999999.000100", report, [])
                found = wai.get_pending_incident_by_thread("1999999999.000100")
                latest = wai.get_latest_open_incident(channel_id="C0CKXSZFC4A")
            self.assertIsNotNone(found)
            self.assertEqual(found["playbook_rule"], "PB-01")
            self.assertIsNotNone(latest)
            self.assertEqual(latest["thread_ts"], "1999999999.000100")

    def test_standalone_execute_safe_action_and_restart_service_allowlist(self):
        res_bad = wai.execute_safe_action({"action": "restart_service", "target": "ssh"})
        self.assertEqual(res_bad["status"], "rejected")

        with patch.object(wai.subprocess, "run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            res_ok = wai.execute_safe_action(
                {"action": "restart_service", "target": "betsy-slack-listener"},
                target_host="standalone_primary",
            )
            self.assertEqual(res_ok["status"], "ok")
            mock_run.assert_called_once()
            self.assertEqual(mock_run.call_args[0][0], ["sudo", "-n", "systemctl", "restart", "betsy-slack-listener"])

        # Ensure standalone Linux does NOT proxy pause_vsin to Mac Studio :18001
        with tempfile.TemporaryDirectory() as td:
            env_f = Path(td) / ".env"
            env_f.write_text("VSIN_PAUSED=0\n", encoding="utf-8")
            with (
                patch.object(wai, "REPO_DIR", Path(td)),
                patch.object(wai, "_call_mac_studio_watchdog_action") as mock_bridge,
            ):
                res_pause = wai.execute_safe_action({"action": "pause_vsin"}, target_host="standalone_primary")
            self.assertEqual(res_pause["status"], "ok")
            self.assertIn("VSIN_PAUSED=1", env_f.read_text(encoding="utf-8"))
            mock_bridge.assert_not_called()

    def test_post_watchfrog_question_falls_back_to_pickalerts(self):
        fail_res = MagicMock(returncode=1, stdout="", stderr="not_in_channel")
        ok_res = MagicMock(returncode=0, stdout="Message successfully posted to C0CKXSZFC4A at ts 1700000001.222333.\n", stderr="")
        report = {
            "severity": "warning",
            "playbook_rule": "PB-04",
            "model": "gemini-4-hydrogen-high",
            "summary": "JD drift",
            "root_cause": "Late blog",
            "proposed_actions": [{"action": "remember_only", "reason": "Wait"}],
            "question_for_joe": "Ignore or run?",
        }
        with patch.object(wai.subprocess, "run", side_effect=[fail_res, ok_res]) as mock_run:
            ok, ts, ch = wai._post_watchfrog_question("standalone_primary", report, dry_run=False)
        self.assertTrue(ok)
        self.assertEqual(ts, "1700000001.222333")
        self.assertEqual(mock_run.call_count, 2)
        self.assertIn("gemini", mock_run.call_args_list[0][0][0])
        self.assertIn("pickalerts", mock_run.call_args_list[1][0][0])

    def test_slack_listener_syntax_and_watchfrog_command_regex(self):
        # Compile check slack_listener.py without requiring live Slack tokens
        res = subprocess.run([sys.executable, "-m", "py_compile", str(REPO_DIR / "slack_listener.py")], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        src = (REPO_DIR / "slack_listener.py").read_text(encoding="utf-8")
        self.assertIn("def run_watchdog_monitor_loop()", src)
        self.assertIn("Thread(target=run_watchdog_monitor_loop, daemon=True).start()", src)
        self.assertIn("def _is_watchfrog_status_command(", src)
        self.assertIn("get_latest_open_incident", src)


if __name__ == "__main__":
    unittest.main()
