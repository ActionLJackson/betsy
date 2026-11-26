#!/usr/bin/env python3
"""Unit tests for web_search_lake.py."""

import json
import tempfile
import unittest
from pathlib import Path

import web_search_lake as wsl


SAMPLE_V2_TRANSCRIPT = [
    json.dumps({
        "step_index": 0,
        "source": "USER_EXPLICIT",
        "type": "USER_INPUT",
        "status": "DONE",
        "created_at": "2026-11-26T03:17:00Z",
        "content": (
            "<USER_REQUEST>\n"
            "CRITICAL ANTI-BIAS & EMPIRICAL COVER-MARGIN CALIBRATION DIRECTIVE:\n"
            "Target Selection: Pacific @ Jacksonville ST - Pacific (-4.5) Spread\n\n"
            "--- analysis_snapshot_d95e0801-3379-41bb-a275-32de64d7e8f2_11850.md ---\n"
            "# Fundamental & Blinded-KNN Context: Pacific @ Jacksonville ST\n"
            "**Sport:** CBB | **Date:** 2026-11-25 22:30:00 | **Game ID:** 2530185\n"
            "**Target Pick Under Evaluation:** `Pacific @ Jacksonville ST - Pacific (-4.5) Spread`\n"
            "</USER_REQUEST>"
        ),
    }),
    json.dumps({
        "step_index": 1,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "created_at": "2026-11-26T03:17:01Z",
        "model": "claude-opus-5-5-medium",
        "input_tokens": 12000,
        "cache_read_tokens": 0,
        "output_tokens": 200,
        "tool_calls": [
            {"name": "search_web", "args": {"query": "Pacific vs Jacksonville State basketball preview"}},
            {"name": "search_web", "args": {"query": "Pacific Tigers injury report", "domain": "espn.com"}},
        ],
    }),
    json.dumps({
        "step_index": 2,
        "source": "MODEL",
        "type": "GENERIC",
        "status": "DONE",
        "created_at": "2026-11-26T03:17:03Z",
        "content": (
            "Created At: 2026-11-25T22:17:03-05:00\n"
            "Completed At: 2026-11-25T22:17:06-05:00\n"
            "The search for \"Pacific vs Jacksonville State basketball preview\" returned the following summary:\n"
            "Pacific meets Jacksonville State in Las Vegas[1].\n\n"
            "Sources:\n"
            "[1] [pacifictigers.com](https://example.com/pacific)\n"
        ),
    }),
    json.dumps({
        "step_index": 3,
        "source": "MODEL",
        "type": "GENERIC",
        "status": "DONE",
        "created_at": "2026-11-26T03:17:04Z",
        "content": (
            "Created At: 2026-11-25T22:17:04-05:00\n"
            "Completed At: 2026-11-25T22:17:07-05:00\n"
            "The search for \"Pacific Tigers injury report\" returned the following summary:\n"
            "No major injuries reported for Pacific starters[1].\n\n"
            "Sources:\n"
            "[1] [espn.com](https://espn.com/pacific)\n"
        ),
    }),
    json.dumps({
        "step_index": 4,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "created_at": "2026-11-26T03:17:15Z",
        "model": "claude-opus-5-5-medium",
        "input_tokens": 2000,
        "cache_read_tokens": 12000,
        "output_tokens": 500,
        "content": "Solid edge for Pacific.\n\nPrediction: lean_agree\nConfidence: confident\nPrediction Score: 6.8/10",
    }),
]

SAMPLE_V1_LEGACY_TRANSCRIPT = [
    json.dumps({
        "step_index": 0,
        "source": "USER_EXPLICIT",
        "type": "USER_INPUT",
        "status": "DONE",
        "created_at": "2026-11-22T02:59:14Z",
        "content": (
            "<USER_REQUEST>\n"
            "Search the internet for any possible inside info on this game. MAD_GOOD_BET / VERY_BAD_BET\n"
            "Here is the context data:\n\n"
            "--- game_splits_986517872.md ---\n"
            "## Philadelphia @ Montreal\n"
            "Date/time: 2026-11-21 19:00:00 | Sport: NHL | DK ID: 20261121NHL00100\n"
            "- **Parsed Prop Target**: `Suzuki Hutson point each u` — `YES`\n"
            "</USER_REQUEST>"
        ),
    }),
    json.dumps({
        "step_index": 1,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "created_at": "2026-11-22T02:59:15Z",
        "model": "gemini-4-carbon-medium",
        "tool_calls": [
            {"name": "search_web", "args": {"query": "Flyers Canadiens lineup Nov 21 2026"}},
        ],
    }),
    json.dumps({
        "step_index": 2,
        "source": "MODEL",
        "type": "GENERIC",
        "status": "DONE",
        "created_at": "2026-11-22T02:59:18Z",
        "content": (
            "The search for \"Flyers Canadiens lineup Nov 21 2026\" returned the following summary:\n"
            "Nick Suzuki centers line 1 for Montreal[1].\n\n"
            "Sources:\n"
            "[1] [nhl.com](https://nhl.com/game)\n"
        ),
    }),
    json.dumps({
        "step_index": 3,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "created_at": "2026-11-22T02:59:30Z",
        "model": "gemini-4-carbon-medium",
        "content": "Analysis complete.\nPrediction Score: 7.4/10",
    }),
]


