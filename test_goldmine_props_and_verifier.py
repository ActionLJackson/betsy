#!/usr/bin/env python3
"""Unit tests for prop_book_verifier, #goldmine-props availability gating, and daily 1-liner recap."""

import unittest
from unittest.mock import patch

import prop_book_verifier as pbv
from ingest_and_backtest_pikkit_props import clean_team_words
import morning_alert_summary as mas


class PropBookVerifierTests(unittest.TestCase):
    def test_player_matching_and_nicknames(self):
        self.assertTrue(pbv.player_matches("Alex Sarr", "Alexandre Sarr"))
        self.assertTrue(pbv.player_matches("Nikola Jokic", "Nikola Jokić"))
        self.assertTrue(pbv.player_matches("P.J. Washington", "PJ Washington"))
        self.assertTrue(pbv.player_matches("Cam Thomas", "Cameron Thomas"))
        self.assertTrue(pbv.player_matches("Shai Gilgeous-Alexander", "Shai Gilgeous Alexander"))
        self.assertFalse(pbv.player_matches("Alex Sarr", "Dame Sarr"))
        self.assertFalse(pbv.player_matches("Jalen Johnson", "Jalen Green"))

    def test_line_drift_and_juice_guards(self):
        # UNDER: exact or higher line is playable; lower line beyond tolerance rejected
        self.assertTrue(pbv.is_book_offer_playable("UNDER", 35.5, 36.5, -122, "pts_ast"))
        self.assertTrue(pbv.is_book_offer_playable("UNDER", 35.5, 35.5, 100, "pts_ast"))
        self.assertTrue(pbv.is_book_offer_playable("UNDER", 16.5, 16.0, -110, "points"))
        self.assertFalse(pbv.is_book_offer_playable("UNDER", 16.5, 15.5, -110, "points"))
        self.assertFalse(pbv.is_book_offer_playable("UNDER", 2.5, 2.0, -110, "shots"))
        # OVER: exact or lower line is playable; higher line beyond tolerance rejected
        self.assertTrue(pbv.is_book_offer_playable("OVER", 16.5, 16.5, -105, "points"))
        self.assertFalse(pbv.is_book_offer_playable("OVER", 16.5, 17.5, -101, "points"))
        # Heavily juiced alt line rejected
        self.assertFalse(pbv.is_book_offer_playable("OVER", 16.5, 15.5, -145, "points"))
        # Yards tolerance allows small 2.0 yd drift
        self.assertTrue(pbv.is_book_offer_playable("UNDER", 188.5, 186.5, -110, "passing_yards"))
        self.assertFalse(pbv.is_book_offer_playable("UNDER", 188.5, 180.5, -110, "passing_yards"))

    def test_parse_candidate_spec_player_and_team_total(self):
        spec1 = pbv.parse_candidate_spec({
            "player_name": "Nikola Jokic",
            "stat_type": "pts_ast",
            "direction": "UNDER",
            "line_value": 35.5,
            "pick_text": "Nikola Jokic UNDER 35.5 pts ast (-105)",
        })
        self.assertEqual(spec1["kind"], "player_prop")
        self.assertEqual(spec1["stat_canon"], "pts_ast")
        self.assertEqual(spec1["line_value"], 35.5)

        spec_tt = pbv.parse_candidate_spec({
            "player_name": "",
            "stat_type": "",
            "direction": "UNDER",
            "line_value": None,
            "pick_text": "New York Rangers Team Total Under 2.5 (-112) [1.5u Play] (Jonathan Davis)",
        })
        self.assertEqual(spec_tt["kind"], "team_total")
        self.assertEqual(spec_tt["target"], "New York Rangers")
        self.assertEqual(spec_tt["line_value"], 2.5)

        spec_cap = pbv.parse_candidate_spec({
            "player_name": "Richardson",
            "stat_type": "",
            "direction": "UNDER",
            "line_value": None,
            "pick_text": "Anthony Richardson (Indianapolis Colts) U163.5 Passing Yards -113 [1 Star] (DrChao)",
        })
        self.assertEqual(spec_cap["kind"], "player_prop")
        self.assertEqual(spec_cap["target"], "Anthony Richardson")
        self.assertEqual(spec_cap["stat_canon"], "passing_yards")
        self.assertEqual(spec_cap["line_value"], 163.5)

    def test_verify_candidate_aggregates_and_rejects_unavailable(self):
        v = pbv.PropBookVerifier(sharp_api_key="test")
        cand = {
            "player_name": "Nikola Jokic",
            "stat_type": "pts_ast",
            "direction": "UNDER",
            "line_value": 35.5,
            "pick_text": "Nikola Jokic UNDER 35.5 pts ast (-105)",
        }
        with patch.object(v, "check_bovada", return_value=(True, {"book": "Bovada", "line": 35.5, "odds_am": 100})), \
             patch.object(v, "check_underdog", return_value=(True, {"book": "Underdog", "line": 36.5, "odds_am": -122})), \
             patch.object(v, "check_draftkings", return_value=(True, None)):
            res = v.verify_candidate("NBA", "Denver Nuggets", "Detroit Pistons", cand)
            self.assertTrue(res["verified"])
            self.assertEqual(res["summary"], "Bovada `35.5` (EVEN) | Underdog `36.5` (-122)")

        with patch.object(v, "check_bovada", return_value=(True, None)), \
             patch.object(v, "check_underdog", return_value=(True, None)), \
             patch.object(v, "check_draftkings", return_value=(True, None)):
            res_miss = v.verify_candidate("NBA", "Denver Nuggets", "Detroit Pistons", cand)
            self.assertFalse(res_miss["verified"])
            self.assertEqual(res_miss["reason"], "unavailable_on_bovada_underdog_draftkings")


class GoldmineRecapAndGradingTests(unittest.TestCase):
    def test_clean_team_words_splits_compound_names(self):
        self.assertTrue(clean_team_words("Trailblazers") & clean_team_words("Portland Trail Blazers"))
        self.assertTrue(clean_team_words("Bluejackets") & clean_team_words("Columbus Blue Jackets"))

    def test_goldmine_summary_oneliners_include_w_l_p_and_units(self):
        sample = [
            {"outcome": "WIN", "units": 0.91},
            {"outcome": "LOSS", "units": -1.0},
            {"outcome": "PUSH", "units": 0.0},
            {"outcome": "WIN", "units": 0.83},
        ]
        st = mas._summarize_goldmine_records(sample)
        self.assertEqual((st["w"], st["l"], st["p"]), (2, 1, 1))
        self.assertAlmostEqual(st["units"], 0.74, places=2)
        line = mas._fmt_goldmine_oneliner("Last 7 Days", st)
        self.assertIn("`2W-1L-1P`", line)
        self.assertIn("`+0.74u`", line)
        self.assertIn("Last 7 Days", line)

    def test_parse_goldmine_alert_standard_and_capper(self):
        p1 = mas._parse_goldmine_prop_alert("Nikola Jokic UNDER 35.5 pts ast (-105)")
        self.assertEqual(p1["kind"], "standard")
        self.assertEqual(p1["player"], "Nikola Jokic")
        self.assertEqual(p1["odds"], -105)

        p2 = mas._parse_goldmine_prop_alert("Anthony Richardson (Indianapolis Colts) U163.5 Passing Yards -113 [1 Star] (DrChao)")
        self.assertEqual(p2["kind"], "capper")
        self.assertEqual(p2["direction"], "UNDER")
        self.assertEqual(p2["line"], 163.5)
        self.assertEqual(p2["odds"], -113)


if __name__ == "__main__":
    unittest.main()
