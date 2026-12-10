#!/usr/bin/env python3
"""Unit tests for security pauses (Cloudflare/Ollama/ALLM/Grok), 3-model splits-free game prompts, SBD non-MLB defaults, and git/betsy/.venv resolution."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

import venv_python as vp


class SecurityPausesAndVenvTests(unittest.TestCase):
    def setUp(self):
        self._saved_env = os.environ.copy()
        for k in (
            "CLOUDFLARE_PAUSED", "ENABLE_CLOUDFLARE",
            "OLLAMA_PAUSED", "ALLOW_OLLAMA", "ENABLE_OLLAMA",
            "ALLM_PAUSED", "ALLOW_ALLM", "ENABLE_ALLM",
            "ENABLE_GROK", "DISABLE_GROK", "ENABLE_SECONDARY_PROVIDERS",
            "BETSY_REPLICA_MODE", "BETSY_STANDALONE",
        ):
            os.environ.pop(k, None)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved_env)

    def test_compromised_services_paused_by_default(self):
        self.assertTrue(vp.is_cloudflare_paused())
        self.assertTrue(vp.is_ollama_paused())
        self.assertTrue(vp.is_allm_paused())

        os.environ["CLOUDFLARE_PAUSED"] = "0"
        self.assertFalse(vp.is_cloudflare_paused())
        os.environ.pop("CLOUDFLARE_PAUSED", None)
        os.environ["ENABLE_CLOUDFLARE"] = "1"
        self.assertFalse(vp.is_cloudflare_paused())

        os.environ["ALLOW_OLLAMA"] = "1"
        self.assertFalse(vp.is_ollama_paused())
        os.environ["ALLOW_ALLM"] = "1"
        self.assertFalse(vp.is_allm_paused())

    def test_standalone_mode_default_and_moot_cluster_scripts(self):
        self.assertTrue(vp.is_standalone_mode())

        os.environ["BETSY_REPLICA_MODE"] = "1"
        self.assertFalse(vp.is_standalone_mode())
        os.environ.pop("BETSY_REPLICA_MODE", None)

        os.environ["BETSY_STANDALONE"] = "0"
        self.assertFalse(vp.is_standalone_mode())
        os.environ.pop("BETSY_STANDALONE", None)

        for sh_rel in ("setup_lightsail_web_replica.sh", "failback_to_mac_studio.sh"):
            res = subprocess.run(["bash", str(REPO_DIR / sh_rel)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"{sh_rel} should exit 0 in standalone mode")
            self.assertIn("standalone mode", res.stdout.lower())

        res_lsw = subprocess.run(
            [sys.executable, str(REPO_DIR / "lightsail_delegated_worker.py"), "--task", "live-scores"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res_lsw.returncode, 0)
        self.assertIn("standalone mode", res_lsw.stdout.lower())

        # Verify failback_to_mac_studio.py main() exits 0 cleanly in standalone mode (mocking psycopg2 if absent)
        sys.modules.setdefault("psycopg2", MagicMock())
        sys.modules.setdefault("psycopg2.extras", MagicMock())
        import failback_to_mac_studio as fb_mod
        self.assertEqual(fb_mod.main([]), 0)

    def test_paused_scripts_refuse_to_run_by_default(self):
        for rel in ("ollama_query.py", "allm.py", "allm_local.py", "build_splits_model.py"):
            res = subprocess.run([sys.executable, str(REPO_DIR / rel)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 42, f"{rel} should exit 42 when paused")
            self.assertIn("PAUSED", res.stderr)

        res_grok = subprocess.run(["bash", str(REPO_DIR / "grok/grok-4.5.sh"), "Test", "1"], capture_output=True, text=True)
        self.assertEqual(res_grok.returncode, 42)

        res_cf = subprocess.run(["bash", str(REPO_DIR / "mac_to_betsy_db_tunnel.sh")], capture_output=True, text=True)
        self.assertEqual(res_cf.returncode, 0)
        self.assertIn("PAUSED", res_cf.stdout)

        res_oll_sh = subprocess.run(["bash", str(REPO_DIR / "gemini/gemini3_test2.sh"), "Test"], capture_output=True, text=True)
        self.assertEqual(res_oll_sh.returncode, 42)
        self.assertIn("PAUSED", res_oll_sh.stderr)

    def test_venv_python_resolution_python_and_bash(self):
        with tempfile.TemporaryDirectory() as td:
            fake_py = Path(td) / ".venv" / "bin" / "python"
            fake_py.parent.mkdir(parents=True)
            fake_py.write_text("#!/bin/sh\necho fake-venv\n", encoding="utf-8")
            fake_py.chmod(0o755)

            self.assertEqual(vp.resolve_venv_python(td), str(fake_py))
            env_out = vp.ensure_venv_env({"PATH": "/usr/bin"}, repo_dir=td)
            self.assertEqual(env_out["PYTHON_BIN"], str(fake_py))
            self.assertTrue(env_out["PATH"].startswith(str(fake_py.parent) + ":"))
            self.assertEqual(env_out["VIRTUAL_ENV"], str(Path(td) / ".venv"))

            r_sh = subprocess.run(
                ["bash", "-c", f'REPO_DIR="{td}" source "{REPO_DIR}/betsy_venv_python.sh" && echo "$PYTHON_BIN" && echo "$PATH"'],
                capture_output=True,
                text=True,
                check=True,
            )
            lines = r_sh.stdout.strip().splitlines()
            self.assertEqual(lines[0], str(fake_py))
            self.assertTrue(lines[1].startswith(str(fake_py.parent) + ":"))

    def test_sbd_excludes_mlb_by_default(self):
        if "psycopg2" not in sys.modules:
            sys.modules["psycopg2"] = MagicMock()
        import monitor_sbd_all as sbd

        self.assertNotIn("mlb", sbd.DEFAULT_SPORTS)
        for sp in ("nfl", "nhl", "ncaafb", "nba", "ncaamb"):
            self.assertIn(sp, sbd.DEFAULT_SPORTS)
        self.assertEqual(sbd.SPORT_TO_DB_SPORTS["mlb"], ["MLB"])

    def test_active_game_providers_defaults_to_three_splits_free_models(self):
        for mod_name in (
            "psycopg2", "psycopg2.extras", "thefuzz", "thefuzz.fuzz",
            "django", "django.db", "django.utils", "django.utils.timezone",
            "django.conf", "sports", "sports.board", "sports.models",
        ):
            sys.modules.setdefault(mod_name, MagicMock())

        spec = importlib.util.spec_from_file_location("sports.analysis", str(REPO_DIR / "django" / "sports" / "analysis.py"))
        analysis_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(analysis_mod)

        self.assertEqual(analysis_mod.MAIN_PROVIDERS, ("openai", "gemini", "gpt_oss"))
        self.assertEqual(analysis_mod.DEFAULT_ACTIVE_PROVIDERS, ("openai", "gemini", "gpt_oss"))
        self.assertEqual(analysis_mod.active_game_providers(), ("openai", "gemini", "gpt_oss"))
        self.assertTrue(analysis_mod.is_grok_disabled())
        self.assertEqual(analysis_mod.PROVIDERS["openai"]["script"], "openai-business-v2.sh")
        self.assertEqual(analysis_mod.PROVIDERS["gemini"]["script"], "gemini3-free-v2.sh")
        self.assertEqual(analysis_mod.PROVIDERS["gpt_oss"]["script"], "gpt-oss-120b-v2.sh")

    def test_mac_mini_standalone_agy_worker_flags(self):
        sys.modules.setdefault("psycopg2", MagicMock())
        import neo_ai_worker as nw

        class _Cur:
            def __init__(self, row):
                self._row = row
                self.sql = ""
            def execute(self, sql, params=None):
                self.sql = sql
            def fetchone(self):
                return self._row
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        class _Conn:
            def __init__(self, row):
                self._cur = _Cur(row)
                self.autocommit = False
                self.closed = False
            def cursor(self):
                return self._cur
            def close(self):
                self.closed = True

        ok_conn = _Conn((True,))
        res_conn = nw.open_verified_primary_connection(
            "dbname='sports' user='postgres' host='127.0.0.1' port='15432'",
            connect_fn=lambda *_a, **_kw: ok_conn,
            allow_standalone_primary=True,
        )
        self.assertIs(res_conn, ok_conn)
        self.assertIn("pg_is_in_recovery", ok_conn._cur.sql)

        bad_conn = _Conn((False,))
        with self.assertRaises(nw.PrimaryDBVerificationError):
            nw.open_verified_primary_connection(
                "dbname='sports' user='postgres' host='127.0.0.1' port='15432'",
                connect_fn=lambda *_a, **_kw: bad_conn,
                allow_standalone_primary=True,
            )
        self.assertTrue(bad_conn.closed)

        w = nw.NeoAIWorker(
            dsn="dbname='sports' user='postgres' host='127.0.0.1' port='15432'",
            ssh_host="ubuntu@1.2.3.4",
            ssh_key="~/.ssh/id_ed25519_betsy_agy_tunnel",
            allow_standalone_primary=True,
            agy_only=True,
        )
        self.assertEqual(w.remote_port, 5432)
        self.assertEqual(w.agy_providers, ("gemini", "gpt_oss"))
        self.assertFalse(w.enable_props)
        self.assertTrue(w.agy_only)


if __name__ == "__main__":
    unittest.main()
