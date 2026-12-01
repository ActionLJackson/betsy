#!/usr/bin/env python3
"""Unit tests for gpt-oss-120b-medium CLI invocation (no --effort) and conditional Grok-for-OSS averaging."""

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_DIR))
sys.path.insert(0, str(REPO_DIR / "django"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

import django
django.setup()

import run_pick_pipeline as rpp
from sports.analysis import compute_three_model_average


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class GptOssModelAndEffortTests(unittest.TestCase):
    def test_v2_and_legacy_default_to_gpt_oss_120b_medium_without_effort(self):
        for rel, mod_name in (
            ("gpt-oss/gpt-oss-120b-v2.py", "gpt_oss_v2"),
            ("gpt-oss/gpt-oss-120b.py", "gpt_oss_v1"),
        ):
            mod = _load_module(REPO_DIR / rel, mod_name)
            self.assertEqual(mod.DEFAULT_MODEL, "gpt-oss-120b-medium")
            self.assertEqual(mod.normalize_agy_model("GPT-OSS 120B (Medium)"), "gpt-oss-120b-medium")
            self.assertEqual(mod.normalize_agy_model("gpt-oss-120b"), "gpt-oss-120b-medium")
            self.assertEqual(mod.normalize_agy_model("gpt-oss"), "gpt-oss-120b-medium")
            cmd = mod.build_agy_cmd("/usr/local/bin/agy", "test prompt", "gpt-oss-120b-medium", include_effort=True)
            self.assertIn("--model", cmd)
            self.assertEqual(cmd[cmd.index("--model") + 1], "gpt-oss-120b-medium")
            self.assertNotIn("--effort", cmd)
            self.assertFalse(any(str(arg).startswith("--effort") for arg in cmd))
            self.assertTrue(mod.is_model_unavailable_error("invalid model selection: model gpt-oss-120b-medium is not recognized"))

    def test_v2_fails_fast_on_eol_without_gemini_disguise(self):
        mod = _load_module(REPO_DIR / "gpt-oss/gpt-oss-120b-v2.py", "gpt_oss_v2_eol")
        with patch.object(
            mod,
            "run_single_model_agy",
            return_value=(None, False, "invalid model selection: model gpt-oss-120b-medium is not recognized"),
        ) as mock_run:
            pred, used = mod.run_gpt_oss_agy("test prompt", model="gpt-oss-120b-medium", backup_model="gemini-4-carbon-high")
            self.assertIsNone(pred)
            self.assertEqual(used, "gpt-oss-120b-medium")
            self.assertEqual(mock_run.call_count, 1)


class ConditionalGrokAveragingTests(unittest.TestCase):
    def test_analysis_three_model_average_excludes_grok_when_oss_works(self):
        # Working GPT-OSS -> Grok (10.0) MUST NOT be included
        scores = compute_three_model_average({
            "openai": 8.0,
            "gemini": 6.0,
            "gpt_oss": 7.0,
            "claude": 1.0,
            "grok": 10.0,
        })
        self.assertEqual(scores, [8.0, 6.0, 7.0])

        # Neutral GPT-OSS (5.0) -> Claude fallback, Grok STILL excluded
        scores_neutral = compute_three_model_average({
            "openai": 8.0,
            "gemini": 6.0,
            "gpt_oss": 5.0,
            "claude": 4.0,
            "grok": 10.0,
        })
        self.assertEqual(scores_neutral, [8.0, 6.0, 4.0])

    def test_analysis_three_model_average_uses_grok_only_when_oss_missing(self):
        # GPT-OSS failed / missing -> Grok (7.0) replaces GPT-OSS
        scores = compute_three_model_average({
            "openai": 8.0,
            "gemini": 6.0,
            "claude": 1.0,
            "grok": 7.0,
        })
        self.assertEqual(scores, [8.0, 6.0, 7.0])

        # Neither GPT-OSS nor Grok present -> OpenAI + Gemini only
        scores_two = compute_three_model_average({
            "openai": 8.0,
            "gemini": 6.0,
            "claude": 1.0,
        })
        self.assertEqual(scores_two, [8.0, 6.0])

    def test_run_pick_pipeline_averaging_rules(self):
        # Working OSS -> Grok excluded
        self.assertEqual(
            rpp.compute_three_model_average({"openai": 8.0, "gemini": 6.0, "gpt_oss": 7.0, "grok": 2.0, "claude": 1.0}),
            [8.0, 6.0, 7.0],
        )
        # Missing OSS -> Grok replaces OSS ahead of Claude
        self.assertEqual(
            rpp.compute_three_model_average({"openai": 8.0, "gemini": 6.0, "grok": 7.0, "claude": 1.0}),
            [8.0, 6.0, 7.0],
        )
        # Missing OSS & Missing Grok -> falls back to Claude
        self.assertEqual(
            rpp.compute_three_model_average({"openai": 8.0, "gemini": 6.0, "claude": 7.0}),
            [8.0, 6.0, 7.0],
        )


if __name__ == "__main__":
    unittest.main()
