#!/usr/bin/env python3
"""Unit tests for SBD (SportsBettingDime) NBA game matching logic in monitor_sbd_all.py."""

import unittest
from monitor_sbd_all import (
    DEFAULT_SPORTS,
    NBA_TEAM_MAP,
    SBD_SPORT_ALIASES,
    SPORT_TO_DB_SPORTS,
    extract_competitor_aliases,
)


class TestSBDNBAMatching(unittest.TestCase):
    def test_default_sports_includes_nba(self):
        self.assertIn("nba", DEFAULT_SPORTS)

    def test_sport_aliases(self):
        self.assertEqual(SBD_SPORT_ALIASES.get("nba"), "nba")
        self.assertEqual(SBD_SPORT_ALIASES.get("basketball"), "nba")

    def test_sport_to_db_sports_mapping(self):
        self.assertEqual(SPORT_TO_DB_SPORTS.get("nba"), ["NBA"])
        self.assertEqual(SPORT_TO_DB_SPORTS.get("nfl"), ["NFL"])
        self.assertEqual(SPORT_TO_DB_SPORTS.get("mlb"), ["MLB"])
        self.assertEqual(SPORT_TO_DB_SPORTS.get("nhl"), ["NHL"])
        self.assertEqual(SPORT_TO_DB_SPORTS.get("ncaafb"), ["CFB"])

    def test_nba_team_map_covers_all_thirty_teams(self):
        expected_abbrs = {
            "ATL", "BOS", "BKN", "CHA", "CHI", "CLE", "DAL", "DEN", "DET", "GSW",
            "HOU", "IND", "LAC", "LAL", "MEM", "MIA", "MIL", "MIN", "NOP", "NYK",
            "OKC", "ORL", "PHI", "PHX", "POR", "SAC", "SAS", "TOR", "UTA", "WAS"
        }
        self.assertEqual(set(NBA_TEAM_MAP.keys()), expected_abbrs)

    def test_trail_blazers_matching(self):
        comp = {
            "abbreviation": "POR",
            "market": "Portland",
            "name": "Trail Blazers",
            "nicknames": "Blazers",
        }
        aliases = extract_competitor_aliases(comp, sport="nba")
        # Ensure single-word 'TRAILBLAZERS' is present (how it is stored in sports.data)
        self.assertIn("TRAILBLAZERS", aliases)
        self.assertIn("TRAIL BLAZERS", aliases)
        self.assertIn("BLAZERS", aliases)
        self.assertIn("PORTLAND TRAILBLAZERS", aliases)
        self.assertIn("POR", aliases)

    def test_sixers_nicknames_matching(self):
        comp = {
            "abbreviation": "PHI",
            "market": "Philadelphia",
            "name": "76ers",
            "nicknames": "Sixers",
        }
        aliases = extract_competitor_aliases(comp, sport="nba")
        self.assertIn("76ERS", aliases)
        self.assertIn("SIXERS", aliases)
        self.assertIn("PHI 76ERS", aliases)
        # Verify NFL aliases (EAGLES) are NOT injected when sport is NBA
        self.assertNotIn("EAGLES", aliases)
        self.assertNotIn("PHILADELPHIA EAGLES", aliases)

    def test_pistons_no_nfl_pollution(self):
        comp = {
            "abbreviation": "DET",
            "market": "Detroit",
            "name": "Pistons",
        }
        aliases = extract_competitor_aliases(comp, sport="nba")
        self.assertIn("PISTONS", aliases)
        self.assertIn("DETROIT PISTONS", aliases)
        self.assertNotIn("LIONS", aliases)
        self.assertNotIn("DETROIT LIONS", aliases)

    def test_warriors_gs_matching(self):
        comp = {
            "abbreviation": "GSW",
            "market": "Golden State",
            "name": "Warriors",
        }
        aliases = extract_competitor_aliases(comp, sport="nba")
        self.assertIn("WARRIORS", aliases)
        self.assertIn("GS WARRIORS", aliases)
        self.assertIn("GOLDEN STATE WARRIORS", aliases)
        self.assertIn("GSW", aliases)

    def test_timberwolves_variations(self):
        comp = {
            "abbreviation": "MIN",
            "market": "Minnesota",
            "name": "Timberwolves",
            "nicknames": "Wolves, T-Wolves",
        }
        aliases = extract_competitor_aliases(comp, sport="nba")
        self.assertIn("TIMBERWOLVES", aliases)
        self.assertIn("WOLVES", aliases)
        self.assertIn("TWOLVES", aliases)
        self.assertIn("T-WOLVES", aliases)
        self.assertNotIn("VIKINGS", aliases)

    def test_lakers_and_clippers_la_prefix(self):
        comp_lal = {"abbreviation": "LAL", "market": "Los Angeles", "name": "Lakers"}
        aliases_lal = extract_competitor_aliases(comp_lal, sport="nba")
        self.assertIn("LA LAKERS", aliases_lal)
        self.assertIn("LAKERS", aliases_lal)
        self.assertIn("LAL", aliases_lal)

        comp_lac = {"abbreviation": "LAC", "market": "LA", "name": "Clippers"}
        aliases_lac = extract_competitor_aliases(comp_lac, sport="nba")
        self.assertIn("LA CLIPPERS", aliases_lac)
        self.assertIn("CLIPPERS", aliases_lac)
        self.assertIn("LAC", aliases_lac)

    def test_spurs_sa_matching(self):
        comp = {
            "abbreviation": "SAS",
            "market": "San Antonio",
            "name": "Spurs",
        }
        aliases = extract_competitor_aliases(comp, sport="nba")
        self.assertIn("SPURS", aliases)
        self.assertIn("SA SPURS", aliases)
        self.assertIn("SAN ANTONIO SPURS", aliases)
        self.assertIn("SAS", aliases)


if __name__ == "__main__":
    unittest.main()
