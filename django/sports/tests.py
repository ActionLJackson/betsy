#!/usr/bin/env python3
from django.test import SimpleTestCase

from .board import consensus_label, normalize_board_row, summarize_rows
from .vsin import parse_vsin_picks_markdown


class BoardGapTests(SimpleTestCase):
    def test_combined_gap_uses_only_present_sources(self):
        row = normalize_board_row(
            {
                "id": 1,
                "date": "2026-07-09",
                "sport": "MLB",
                "away_team": "Away Club",
                "home_team": "Home Club",
                "tickets": None,
                "cash": None,
                "tickets_dk": 70,
                "cash_dk": 50,
                "tickets_circa": 40,
                "cash_circa": 60,
                "tickets_pk": 65,
                "cash_pk": 40,
            }
        )

        spread = row["markets"][0]

        self.assertEqual(spread["combined_gap"], 25)
        self.assertEqual(spread["source_count"], 3)
        self.assertEqual(spread["combined_gap_label"], "+25")

    def test_summary_counts_strong_and_watch_markets(self):
        strong = normalize_board_row(
            {
                "id": 1,
                "date": "2026-07-09",
                "sport": "MLB",
                "away_team": "Away",
                "home_team": "Home",
                "tickets_dk": 90,
                "cash_dk": 10,
            }
        )
        watch = normalize_board_row(
            {
                "id": 2,
                "date": "2026-07-09",
                "sport": "NBA",
                "away_team": "Away",
                "home_team": "Home",
                "tickets_dk": 65,
                "cash_dk": 35,
            }
        )

        summary = summarize_rows([strong, watch])

        self.assertEqual(summary["strong_count"], 1)
        self.assertEqual(summary["watch_count"], 1)

    def test_consensus_label_returns_leading_pick(self):
        self.assertEqual(consensus_label({"home": 2, "away": 1}), "Home 2/3")


class VsinPickParserTests(SimpleTestCase):
    def test_parse_vsin_markdown_pair(self):
        content = """
| [MLB](/propicks/sport/?sportid=mlb&timeframe=current) | [Wes Reynolds](/propicks/vsinexpert/?timeframe=current&filter=&vsinexpertid=1003)  - Long Shots - 2026-07-09 @ 09:41 PM EDT | Player | DK |
| 10   ---   LOSS | [Thu July 9th, 2026](/propicks/eventdate/?eventdate=2026-07-09) - 9:45 PM ET   ---   [Rockies at Giants - UNDER (9) (-109)](/propicks/game/?gameid=20260709MLB00029) | | |
"""

        rows = parse_vsin_picks_markdown(content)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sport"], "MLB")
        self.assertEqual(rows[0]["expert_name"], "Wes Reynolds")
        self.assertEqual(rows[0]["book"], "DK")
        self.assertTrue(rows[0]["is_prop"])
        self.assertEqual(rows[0]["result_label"], "LOSS")
        self.assertEqual(rows[0]["vsingameid"], "20260709MLB00029")
        self.assertEqual(rows[0]["pick_text"], "Rockies at Giants - UNDER (9) (-109)")