class TestWebSearchLake(unittest.TestCase):
    def test_parse_v2_transcript_extracts_ids_searches_and_score(self):
        rec = wsl.parse_transcript_lines(
            SAMPLE_V2_TRANSCRIPT,
            conversation_id="11111111-1111-1111-1111-111111111111",
            source_host="mac_studio",
        )
        self.assertIsNotNone(rec)
        self.assertEqual(rec["sports_data_id"], 2530185)
        self.assertEqual(rec["snapshot_id"], "d95e0801-3379-41bb-a275-32de64d7e8f2")
        self.assertEqual(rec["attempt_id"], 11850)
        self.assertEqual(rec["sport"], "CBB")
        self.assertEqual(rec["away_team"], "Pacific")
        self.assertEqual(rec["home_team"], "Jacksonville ST")
        self.assertEqual(rec["provider"], "claude")
        self.assertEqual(rec["model"], "claude-opus-5-5-medium")
        self.assertEqual(rec["search_count"], 2)
        self.assertEqual(rec["queries"][0], "Pacific vs Jacksonville State basketball preview")
        self.assertEqual(rec["search_results"][1]["domain"], "espn.com")
        self.assertEqual(rec["search_results"][0]["sources"][0]["label"], "pacifictigers.com")
        self.assertAlmostEqual(rec["final_score"], 6.8)
        self.assertEqual(rec["input_tokens"], 14000)
        self.assertEqual(rec["output_tokens"], 700)
        self.assertFalse(rec["is_prop"])

    def test_parse_v1_legacy_transcript_extracts_mid_dk_id_and_teams(self):
        rec = wsl.parse_transcript_lines(
            SAMPLE_V1_LEGACY_TRANSCRIPT,
            conversation_id="22222222-2222-2222-2222-222222222222",
            source_host="mac_studio",
        )
        self.assertIsNotNone(rec)
        self.assertEqual(rec["_mid_or_game_id_file"], 986517872)
        self.assertEqual(rec["_dk_id_hint"], "20261121NHL00100")
        self.assertEqual(rec["sport"], "NHL")
        self.assertEqual(rec["away_team"], "Philadelphia")
        self.assertEqual(rec["home_team"], "Montreal")
        self.assertEqual(rec["selection_text"], "Suzuki Hutson point each u")
        self.assertEqual(rec["search_count"], 1)
        self.assertAlmostEqual(rec["final_score"], 7.4)

    def test_rejects_non_betsy_transcript(self):
        non_betsy = [
            json.dumps({
                "step_index": 0,
                "type": "USER_INPUT",
                "created_at": "2026-11-26T04:00:00Z",
                "content": "Search the web for the real SOC match between Foo and Bar.",
            }),
            json.dumps({
                "step_index": 1,
                "type": "GENERIC",
                "content": "The search for \"foo\" returned the following summary:\nBar",
            }),
        ]
        self.assertIsNone(wsl.parse_transcript_lines(non_betsy, conversation_id="3333"))

    def test_daily_jsonl_writer_deduplicates(self):
        rec = wsl.parse_transcript_lines(
            SAMPLE_V2_TRANSCRIPT,
            conversation_id="44444444-4444-4444-4444-444444444444",
        )
        with tempfile.TemporaryDirectory() as tmp:
            writer = wsl.DailyJsonlLakeWriter(lake_dir=Path(tmp))
            self.assertTrue(writer.write_record(rec))
            self.assertFalse(writer.write_record(rec))
            files = list(Path(tmp).glob("web_search_*.jsonl"))
            self.assertEqual(len(files), 1)
            lines = files[0].read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            loaded = json.loads(lines[0])
            self.assertEqual(loaded["conversation_id"], "44444444-4444-4444-4444-444444444444")
            self.assertEqual(loaded["search_count"], 2)

    def test_extract_agy_json_handles_success_error_and_plain_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            raw_ok = tdir / "ok.json"
            out_txt = tdir / "out.txt"
            out_cid = tdir / "cid.txt"
            raw_ok.write_text(
                json.dumps({
                    "conversation_id": "abcd-1234",
                    "status": "SUCCESS",
                    "response": "Handicap verdict\nPrediction Score: 7.2/10",
                }),
                encoding="utf-8",
            )
            rc = wsl.extract_agy_json_and_capture(raw_ok, out_txt, out_cid, capture=False)
            self.assertEqual(rc, 0)
            self.assertIn("Prediction Score: 7.2/10", out_txt.read_text(encoding="utf-8"))
            self.assertEqual(out_cid.read_text(encoding="utf-8").strip(), "abcd-1234")

            raw_err = tdir / "err.json"
            raw_err.write_text(json.dumps({"status": "ERROR", "error": "429 quota"}), encoding="utf-8")
            self.assertEqual(wsl.extract_agy_json_and_capture(raw_err, out_txt, out_cid, capture=False), 1)

            raw_plain = tdir / "plain.txt"
            raw_plain.write_text("Plain fallback answer\nPrediction Score: 6.1/10\n", encoding="utf-8")
            self.assertEqual(wsl.extract_agy_json_and_capture(raw_plain, out_txt, out_cid, capture=False), 0)
            self.assertIn("Plain fallback answer", out_txt.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
