import os
import sys
import json
import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import GameAnalysisSnapshot, ModelAnalysisAttempt
from .analysis import get_or_create_shared_snapshot, score_from_text, selection_text
from .auto_alerts import (
    market_uses_pikkit,
    market_source_keys,
    qualifying_candidates,
    refresh_group,
    revalidated_candidate,
    successful_scores,
)
from .board import consensus_label, format_top_signal_display, normalize_board_row, sort_board_rows, summarize_rows
from .slack_alerts import build_auto_alert_blocks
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
                "tickets_pk": 35,
                "cash_pk": 60,
                "tickets_sbd": 61.25,
                "cash_sbd": 50.5,
            }
        )

        spread = row["markets"][0]

        self.assertEqual(spread["combined_gap"], 35.75)
        self.assertEqual(spread["source_count"], 4)
        self.assertEqual(spread["combined_gap_label"], "+35.8")
        self.assertEqual(spread["sharp_pick"], "home")
        self.assertEqual(spread["sharp_pick_label"], "Home Club")

    def test_negative_side_gap_recommends_road_team(self):
        row = normalize_board_row(
            {
                "id": 1,
                "date": "2026-07-12",
                "sport": "MLB",
                "away_team": "Road Club",
                "home_team": "Home Club",
                "tickets_sbd_ml": 25.25,
                "cash_sbd_ml": 60.5,
            }
        )

        moneyline = row["markets"][1]
        self.assertEqual(moneyline["combined_gap"], -35.25)
        self.assertEqual(moneyline["sharp_pick"], "away")
        self.assertEqual(moneyline["sharp_pick_label"], "Road Club")

    def test_total_gap_uses_cash_minus_tickets(self):
        positive = normalize_board_row(
            {"tickets_sbd_t": 35, "cash_sbd_t": 65}
        )["markets"][2]
        negative = normalize_board_row(
            {"tickets_sbd_t": 65, "cash_sbd_t": 35}
        )["markets"][2]

        self.assertEqual(positive["combined_gap"], 30)
        self.assertEqual(positive["pressure_label"], "Cash")
        self.assertEqual(positive["sharp_pick"], "over")
        self.assertEqual(positive["sharp_reason"], "Positive favors Over")
        self.assertEqual(negative["combined_gap"], -30)
        self.assertEqual(negative["pressure_label"], "Tickets")
        self.assertEqual(negative["sharp_pick"], "under")
        self.assertEqual(negative["sharp_reason"], "Negative favors Under")

    def test_side_gap_calculated_when_tickets_or_cash_is_0_or_100(self):
        row_tickets_100 = normalize_board_row(
            {
                "id": 1,
                "tickets_dk": 100,
                "cash_dk": 50,
            }
        )
        spread_t100 = row_tickets_100["markets"][0]
        self.assertEqual(spread_t100["combined_gap"], 50)

        row_cash_0 = normalize_board_row(
            {
                "id": 2,
                "tickets_dk": 40,
                "cash_dk": 0,
            }
        )
        spread_c0 = row_cash_0["markets"][0]
        self.assertEqual(spread_c0["combined_gap"], 40)

    def test_cash_majority_sort_ranks_by_cash_deviation_from_50(self):
        rows = [
            normalize_board_row(
                {
                    "id": 1,
                    "tickets_dk_ml": 0,
                    "cash_dk_ml": 0,  # normalized cash = 0 (-50)
                    "tickets_pk_ml": 100,
                    "cash_pk_ml": 100,  # normalized cash (invert=True) = 0 (-50) -> sum = -100, abs = 100
                }
            ),
            normalize_board_row(
                {
                    "id": 2,
                    "tickets_dk_ml": 100,
                    "cash_dk_ml": 100, # normalized cash = 100 (+50)
                    "tickets_pk_ml": 100,
                    "cash_pk_ml": 100,   # normalized cash (invert=True) = 0 (-50) -> sum = 0, abs = 0
                }
            ),
            normalize_board_row(
                {
                    "id": 3,
                    "tickets_dk": 0,
                    "cash_dk": 0,      # high spread cash diff (excluded)
                    "tickets_dk_ml": 50,
                    "cash_dk_ml": 50,   # moneyline cash = 50 (diff = 0)
                }
            ),
            normalize_board_row({"id": 4}), # no moneyline cash
        ]
        sorted_rows = sort_board_rows(rows, "cash_majority")
        self.assertEqual([row["id"] for row in sorted_rows], [1, 2, 3, 4])

    def test_total_combined_sort_adds_abs_side_and_abs_total_gaps(self):
        rows = [
            normalize_board_row(
                {
                    "id": 1,
                    "tickets_dk": 70,
                    "cash_dk": 50,  # gap = 20
                    "tickets_circa": 65,
                    "cash_circa": 50, # gap = 15
                    "tickets_dk_ml": 60,
                    "cash_dk_ml": 30, # gap = 30 -> side_sum = 20 + 15 + 30 = 65 -> abs = 65
                    "tickets_dk_t": 80,
                    "cash_dk_t": 40,  # gap = -40
                    "tickets_circa_t": 70,
                    "cash_circa_t": 60, # gap = -10 -> total_sum = -50 -> abs = 50. Combined = 115
                }
            ),
            normalize_board_row(
                {
                    "id": 2,
                    "tickets_dk": 70,
                    "cash_dk": 50,   # gap = +20
                    "tickets_dk_ml": 40,
                    "cash_dk_ml": 60,  # gap = -20 (conflicts -> side_sum = 0)
                    "tickets_dk_t": 70,
                    "cash_dk_t": 50,   # gap = -20 -> total_sum = -20 -> abs = 20. Combined = 20
                }
            ),
            normalize_board_row({"id": 3}),
        ]
        sorted_rows = sort_board_rows(rows, "total_combined")
        self.assertEqual([row["id"] for row in sorted_rows], [1, 2, 3])

    def test_health_sort_ranks_by_abs_health_diff_descending(self):
        rows = [
            {"id": 1, "abs_health_diff": 4.5, "away_team": "Team A", "home_team": "Team B"},
            {"id": 2, "abs_health_diff": 18.2, "away_team": "Team C", "home_team": "Team D"},
            {"id": 3, "abs_health_diff": None, "away_team": "Team E", "home_team": "Team F"},
            {"id": 4, "abs_health_diff": 9.0, "away_team": "Team G", "home_team": "Team H"},
        ]
        sorted_rows = sort_board_rows(rows, "health")
        self.assertEqual([r["id"] for r in sorted_rows], [2, 4, 1, 3])

    def test_sort_aliases_and_health_choices(self):
        from sports.board import SORT_CHOICES
        sort_keys = [k for k, _ in SORT_CHOICES]
        self.assertIn("health", sort_keys)
        self.assertIn("individual_gap", sort_keys)
        self.assertIn("per_source", sort_keys)

        rows = [
            {"id": 1, "markets": [{"combined_gap": 20.0}, {"combined_gap": 10.0}, {"combined_gap": 5.0}]},
            {"id": 2, "markets": [{"combined_gap": 85.0}, {"combined_gap": 40.0}, {"combined_gap": 10.0}]},
        ]
        sorted_alias = sort_board_rows(rows, "top_signals")
        self.assertEqual([r["id"] for r in sorted_alias], [2, 1])

    def test_sort_uses_absolute_market_gap_and_places_missing_last(self):
        rows = [
            normalize_board_row({"id": 1, "tickets_dk_ml": 55, "cash_dk_ml": 45}),
            normalize_board_row({"id": 2, "tickets_dk_ml": 20, "cash_dk_ml": 80}),
            normalize_board_row({"id": 3}),
        ]

        sorted_rows = sort_board_rows(rows, "moneyline")

        self.assertEqual([row["id"] for row in sorted_rows], [2, 1, 3])

    def test_combined_side_sort_sums_before_taking_absolute_value(self):
        rows = [
            normalize_board_row(
                {
                    "id": 1,
                    "tickets_dk": 70,
                    "cash_dk": 30,
                    "tickets_dk_ml": 30,
                    "cash_dk_ml": 65,
                }
            ),
            normalize_board_row(
                {
                    "id": 2,
                    "tickets_dk": 60,
                    "cash_dk": 40,
                    "tickets_dk_ml": 65,
                    "cash_dk_ml": 35,
                }
            ),
            normalize_board_row({"id": 3, "tickets_dk": 10, "cash_dk": 50}),
            normalize_board_row({"id": 4}),
        ]

        sorted_rows = sort_board_rows(rows, "sides")

        # Game 2: abs(20 + 30) = 50; game 3: abs(-40) = 40;
        # game 1: abs(40 - 35) = 5; game 4 has no side gaps.
        self.assertEqual([row["id"] for row in sorted_rows], [2, 3, 1, 4])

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

    def test_analysis_selection_text_uses_team_and_market(self):
        game = {"away_team": "MIL", "home_team": "PIT"}

        self.assertEqual(selection_text(game, "spread", "away"), "MIL @ PIT - MIL Spread")
        self.assertEqual(selection_text(game, "total", "under"), "MIL @ PIT - Under Total")

    def test_analysis_selection_text_includes_lines_and_road_flips(self):
        game = {
            "away_team": "CIN",
            "home_team": "SFO",
            "close": -1.5,
            "close_ml": -125,
            "total": 8.5,
        }
        self.assertEqual(selection_text(game, "spread", "away"), "CIN @ SFO - CIN (+1.5) Spread")
        self.assertEqual(selection_text(game, "spread", "home"), "CIN @ SFO - SFO (-1.5) Spread")
        self.assertEqual(selection_text(game, "moneyline", "away"), "CIN @ SFO - CIN (+112) Moneyline")
        self.assertEqual(selection_text(game, "moneyline", "home"), "CIN @ SFO - SFO (-125) Moneyline")
        self.assertEqual(selection_text(game, "total", "under"), "CIN @ SFO - Under 8.5 Total")
        self.assertEqual(selection_text(game, "total", "over"), "CIN @ SFO - Over 8.5 Total")
        self.assertEqual(selection_text(game, "team_total", "home_over"), "CIN @ SFO - SFO Over 5 Team Total")
        self.assertEqual(selection_text(game, "team_total", "away_under"), "CIN @ SFO - CIN Under 3.5 Team Total")

    def test_format_top_signal_display_moneyline_road_flip(self):
        row = {"away_team": "CIN", "home_team": "SFO"}
        market = {"key": "moneyline", "line": -125, "combined_gap": -30.0}
        display_game, display_market = format_top_signal_display(row, market, pick_override="away")
        self.assertEqual(display_game, "CIN +112 @ SFO")
        self.assertEqual(display_market, "Moneyline CIN +112")

        display_game_home, display_market_home = format_top_signal_display(row, market, pick_override="home")
        self.assertEqual(display_game_home, "CIN @ SFO -125")
        self.assertEqual(display_market_home, "Moneyline SFO -125")

    def test_format_alert_pick_instruction(self):
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from check_starting_soon_alerts import format_alert_pick_instruction

        markets = {
            "spread": {"line": -1.5},
            "moneyline": {"line": -130},
            "total": {"line": 8.5},
        }

        # Road team spread (flipped from -1.5 to +1.5 with Points unit)
        self.assertEqual(
            format_alert_pick_instruction("spread", "away", "SFO", "CIN", markets=markets),
            "Take CIN (+1.5 Points) against"
        )
        # Home team spread
        self.assertEqual(
            format_alert_pick_instruction("spread", "home", "SFO", "CIN", markets=markets),
            "Take SFO (-1.5 Points) against"
        )
        # Road team moneyline (flipped from -130 to +130 with ML tag)
        self.assertEqual(
            format_alert_pick_instruction("moneyline", "away", "SFO", "CIN", markets=markets),
            "Take CIN (+130) ML against"
        )
        # Home team moneyline
        self.assertEqual(
            format_alert_pick_instruction("moneyline", "home", "SFO", "CIN", markets=markets),
            "Take SFO (-130) ML against"
        )
        # Total Under
        self.assertEqual(
            format_alert_pick_instruction("total", "under", "SFO", "CIN", markets=markets),
            "Take UNDER 8.5 Points in"
        )
        # Total Over
        self.assertEqual(
            format_alert_pick_instruction("total", "over", "SFO", "CIN", markets=markets),
            "Take OVER 8.5 Points in"
        )
        # Tennis Total (Games)
        self.assertEqual(
            format_alert_pick_instruction("total", "over", "Alcaraz", "Sinner", markets={"total": {"line": 22.5}}, sport_prefix="TEN"),
            "Take OVER 22.5 Games in"
        )
        # UFC Total (Rounds)
        self.assertEqual(
            format_alert_pick_instruction("total", "over", "Jenkins", "Woodson", markets={"total": {"line": 1.5}}, sport_prefix="UFC"),
            "Take OVER 1.5 Rounds in"
        )
        # Team Total Home Over: (8.5 - (-1.5)) / 2 = 5.0
        self.assertEqual(
            format_alert_pick_instruction("team_total", "home_over", "SFO", "CIN", markets=markets),
            "Take SFO OVER 5 Team Total Points against"
        )
        # Team Total Away Under: (8.5 + (-1.5)) / 2 = 3.5
        self.assertEqual(
            format_alert_pick_instruction("team_total", "away_under", "SFO", "CIN", markets=markets),
            "Take CIN UNDER 3.5 Team Total Points against"
        )
        # Team Total with fractional imputed line (Total 9.0, Spread -1.5):
        # Home TT = (9.0 - (-1.5)) / 2 = 5.25 -> rounded to nearest 0.5 = 5.5
        # Away TT = (9.0 + (-1.5)) / 2 = 3.75 -> rounded to nearest 0.5 = 4.0
        markets_9 = {
            "spread": {"line": -1.5},
            "total": {"line": 9.0},
        }
        self.assertEqual(
            format_alert_pick_instruction("team_total", "home_over", "SFO", "CIN", markets=markets_9),
            "Take SFO OVER 5.5 Team Total Points against"
        )
        self.assertEqual(
            format_alert_pick_instruction("team_total", "away_over", "SFO", "CIN", markets=markets_9),
            "Take CIN OVER 4 Team Total Points against"
        )

    def test_classify_pick_type(self):
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from check_starting_soon_alerts import classify_pick_type

        self.assertEqual(classify_pick_type("spread"), "side")
        self.assertEqual(classify_pick_type("moneyline"), "side")
        self.assertEqual(classify_pick_type("side"), "side")
        self.assertEqual(classify_pick_type("total"), "total")
        self.assertEqual(classify_pick_type("team_total"), "team_total")
        self.assertEqual(classify_pick_type("tt"), "team_total")

    def test_group_triggers_by_pick_type_and_dedup_once_per_pick_type(self):
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from check_starting_soon_alerts import group_triggers_by_pick_type, is_pick_type_already_sent

        triggers = [
            {
                "type": "spread_74",
                "key": "2523329_sp_74",
                "market_key": "spread",
                "pick_key": "away",
                "instruction": "Take Carolina (+1.5) against",
                "detail": "Spread Gap: 80 (>=74, 3 sources)",
            },
            {
                "type": "decision_tree",
                "key": "2523329_dt_moneyline_away_public_fade",
                "market_key": "moneyline",
                "pick_key": "away",
                "instruction": "Take Carolina (+120) ML against",
                "detail": "Decision Tree (public_fade)",
            },
            {
                "type": "side",
                "key": "2523329_side_25",
                "market_key": "spread",
                "pick_key": "away",
                "instruction": "Take Carolina (+1.5) against",
                "detail": ">25.0 Gap/Source",
            },
            {
                "type": "total",
                "key": "2523329_total_17.5",
                "market_key": "total",
                "pick_key": "over",
                "instruction": "Take Over 6.0",
                "detail": ">17.5 Gap/Source",
            },
        ]

        grouped = group_triggers_by_pick_type(triggers)
        # Should emit at most 1 'side' group and 1 'total' group (not separate spread and moneyline groups)
        self.assertEqual(len(grouped), 2)
        side_entry = next(g for g in grouped if g[0] == "side")
        pick_type, market_type, pick_key, primary_trig, aligned_group, all_bucket = side_entry
        self.assertEqual(pick_type, "side")
        # Decision tree trigger should be prioritized as primary_trig
        self.assertEqual(primary_trig["type"], "decision_tree")
        self.assertEqual(market_type, "moneyline")
        self.assertEqual(pick_key, "away")
        self.assertEqual(len(all_bucket), 3)

        # Once any side alert is recorded in sent_state (even under legacy spread_away key),
        # is_pick_type_already_sent must return True for 'side'
        sent_state = {"2523329_spread_away": "2026-10-24T18:18:17"}
        self.assertTrue(is_pick_type_already_sent(sent_state, 2523329, "side", "moneyline", "away"))
        self.assertFalse(is_pick_type_already_sent(sent_state, 2523329, "total", "total", "over"))

    def test_does_snapshot_match_pick(self):
        import sys
        from pathlib import Path
        from unittest.mock import MagicMock
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from check_starting_soon_alerts import does_snapshot_match_pick

        # Matching side (spread home matches moneyline home, spread home matches spread home)
        snap_side_home = MagicMock(market="spread", pick="home")
        snap_ml_home = MagicMock(market="moneyline", pick="home")
        snap_side_away = MagicMock(market="spread", pick="away")

        self.assertTrue(does_snapshot_match_pick(snap_side_home, "spread", "home"))
        self.assertTrue(does_snapshot_match_pick(snap_ml_home, "spread", "home"))
        self.assertTrue(does_snapshot_match_pick(snap_side_home, "moneyline", "home"))
        self.assertFalse(does_snapshot_match_pick(snap_side_away, "spread", "home"))

        # Different pick type: side vs total vs team_total
        snap_total_over = MagicMock(market="total", pick="over")
        snap_total_under = MagicMock(market="total", pick="under")
        snap_tt_home_over = MagicMock(market="team_total", pick="home_over")
        snap_tt_away_under = MagicMock(market="team_total", pick="away_under")

        # Side alert cannot match total or team_total snapshots
        self.assertFalse(does_snapshot_match_pick(snap_total_over, "spread", "home"))
        self.assertFalse(does_snapshot_match_pick(snap_tt_home_over, "spread", "home"))

        # Total alert cannot match side or team_total snapshots
        self.assertFalse(does_snapshot_match_pick(snap_side_home, "total", "over"))
        self.assertFalse(does_snapshot_match_pick(snap_tt_home_over, "total", "over"))
        self.assertTrue(does_snapshot_match_pick(snap_total_over, "total", "over"))
        self.assertFalse(does_snapshot_match_pick(snap_total_under, "total", "over"))

        # Team total alert cannot match side or total snapshots
        self.assertFalse(does_snapshot_match_pick(snap_side_home, "team_total", "home_over"))
        self.assertFalse(does_snapshot_match_pick(snap_total_over, "team_total", "home_over"))
        self.assertTrue(does_snapshot_match_pick(snap_tt_home_over, "team_total", "home_over"))
        self.assertFalse(does_snapshot_match_pick(snap_tt_away_under, "team_total", "home_over"))

    def test_is_recent_snapshot(self):
        import sys
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from unittest.mock import MagicMock
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from check_starting_soon_alerts import is_recent_snapshot

        now = datetime(2026, 9, 22, 18, 40, tzinfo=timezone.utc)
        game_date = datetime(2026, 9, 22, 19, 0, tzinfo=timezone.utc)  # Game at 7:00 PM

        # Snapshot taken at 6:15 PM (25 mins ago, 45 mins before game): recent!
        snap_recent = MagicMock(created_at=datetime(2026, 9, 22, 18, 15, tzinfo=timezone.utc))
        self.assertTrue(is_recent_snapshot(snap_recent, game_date=game_date, now=now, max_age_hours=1.0))

        # Snapshot taken at 10:00 AM (8h 40m ago, 9h before game): older than hour!
        snap_old = MagicMock(created_at=datetime(2026, 9, 22, 10, 0, tzinfo=timezone.utc))
        self.assertFalse(is_recent_snapshot(snap_old, game_date=game_date, now=now, max_age_hours=1.0))

        # Snapshot taken at 5:30 PM (1h 10m ago): older than 1 hour from now!
        snap_1h10m = MagicMock(created_at=datetime(2026, 9, 22, 17, 30, tzinfo=timezone.utc))
        self.assertFalse(is_recent_snapshot(snap_1h10m, game_date=game_date, now=now, max_age_hours=1.0))

        # Snapshot taken at 5:45 PM for 7:00 PM game (1h 15m before gametime): not within 1h of gametime!
        now_early = datetime(2026, 9, 22, 18, 35, tzinfo=timezone.utc)
        snap_545pm = MagicMock(created_at=datetime(2026, 9, 22, 17, 45, tzinfo=timezone.utc))
        self.assertFalse(is_recent_snapshot(snap_545pm, game_date=game_date, now=now_early, max_age_hours=1.0))

    def test_market_pick_options_supports_team_total(self):
        from sports.board import MARKET_PICK_OPTIONS
        self.assertIn("team_total", MARKET_PICK_OPTIONS)
        self.assertIn("tt", MARKET_PICK_OPTIONS)
        self.assertIn("home_over", MARKET_PICK_OPTIONS["team_total"])
        self.assertIn("away_under", MARKET_PICK_OPTIONS["team_total"])

    def test_deep_think_disabled_by_default(self):
        from sports.second_half_deep_think import is_deep_think_halftime_enabled
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {"ENABLE_GOOGLE_DEEP_THINK": "0", "DEEP_THINK_HALFTIME": "0"}):
            self.assertFalse(is_deep_think_halftime_enabled())

        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(is_deep_think_halftime_enabled())

        with patch.dict(os.environ, {"ENABLE_GOOGLE_DEEP_THINK": "1"}):
            self.assertTrue(is_deep_think_halftime_enabled())

    def test_deep_think_run_once_quiet_when_disabled(self):
        from sports.second_half_deep_think import run_once
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {"ENABLE_GOOGLE_DEEP_THINK": "0", "DEEP_THINK_HALFTIME": "0"}):
            # When disabled, run_once exits cleanly returning 0 without running any browser
            self.assertEqual(run_once(dry_run=True), 0)

    def test_halftime_live_sports_filtering(self):
        from sports.halftime_live_monitor import get_configured_sports, ELIGIBLE_HALFTIME_SPORTS
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {}, clear=True):
            sports = get_configured_sports()
            self.assertIn("NFL", sports)
            self.assertIn("CFB", sports)
            self.assertIn("NBA", sports)
            self.assertNotIn("MLB", sports)
            self.assertNotIn("NHL", sports)

        override = get_configured_sports("NFL,NBA")
        self.assertEqual(override, ("NFL", "NBA"))

    def test_halftime_live_dedup_and_already_handicapped(self):
        from sports.halftime_live_monitor import is_game_already_handicapped

        state = {"12345_halftime": "2026-09-22T19:00:00Z"}
        self.assertTrue(is_game_already_handicapped(12345, state=state))
        self.assertFalse(is_game_already_handicapped(99999, state=state))

    def test_run_once_delegates_to_live_in_play(self):
        from sports.second_half_deep_think import run_once
        from unittest.mock import patch

        with patch("sports.halftime_live_monitor.check_and_run_halftime_live_handicap") as mock_live:
            mock_live.return_value = [{"status": "ok"}]
            res = run_once(use_live_in_play=True, dry_run=True, model="claude_fable")
            mock_live.assert_called_once_with(
                dry_run=True,
                game_id=None,
                model="claude_fable",
                channel="betsy-live",
            )
            self.assertEqual(res, 0)

    def test_analysis_score_parsing(self):
        self.assertEqual(score_from_text("Confidence 7.5/10"), 7.5)
        self.assertEqual(score_from_text("MAD_GOOD_BET"), 8.0)
        self.assertEqual(score_from_text("VERY_BAD_BET"), 2.0)


class AnalysisModelAveragingTests(TestCase):
    def test_average_latest_score_uses_only_three_main_models(self):
        from sports.analysis import average_latest_score
        from sports.models import GameAnalysisSnapshot, ModelAnalysisAttempt

        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=99991,
            market="spread",
            pick="home",
            selection_text="Home -3.5",
        )
        # Main 3 models: OpenAI (8.0), Gemini (6.0), GPT-OSS (7.0) -> Average = 7.0
        ModelAnalysisAttempt.objects.create(
            snapshot=snapshot,
            provider="openai",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=8.0,
        )
        ModelAnalysisAttempt.objects.create(
            snapshot=snapshot,
            provider="gemini",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=6.0,
        )
        ModelAnalysisAttempt.objects.create(
            snapshot=snapshot,
            provider="gpt_oss",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=7.0,
        )
        # Secondary models: Claude (1.0), Grok (10.0) -> Should NOT affect average score
        ModelAnalysisAttempt.objects.create(
            snapshot=snapshot,
            provider="claude",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=1.0,
        )
        ModelAnalysisAttempt.objects.create(
            snapshot=snapshot,
            provider="grok",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=10.0,
        )

        self.assertEqual(average_latest_score(snapshot), 7.0)

    def test_super_grok_fable_average_score(self):
        from sports.analysis import super_grok_fable_average_score
        from sports.models import GameAnalysisSnapshot, ModelAnalysisAttempt

        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=99992,
            market="spread",
            pick="away",
            selection_text="Away +4.5",
        )
        # Claude (8.0), Grok (6.0) -> Average = 7.0
        ModelAnalysisAttempt.objects.create(
            snapshot=snapshot,
            provider="claude",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=8.0,
            analysis_text="Claude handicap analysis",
        )
        ModelAnalysisAttempt.objects.create(
            snapshot=snapshot,
            provider="grok",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=6.0,
            analysis_text="Grok handicap analysis",
        )
        self.assertEqual(super_grok_fable_average_score(snapshot), 7.0)

    @patch("gemini.gemini_summary.summarize_super_grok_fable")
    @patch("gemini.gemini_summary.summarize_full_5_models")
    def test_super_grok_fable_and_full_summary_generation(self, mock_full, mock_super):
        from sports.analysis import (
            generate_and_save_super_grok_fable_summary,
            generate_and_save_full_summary,
        )
        from sports.models import GameAnalysisSnapshot, ModelAnalysisAttempt

        mock_super.return_value = "• Super Grok and Fable agreement on derivative ML."
        mock_full.return_value = "• 5-Model consensus: strong advantage on away spread."

        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=99993,
            market="total",
            pick="under",
            selection_text="Under 215.5",
        )
        for provider in ("openai", "gemini", "gpt_oss", "claude", "grok"):
            ModelAnalysisAttempt.objects.create(
                snapshot=snapshot,
                provider=provider,
                status=ModelAnalysisAttempt.STATUS_COMPLETE,
                score=7.5,
                analysis_text=f"{provider} analysis text",
            )

        super_sum = generate_and_save_super_grok_fable_summary(snapshot)
        full_sum = generate_and_save_full_summary(snapshot)

        snapshot.refresh_from_db()
        self.assertEqual(snapshot.super_grok_fable_summary_text, super_sum)
        self.assertEqual(snapshot.super_grok_fable_avg_score, 7.5)
        self.assertEqual(snapshot.full_summary_text, full_sum)


class AutomatedAlertTests(SimpleTestCase):
    def test_qualifies_unanimous_side_and_total_markets(self):
        candidates = qualifying_candidates(
            {
                "id": 101,
                "date": datetime(2026, 7, 13, 21, 30),
                "sport": "MLB",
                "away_team": "Away",
                "home_team": "Home",
                "tickets_dk": 90,
                "cash_dk": 10,
                "tickets_circa": 70,
                "cash_circa": 30,
                "tickets_dk_t": 20,
                "cash_dk_t": 80,
                "tickets_circa_t": 30,
                "cash_circa_t": 70,
            }
        )

        self.assertEqual(
            [(item.market, item.pick, item.combined_gap) for item in candidates],
            [("spread", "home", 120.0), ("total", "over", 100.0)],
        )

    def test_rejects_market_when_any_directional_source_disagrees(self):
        candidates = qualifying_candidates(
            {
                "id": 102,
                "date": datetime(2026, 7, 13, 21, 30),
                "tickets_dk": 100,
                "cash_dk": 0,
                "tickets_circa": 40,
                "cash_circa": 60,
            }
        )

        self.assertEqual(candidates, [])

    def test_requires_two_sources_and_strictly_more_than_threshold(self):
        one_source = qualifying_candidates(
            {"id": 103, "date": datetime(2026, 7, 13), "tickets_dk": 90, "cash_dk": 10}
        )
        exactly_fifty = qualifying_candidates(
            {
                "id": 104,
                "date": datetime(2026, 7, 13),
                "tickets_dk": 65,
                "cash_dk": 35,
                "tickets_circa": 60,
                "cash_circa": 40,
            }
        )

        self.assertEqual(one_source, [])
        self.assertEqual(exactly_fifty, [])

    def test_ignores_negative_missing_value_sentinels(self):
        candidates = qualifying_candidates(
            {
                "id": 105,
                "date": datetime(2026, 7, 13),
                "tickets_dk": 90,
                "cash_dk": 10,
                "tickets_circa": -1,
                "cash_circa": 20,
            }
        )

        self.assertEqual(candidates, [])

    def test_successful_scores_ignore_failed_models(self):
        results = [
            {"status": "complete", "score": 6.0},
            {"status": "failed", "score": None},
            {"status": "complete", "score": 7.0},
        ]

        self.assertEqual(successful_scores(results), [6.0, 7.0])

    def test_refresh_gate_requires_same_market_pick_to_still_qualify(self):
        alert = SimpleNamespace(market="spread", pick="home")
        still_qualifies = {
            "id": 106,
            "date": datetime(2026, 7, 13, 21, 30),
            "tickets_dk": 90,
            "cash_dk": 10,
            "tickets_circa": 70,
            "cash_circa": 30,
        }
        now_disagrees = {
            **still_qualifies,
            "tickets_circa": 30,
            "cash_circa": 70,
        }

        candidate = revalidated_candidate(alert, still_qualifies)

        self.assertEqual(candidate.pick, "home")
        self.assertIsNone(revalidated_candidate(alert, now_disagrees))

    def test_refresh_plan_uses_major_board_and_detects_pikkit_dependency(self):
        context = {
            "sport": "MLB",
            "tickets_pk": 80,
            "cash_pk": 20,
        }

        self.assertEqual(refresh_group(context), "major")
        self.assertTrue(market_uses_pikkit(context, "spread"))
        self.assertEqual(market_source_keys(context, "spread"), {"pikkit"})
        self.assertEqual(refresh_group({"sport": "SOC"}), "other")

    def test_slack_alert_contains_shared_detail_link(self):
        alert = SimpleNamespace(
            pk=12,
            game_start=datetime(2026, 7, 13, 21, 30),
            combined_gap=72.5,
            detected_combined_gap=72.5,
            average_score=6.25,
            source_count=3,
            detail_url="https://betsy.example.com/betsy/games/101/spread/home/",
        )
        snapshot = SimpleNamespace(
            selection_text="Away @ Home - Home Spread",
            raw_data={"game": {"away_team": "Away", "home_team": "Home", "sport": "MLB"}},
        )
        results = [
            {"label": "OpenAI", "status": "complete"},
            {"label": "Gemini", "status": "complete"},
            {"label": "Claude", "status": "failed"},
        ]

        blocks = build_auto_alert_blocks(alert, snapshot, results)
        button = blocks[-1]["elements"][0]

        self.assertEqual(button["url"], alert.detail_url)
        self.assertEqual(button["text"]["text"], "View analysis")

        # When super_grok_fable_avg_score is present, it is included in fields
        snapshot.super_grok_fable_avg_score = 8.5
        blocks_with_super = build_auto_alert_blocks(alert, snapshot, results)
        fields = blocks_with_super[2]["fields"]
        self.assertTrue(any("Super Grok/Fable" in f["text"] and "8.5/10" in f["text"] for f in fields))

    def test_auto_alert_routes_tennis_to_tennis_channel(self):
        from .auto_alerts import AlertCandidate, prepare_alert, resolve_auto_alert_channel
        from .slack_alerts import resolve_channel

        # Tennis candidate should resolve to 'tennis'
        tennis_cand = AlertCandidate(
            sports_data_id=9901,
            game_start=datetime(2026, 8, 26, 14, 0),
            market="moneyline",
            pick="home",
            combined_gap=65.0,
            source_count=2,
            sport="TEN",
        )
        self.assertEqual(resolve_auto_alert_channel(tennis_cand), "tennis")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(tennis_cand)), "#tennis")

        # CFB candidate should resolve to 'cfb'
        cfb_cand = AlertCandidate(
            sports_data_id=9903,
            game_start=datetime(2026, 8, 27, 18, 0),
            market="spread",
            pick="away",
            combined_gap=60.0,
            source_count=2,
            sport="CFB",
        )
        self.assertEqual(resolve_auto_alert_channel(cfb_cand), "cfb")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(cfb_cand)), "#cfb")

        # XFB (NFL Preseason / Spring Football) candidate should resolve to 'nfl'
        xfb_cand = AlertCandidate(
            sports_data_id=9911,
            game_start=datetime(2026, 8, 28, 20, 0),
            market="spread",
            pick="home",
            combined_gap=62.0,
            source_count=2,
            sport="XFB",
        )
        self.assertEqual(resolve_auto_alert_channel(xfb_cand), "nfl")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(xfb_cand)), "#nfl")

        # MLB candidate should resolve to 'mlb'
        mlb_cand = AlertCandidate(
            sports_data_id=9902,
            game_start=datetime(2026, 8, 26, 19, 0),
            market="spread",
            pick="home",
            combined_gap=55.0,
            source_count=3,
            sport="MLB",
        )
        self.assertEqual(resolve_auto_alert_channel(mlb_cand), "mlb")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(mlb_cand)), "#mlb")

        # NHL candidate should resolve to 'hockey'
        nhl_cand = AlertCandidate(
            sports_data_id=9905,
            game_start=datetime(2026, 10, 10, 19, 0),
            market="moneyline",
            pick="home",
            combined_gap=58.0,
            source_count=3,
            sport="NHL",
        )
        self.assertEqual(resolve_auto_alert_channel(nhl_cand), "hockey")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(nhl_cand)), "#hockey")

        # SOC candidate should resolve to 'worldcup'
        soc_cand = AlertCandidate(
            sports_data_id=9906,
            game_start=datetime(2026, 8, 28, 15, 0),
            market="moneyline",
            pick="home",
            combined_gap=52.0,
            source_count=2,
            sport="SOC",
        )
        self.assertEqual(resolve_auto_alert_channel(soc_cand), "worldcup")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(soc_cand)), "#worldcup")

        # OLY candidate should resolve to 'olympics'
        oly_cand = AlertCandidate(
            sports_data_id=9907,
            game_start=datetime(2028, 7, 20, 12, 0),
            market="moneyline",
            pick="away",
            combined_gap=60.0,
            source_count=2,
            sport="OLY",
        )
        self.assertEqual(resolve_auto_alert_channel(oly_cand), "olympics")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(oly_cand)), "#olympics")

        # CBB candidate should resolve to 'cbb'
        cbb_cand = AlertCandidate(
            sports_data_id=9908,
            game_start=datetime(2026, 11, 15, 19, 0),
            market="spread",
            pick="home",
            combined_gap=60.0,
            source_count=3,
            sport="CBB",
        )
        self.assertEqual(resolve_auto_alert_channel(cbb_cand), "cbb")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(cbb_cand)), "#cbb")

        # BOX candidate should resolve to 'ufc'
        box_cand = AlertCandidate(
            sports_data_id=9909,
            game_start=datetime(2026, 9, 20, 22, 0),
            market="moneyline",
            pick="away",
            combined_gap=55.0,
            source_count=2,
            sport="BOX",
        )
        self.assertEqual(resolve_auto_alert_channel(box_cand), "ufc")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(box_cand)), "#ufc")

        # CBASE candidate should resolve to 'cbase'
        cbase_cand = AlertCandidate(
            sports_data_id=9910,
            game_start=datetime(2027, 3, 10, 16, 0),
            market="moneyline",
            pick="home",
            combined_gap=50.0,
            source_count=2,
            sport="CBASE",
        )
        self.assertEqual(resolve_auto_alert_channel(cbase_cand), "cbase")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(cbase_cand)), "#cbase")

        # Unknown sport candidate should default to 'betsy'
        unknown_cand = AlertCandidate(
            sports_data_id=9904,
            game_start=datetime(2026, 8, 26, 19, 0),
            market="spread",
            pick="home",
            combined_gap=55.0,
            source_count=3,
            sport="XYZ",
        )
        self.assertEqual(resolve_auto_alert_channel(unknown_cand), "betsy")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(unknown_cand)), "#betsy")

    def test_auto_alert_routing_based_on_ai_score_7_11_threshold(self):
        from .auto_alerts import AlertCandidate, resolve_auto_alert_channel
        from .slack_alerts import resolve_channel

        mlb_cand = AlertCandidate(
            sports_data_id=9902,
            game_start=datetime(2026, 8, 26, 19, 0),
            market="spread",
            pick="home",
            combined_gap=55.0,
            source_count=3,
            sport="MLB",
        )
        # Average score >= 7.11 -> sport channel (#mlb)
        self.assertEqual(resolve_auto_alert_channel(mlb_cand, average_score=7.11), "mlb")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(mlb_cand, average_score=7.11)), "#mlb")
        self.assertEqual(resolve_auto_alert_channel(mlb_cand, average_score=8.50), "mlb")

        # Average score < 7.11 -> #betsy-knn
        self.assertEqual(resolve_auto_alert_channel(mlb_cand, average_score=7.10), "betsy-knn")
        self.assertEqual(resolve_channel(resolve_auto_alert_channel(mlb_cand, average_score=7.10)), "#betsy-knn")
        self.assertEqual(resolve_auto_alert_channel(mlb_cand, average_score=6.00), "betsy-knn")

    def test_auto_alert_blocks_in_betsy_knn_has_post_to_sport_button(self):
        from .auto_alerts import AutomatedPickAlert
        from .slack_alerts import build_auto_alert_blocks

        alert = AutomatedPickAlert(
            pk=105,
            sports_data_id=105,
            market="spread",
            pick="home",
            game_start=datetime(2026, 7, 13, 21, 30),
            combined_gap=72.5,
            detected_combined_gap=72.5,
            average_score=6.80,
            source_count=3,
            detail_url="https://betsy.example.com/betsy/games/105/spread/home/",
            slack_channel="betsy-knn",
        )
        snapshot = SimpleNamespace(
            pk=105,
            selection_text="Away @ Home - Home Spread",
            raw_data={"game": {"away_team": "Away", "home_team": "Home", "sport": "MLB"}},
        )
        results = [
            {"label": "OpenAI", "status": "complete"},
            {"label": "Gemini", "status": "complete"},
            {"label": "GPT-OSS", "status": "complete"},
        ]

        # In #betsy-knn, action buttons include View analysis AND Post to #mlb
        knn_blocks = build_auto_alert_blocks(alert, snapshot, results)
        action_elements = knn_blocks[-1]["elements"]
        self.assertEqual(len(action_elements), 2)
        self.assertEqual(action_elements[0]["text"]["text"], "View analysis")
        self.assertEqual(action_elements[1]["text"]["text"], "📢 Post to #mlb")

        # In direct #mlb channel, action buttons ONLY include View analysis
        alert.slack_channel = "mlb"
        mlb_blocks = build_auto_alert_blocks(alert, snapshot, results)
        mlb_action_elements = mlb_blocks[-1]["elements"]
        self.assertEqual(len(mlb_action_elements), 1)
        self.assertEqual(mlb_action_elements[0]["text"]["text"], "View analysis")

    def test_resolve_channel_custom_testing_channel(self):
        from .slack_alerts import resolve_channel
        # Explicit testing channel
        self.assertEqual(resolve_channel("betsy-knn"), "#betsy-knn")
        self.assertEqual(resolve_channel("#betsy-knn"), "#betsy-knn")
        self.assertEqual(resolve_channel("tennis"), "#tennis")
        self.assertEqual(resolve_channel("cfb"), "#cfb")
        self.assertEqual(resolve_channel("mlb"), "#mlb")
        self.assertEqual(resolve_channel("hockey"), "#hockey")
        self.assertEqual(resolve_channel("worldcup"), "#worldcup")
        self.assertEqual(resolve_channel("world-cup"), "#world-cup")
        self.assertEqual(resolve_channel("olympics"), "#olympics")
        self.assertEqual(resolve_channel("cbb"), "#cbb")
        self.assertEqual(resolve_channel("cbase"), "#cbase")
        self.assertEqual(resolve_channel("ufc"), "#ufc")

    def test_tennis_decision_tree_requires_30k_volume(self):
        from .board import evaluate_decision_tree_game, is_decision_tree_game

        # Tennis game with qualifying gaps (e.g. Rule 1: Underdog Steam) but LOW volume ($10,000)
        low_vol_game = {
            "id": 8801,
            "sport": "TEN",
            "away_team": "Carlos Alcaraz",
            "home_team": "Jannik Sinner",
            "raw_total_wagered_pk": 10000.0,
            "raw_wager_sum": 0.0,
            "markets": [
                {
                    "key": "moneyline",
                    "line_label": "+120",
                    "sources": [
                        {"key": "pk", "tickets": 40.0, "cash": 60.0}, # gap = +20 on away
                        {"key": "dk", "tickets": 40.0, "cash": 50.0}, # gap = +10 on away
                    ],
                }
            ],
            "raw": {
                "line_moneyline_dk": "+120",
                "close_ml_pk": "-140",
                "total_wagered_pk": 10000.0,
                "tickets_pk_ml": 40.0,
                "cash_pk_ml": 60.0,
                "tickets_dk_ml": 40.0,
                "cash_dk_ml": 50.0,
            }
        }

        # Should NOT qualify because volume < $15,000 for Tennis
        res_low = evaluate_decision_tree_game(low_vol_game)
        self.assertFalse(res_low["qualifies"])
        self.assertEqual(res_low["plays"], [])
        self.assertFalse(is_decision_tree_game(low_vol_game))

        # Same tennis game with $18,000 volume (>= $15,000 Tennis threshold)
        mid_vol_game = dict(low_vol_game)
        mid_vol_game["raw_total_wagered_pk"] = 18000.0
        mid_vol_game["raw"] = dict(low_vol_game["raw"])
        mid_vol_game["raw"]["total_wagered_pk"] = 18000.0
        res_mid = evaluate_decision_tree_game(mid_vol_game)
        self.assertTrue(res_mid["qualifies"])

        # Same tennis game with HIGH volume ($45,000)
        high_vol_game = dict(low_vol_game)
        high_vol_game["raw_total_wagered_pk"] = 45000.0
        high_vol_game["raw"] = dict(low_vol_game["raw"])
        high_vol_game["raw"]["total_wagered_pk"] = 45000.0

        # Should qualify for Decision Tree Rule 1
        res_high = evaluate_decision_tree_game(high_vol_game)
        self.assertTrue(res_high["qualifies"])
        self.assertEqual(len(res_high["plays"]), 1)
        self.assertEqual(res_high["plays"][0]["leaf_id"], "dog_steam")
        self.assertEqual(res_high["plays"][0]["leaf_badge"], "🌳 🎾 Underdog Steam")
        self.assertTrue(is_decision_tree_game(high_vol_game))

        # Test Tennis Over Steam rule 4 is disabled per user request
        tennis_total_game = {
            "id": 8802,
            "sport": "TEN",
            "away_team": "Novak Djokovic",
            "home_team": "Ben Shelton",
            "raw_total_wagered_pk": 50000.0,
            "raw_wager_sum": 0.0,
            "markets": [
                {
                    "key": "total",
                    "line_label": "22.5",
                    "winning_side": "over",
                    "sources": [
                        {"key": "pk", "tickets": 35.0, "cash": 60.0}, # gap = +25% on Over
                    ],
                }
            ],
            "raw": {
                "total_wagered_pk": 50000.0,
                "tickets_pk_t": 35.0,
                "cash_pk_t": 60.0,
                "lm_total_change_pk": 0.5,
                "num_bets_pk": 2500,
            }
        }
        res_tot = evaluate_decision_tree_game(tennis_total_game)
        self.assertFalse(res_tot["qualifies"])

        # Test Rule 5: Contrarian Public Fade Under (Over tickets <= 25%, Over gap >= 10%)
        fade_under_game = {
            "id": 8804,
            "sport": "TEN",
            "away_team": "Novak Djokovic",
            "home_team": "Ben Shelton",
            "raw_total_wagered_pk": 50000.0,
            "raw_wager_sum": 0.0,
            "markets": [
                {
                    "key": "total",
                    "line_label": "22.5",
                    "winning_side": "over",
                    "sources": [
                        {"key": "pk", "tickets": 20.0, "cash": 45.0}, # tickets <= 25%, gap = +25%
                    ],
                }
            ],
            "raw": {
                "total_wagered_pk": 50000.0,
                "tickets_pk_t": 20.0,
                "cash_pk_t": 45.0,
                "num_bets_pk": 2500,
            }
        }
        res_fade_under = evaluate_decision_tree_game(fade_under_game)
        self.assertTrue(res_fade_under["qualifies"])
        self.assertEqual(res_fade_under["plays"][0]["leaf_id"], "fade_under")

        # Test NBA Preseason Decision Tree (Gap 10+ with LM 2%+ the same way)
        nba_pre_game = {
            "id": 8805,
            "sport": "NBA",
            "date": "2026-10-05",
            "away_team": "Timberwolves",
            "home_team": "Bucks",
            "raw_total_wagered_pk": 1745.0,  # low volume, bypasses $30k gate during preseason
            "raw_wager_sum": 0.0,
            "markets": [
                {
                    "key": "spread",
                    "line_label": "+6.5",
                    "winning_side": "away",
                    "sources": [{"key": "pk", "tickets": 40.0, "cash": 22.0}],
                },
                {
                    "key": "total",
                    "line_label": "230.5",
                    "winning_side": "under",
                    "sources": [{"key": "pk", "tickets": 60.0, "cash": 43.0}],
                },
                {
                    "key": "moneyline",
                    "line_label": "+184",
                    "winning_side": "away",
                    "sources": [{"key": "pk", "tickets": 39.0, "cash": 49.0}],
                },
            ],
            "raw": {
                "date": "2026-10-05",
                "sport": "NBA",
                "total_wagered_pk": 1745.0,
                # Spread: gap = 22 - 40 = -18 (away), LM = -7.7% (away) -> picks away
                "tickets_pk": 40.0,
                "cash_pk": 22.0,
                "lm_spread_change_pk": -7.7,
                # Total: gap = 43 - 60 = -17 (under), LM = -5.1% (under) -> picks under
                "tickets_pk_t": 60.0,
                "cash_pk_t": 43.0,
                "lm_total_change_pk": -5.1,
                # Moneyline: gap = 49 - 39 = +10 (home), LM = +55.4% (home) -> picks home
                "tickets_pk_ml": 39.0,
                "cash_pk_ml": 49.0,
                "lm_ml_change_pk": 55.4,
            },
        }
        res_nba_pre = evaluate_decision_tree_game(nba_pre_game)
        self.assertTrue(res_nba_pre["qualifies"])
        self.assertEqual(len(res_nba_pre["plays"]), 3)
        sp_play = next(p for p in res_nba_pre["plays"] if p["market_key"] == "spread")
        self.assertEqual(sp_play["leaf_id"], "NbaPreseasonGapLM")
        self.assertEqual(sp_play["recommended_pick"], "away")
        self.assertEqual(sp_play["outcome"], "win")
        self.assertEqual(sp_play["badge_text"], "🌳 🏀 Preseason Gap+LM (23-10)")

        tot_play = next(p for p in res_nba_pre["plays"] if p["market_key"] == "total")
        self.assertEqual(tot_play["recommended_pick"], "under")
        self.assertEqual(tot_play["outcome"], "win")

        ml_play = next(p for p in res_nba_pre["plays"] if p["market_key"] == "moneyline")
        self.assertEqual(ml_play["recommended_pick"], "home")
        self.assertEqual(ml_play["outcome"], "loss")

        # Test opposing direction does not qualify
        nba_opposing_game = {
            "id": 8806,
            "sport": "NBA",
            "date": "2026-10-05",
            "away_team": "Away",
            "home_team": "Home",
            "raw_total_wagered_pk": 2000.0,
            "markets": [{"key": "spread", "sources": []}],
            "raw": {
                "date": "2026-10-05",
                "sport": "NBA",
                "tickets_pk": 40.0,
                "cash_pk": 60.0,  # gap = +20 (home)
                "lm_spread_change_pk": -5.0,  # LM = -5.0 (away) -> divergence
            },
        }
        res_opp = evaluate_decision_tree_game(nba_opposing_game)
        self.assertFalse(res_opp["qualifies"])

        # Test Chalk rule 3 is disabled
        chalk_game = {
            "id": 8803,
            "sport": "TEN",
            "away_team": "Player A",
            "home_team": "Player B",
            "raw_total_wagered_pk": 50000.0,
            "markets": [
                {
                    "key": "moneyline",
                    "line_label": "-400",
                    "sources": [
                        {"key": "pk", "tickets": 5.0, "cash": 5.0},  # home has 95% cash, 95% tix (chalk)
                        {"key": "dk", "tickets": 5.0, "cash": 5.0},  # home has 95% cash, 95% tix (chalk)
                    ],
                }
            ],
            "raw": {
                "total_wagered_pk": 50000.0,
                "tickets_pk_ml": 95.0,
                "cash_pk_ml": 95.0,
                "tickets_dk_ml": 5.0,
                "cash_dk_ml": 5.0,
            }
        }
        res_chalk = evaluate_decision_tree_game(chalk_game)
        # Should not qualify because Rule 3 is commented out
        self.assertFalse(res_chalk["qualifies"])

        # Test NFL Health Favorite with Sharp Agreement & Football Emoji
        nfl_fav_game = {
            "id": 9901,
            "sport": "NFL",
            "sport_prefix": "NFL",
            "away_team": "Kansas City Chiefs",
            "home_team": "Las Vegas Raiders",
            "health_diff": 9.0,
            "abs_health_diff": 9.0,
            "markets": [
                {
                    "key": "spread",
                    "line": 3.0,
                    "line_label": "-3.0",  # Away Fav
                    "sources": [
                        {"key": "dk", "tickets": 50.0, "cash": 40.0},  # gap = -10 (Away lean)
                        {"key": "pk", "tickets": 50.0, "cash": 40.0},  # gap = -10 (Away lean)
                    ],
                }
            ],
            "raw": {
                "open": 3.0,
                "close": 3.5,
            }
        }
        res_nfl_fav = evaluate_decision_tree_game(nfl_fav_game)
        self.assertTrue(res_nfl_fav["qualifies"])
        self.assertEqual(res_nfl_fav["plays"][0]["leaf_id"], "SharpFav")
        self.assertEqual(res_nfl_fav["plays"][0]["leaf_badge"], "🏈 🏥 Sharp Health Fav")
        self.assertIn("🏈", res_nfl_fav["plays"][0]["leaf_badge"])

        # Test NBA High-Volume Sharp Dog Steam (low-volume unconfirmed NbaHealthDog pruned)
        nba_dog_low_vol = {
            "id": 9902,
            "sport": "NBA",
            "sport_prefix": "NBA",
            "away_team": "Indiana Pacers",
            "home_team": "Boston Celtics",
            "health_diff": 6.0,
            "abs_health_diff": 6.0,
            "markets": [
                {
                    "key": "spread",
                    "line": -5.5,  # Boston Fav (-), Indiana Dog (+)
                    "line_label": "+5.5",
                    "sources": [
                        {"key": "pk", "tickets": 40.0, "cash": 30.0},  # gap = -10 (Away Indiana lean)
                    ],
                }
            ],
            "raw": {
                "open": -5.5,
                "close": -5.5,
            },
        }
        self.assertFalse(evaluate_decision_tree_game(nba_dog_low_vol)["qualifies"])

        nba_dog_game = dict(nba_dog_low_vol, raw_total_wagered_pk=50000.0)
        res_nba_dog = evaluate_decision_tree_game(nba_dog_game)
        self.assertTrue(res_nba_dog["qualifies"])
        self.assertEqual(res_nba_dog["plays"][0]["leaf_id"], "NbaSharpDog")
        self.assertEqual(res_nba_dog["plays"][0]["leaf_badge"], "🏀 🍃 Sharp Dog Steam")
        self.assertIn("🏀", res_nba_dog["plays"][0]["leaf_badge"])

        # Test PlayerProps 2x-Symmetrized Multi-Book Decision Tree (NBA Spread & Total + Tennis ML -200..+200)
        nba_pp_game = {
            "id": 9903,
            "sport": "NBA",
            "date": "2026-11-15",
            "away_team": "Lakers",
            "home_team": "Warriors",
            "raw_total_wagered_pk": 65000.0,
            "raw": {
                "id": 9903,
                "sport": "NBA",
                "date": "2026-11-15",
                "total_wagered_pk": 65000.0,
                # Spread: Away (Lakers) has PP tix=30%, cash=35%; Pikkit Home tix=60%, Home cash=35% (so Away tix=40%, Away cash=65%, gap=+25%); DK Away tix=40%, cash=55% (gap=+15%)
                # pk_cash_away (65) - pp_tix_away (30) = +35 >= 15, books_gap10 >= 2 -> PP_NBA_SharpVsRetail on "away"
                "tickets_pp": 30.0,
                "cash_pp": 35.0,
                "tickets_pk": 60.0,
                "cash_pk": 35.0,
                "tickets_dk": 40.0,
                "cash_dk": 55.0,
                "close_spread_pk": -4.5,
                # Total: Over has PP tix=50%, cash=65% (gap=+15%); Pikkit Over tix=50%, cash=65% (gap=+15%) -> PP_NBA_Tot_SharpCons on "over"
                "tickets_pp_t": 50.0,
                "cash_pp_t": 65.0,
                "tickets_pk_t": 50.0,
                "cash_pk_t": 65.0,
                "close_total_pk": 228.5,
            },
        }
        res_nba_pp = evaluate_decision_tree_game(nba_pp_game)
        self.assertTrue(res_nba_pp["qualifies"])
        pp_sp = next(p for p in res_nba_pp["plays"] if p["market_key"] == "spread")
        self.assertEqual(pp_sp["leaf_id"], "PP_NBA_SharpVsRetail")
        self.assertEqual(pp_sp["recommended_pick"], "away")
        self.assertTrue(pp_sp.get("is_pp_dt"))
        pp_tot = next(p for p in res_nba_pp["plays"] if p["market_key"] == "total")
        self.assertEqual(pp_tot["leaf_id"], "PP_NBA_Tot_SharpCons")
        self.assertEqual(pp_tot["recommended_pick"], "over")
        self.assertTrue(pp_tot.get("is_pp_dt"))

        # Verify PlayerProps data does not show up on Tennis or Soccer games
        ten_pp_ml_game = {
            "id": 9904,
            "sport": "TEN",
            "away_team": "Taylor Fritz",
            "home_team": "Tommy Paul",
            "raw_total_wagered_pk": 55000.0,
            "raw": {
                "id": 9904,
                "sport": "TEN",
                "total_wagered_pk": 55000.0,
                "close_ml_pk": -135.0,
                "tickets_pk_ml": 45.0,
                "cash_pk_ml": 65.0,
                "tickets_pp_ml": 70.0,
                "cash_pp_ml": 65.0,
            },
        }
        norm_ten = normalize_board_row(ten_pp_ml_game["raw"])
        for mkt in norm_ten["markets"]:
            self.assertNotIn("pp", [s["key"] for s in mkt["sources"]])
        res_ten_pp = evaluate_decision_tree_game(ten_pp_ml_game)
        self.assertFalse(res_ten_pp["qualifies"])

        soc_pp_game = {
            "id": 9905,
            "sport": "SOC",
            "away_team": "Arsenal",
            "home_team": "Chelsea",
            "tickets_dk_ml": 40.0,
            "cash_dk_ml": 55.0,
            "tickets_pp_ml": 25.0,
            "cash_pp_ml": 80.0,
            "tickets_pp_t": 30.0,
            "cash_pp_t": 75.0,
        }
        norm_soc = normalize_board_row(soc_pp_game)
        for mkt in norm_soc["markets"]:
            self.assertNotIn("pp", [s["key"] for s in mkt["sources"]])

    def test_playerprops_market_splits_extraction_v2_markets_format(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from update_playerprops_splits import extract_away_home_teams, extract_market_splits

        # 1. Test live v2 format with "markets"
        ev_v2 = {
            "sourceEventId": "NHL_34845405",
            "date": "2026-10-21T01:50:00.000Z",
            "league": "NHL",
            "sport": "Hockey",
            "teams": ["DET", "SEA"],
            "markets": {
                "MONEYLINE": {
                    "away": {"teamName": "DET", "betPercent": 30, "handlePercent": 36},
                    "home": {"teamName": "SEA", "betPercent": 70, "handlePercent": 64},
                },
                "SPREAD": {
                    "away": {"teamName": "DET", "betPercent": 43, "handlePercent": 37},
                    "home": {"teamName": "SEA", "betPercent": 57, "handlePercent": 63},
                },
                "TOTAL": {
                    "over": {"betPercent": 35, "handlePercent": 86},
                    "under": {"betPercent": 65, "handlePercent": 14},
                },
            },
        }
        away, home = extract_away_home_teams(ev_v2)
        self.assertEqual(away, "DET")
        self.assertEqual(home, "SEA")

        splits = extract_market_splits(ev_v2)
        self.assertIsNotNone(splits)
        self.assertEqual(splits["tot_over_tix"], 35)
        self.assertEqual(splits["tot_over_cash"], 86)
        self.assertEqual(splits["ml_away_tix"], 30)
        self.assertEqual(splits["ml_away_cash"], 36)
        self.assertEqual(splits["sp_away_tix"], 43)
        self.assertEqual(splits["sp_away_cash"], 37)

        # 2. Test legacy format with "cardInfo"
        ev_legacy = {
            "sourceEventId": "MLB_34243953",
            "cardInfo": {
                "MONEYLINE": {
                    "away": {"teamName": "SEA", "betPercent": 68, "handlePercent": 82},
                    "home": {"teamName": "DET", "betPercent": 32, "handlePercent": 18},
                },
                "SPREAD": {
                    "away": {"teamName": "SEA", "betPercent": 54, "handlePercent": 51},
                    "home": {"teamName": "DET", "betPercent": 46, "handlePercent": 49},
                },
                "TOTAL": {
                    "over": {"betPercent": 69, "handlePercent": 77},
                    "under": {"betPercent": 31, "handlePercent": 23},
                },
            },
        }
        away_l, home_l = extract_away_home_teams(ev_legacy)
        self.assertEqual(away_l, "SEA")
        self.assertEqual(home_l, "DET")

        splits_l = extract_market_splits(ev_legacy)
        self.assertIsNotNone(splits_l)
        self.assertEqual(splits_l["tot_over_tix"], 69)
        self.assertEqual(splits_l["tot_over_cash"], 77)
        self.assertEqual(splits_l["ml_away_tix"], 68)
        self.assertEqual(splits_l["ml_away_cash"], 82)
        self.assertEqual(splits_l["sp_away_tix"], 54)
        self.assertEqual(splits_l["sp_away_cash"], 51)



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

    def test_parse_vsin_markdown_pair_with_nested_brackets(self):
        from .vsin import strip_markdown_links
        content = """
| [MLB](/propicks/sport/?sportid=mlb&timeframe=current) | [Zachary Cohen](/propicks/vsinexpert/?timeframe=current&filter=&vsinexpertid=1213)  - VSiN.com - 2026-09-19 @ 12:58 PM EDT | Player |  |
| 0   --- | [Tue September 19th, 2026](/propicks/eventdate/?eventdate=2026-09-19) - 7:10 PM ET   ---   [Sean Burke (White Sox) OVER 5.5 [ Strikeouts ] (+105)](/propicks/game/?gameid=20260919MLB00006) | | |
| [CFB](/propicks/sport/?sportid=cfb&timeframe=current) | [Kelley Bydlon](/propicks/vsinexpert/?timeframe=current&filter=&vsinexpertid=1050)  - VSiN - 2026-09-20 @ 11:44 AM EDT | | |
| -   --- | [Sun September 20th, 2026](/propicks/eventdate/?eventdate=2026-09-20) - 1:00 PM ET   ---   [1Q - Ravens (-2.5) (-116) vs Saints [ 0.5 units ]](/propicks/game/?gameid=20260920NFL00035) | | |
"""
        rows = parse_vsin_picks_markdown(content)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["pick_text"], "Sean Burke (White Sox) OVER 5.5 [ Strikeouts ] (+105)")
        self.assertNotIn("/propicks/", rows[0]["pick_text"])
        self.assertEqual(rows[1]["pick_text"], "1Q - Ravens (-2.5) (-116) vs Saints [ 0.5 units ]")
        self.assertNotIn("/propicks/", rows[1]["pick_text"])

    def test_strip_markdown_links_edge_cases(self):
        from .vsin import strip_markdown_links
        self.assertEqual(strip_markdown_links(""), "")
        self.assertEqual(strip_markdown_links(None), "")
        self.assertEqual(strip_markdown_links("No link here"), "No link here")
        self.assertEqual(strip_markdown_links("[Simple Link](https://foo.bar)"), "Simple Link")
        self.assertEqual(
            strip_markdown_links("[Money Line - Rangers (-126) vs Red Sox [P. Sandoval vs J. Degrom] [ 2 units ]](/propicks/game/?gameid=20260915MLB00013)"),
            "Money Line - Rangers (-126) vs Red Sox [P. Sandoval vs J. Degrom] [ 2 units ]"
        )
        self.assertEqual(
            strip_markdown_links("[Link A [sub]](url1) and [Link B](url2)"),
            "Link A [sub] and Link B"
        )
        self.assertEqual(
            strip_markdown_links("Orphan path (/propicks/game/?gameid=123)"),
            "Orphan path"
        )


class VsinViewsAndPropMatchingTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="testvsinuser", password="password")
        self.user.profile.role = "VIP"
        self.user.profile.save()
        self.client.force_login(self.user)

    @patch("sports.views.refresh_vsin_picks_with_slack")
    def test_vsin_refresh_picks_endpoint(self, mock_refresh):
        mock_refresh.return_value = {"status": "ok"}
        url = reverse("vsin_refresh_picks")
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data.get("status"), "ok")
        self.assertTrue(mock_refresh.called)

    @patch("sports.vsin.subprocess.run")
    def test_vsin_run_model_endpoint(self, mock_subproc):
        mock_subproc.return_value = MagicMock(returncode=0)
        url = reverse("vsin_run_model", kwargs={"mid": 1234567})
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue("success" in data or "error" in data)

    @patch("urllib.request.urlopen")
    def test_prop_player_team_matching(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({
            "query": {"search": [{"snippet": "Aaron Judge plays for the New York Yankees", "title": "Aaron Judge"}]}
        }).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp
        from splits_helper import resolve_prop_player_team_game
        candidates = [
            (1, "2026-07-25", "MLB", "New York Yankees", "Boston Red Sox", "20260725MLB00001"),
        ]
        matched = resolve_prop_player_team_game(candidates, "MLB", "Aaron Judge Over 0.5 HRs")
        self.assertIsNotNone(matched)
        self.assertEqual(matched[3], "New York Yankees")

    def test_vsin_pick_analysis_target_and_active_models(self):
        from sports.vsin import resolve_pick_analysis_target, build_row, is_prop_pick
        game = {
            "id": 2514837,
            "home_team": "Alexander Bublik",
            "away_team": "Tommy Paul",
            "sport": "TEN"
        }
        # 1. Moneyline home match
        pick_text = "US Open - Money Line - Alexander Bublik ( +148 ) vs Tommy Paul"
        self.assertFalse(is_prop_pick(pick_text))
        mkt, pick, is_p = resolve_pick_analysis_target(pick_text, is_prop=False, game_ctx=game)
        self.assertEqual(mkt, "moneyline")
        self.assertEqual(pick, "home")
        self.assertFalse(is_p)

        # 2. Player prop detection
        prop_text = "Logan Gilbert (Mariners) OVER 7.5 [ Strikeouts ] (+215)"
        self.assertTrue(is_prop_pick(prop_text))
        mkt, pick, is_p = resolve_pick_analysis_target(prop_text, is_prop=True, game_ctx=game)
        self.assertTrue(is_p)

        # 3. Game total detection
        total_text = "San Jose ST at E Michigan - UNDER (56) (-110)"
        self.assertFalse(is_prop_pick(total_text))
        mkt, pick, is_p = resolve_pick_analysis_target(total_text, is_prop=False, game_ctx=game)
        self.assertEqual(mkt, "total")
        self.assertEqual(pick, "under")

        # 3b. Repeated matchup header with multiple ' at ' occurrences (regression for UnboundLocalError)
        nfl_game = {"id": 2524679, "home_team": "Eagles", "away_team": "Giants", "sport": "NFL"}
        away_spread_text = (
            "NFL Dustin Swedelson– Cashing Out– Nov 3, 3:10 AM Sun November 8th, 2026 – "
            "1:00 PM ET – Giants at Eagles Giants (-3) (-120) at Eagles"
        )
        mkt, pick, is_p = resolve_pick_analysis_target(away_spread_text, is_prop=False, game_ctx=nfl_game)
        self.assertEqual(mkt, "spread")
        self.assertEqual(pick, "away")
        self.assertFalse(is_p)

        home_spread_game = {"id": 2524680, "home_team": "Commanders", "away_team": "Rams", "sport": "NFL"}
        home_spread_text = (
            "NFL Wes Reynolds– Long Shots– Nov 4, 12:22 AM Sun November 8th, 2026 – "
            "1:00 PM ET – Rams at Commanders Commanders (+6) (-113) vs Rams"
        )
        mkt, pick, is_p = resolve_pick_analysis_target(home_spread_text, is_prop=False, game_ctx=home_spread_game)
        self.assertEqual(mkt, "spread")
        self.assertEqual(pick, "home")

        bare_multi_at_game = {"id": 2524681, "home_team": "Bears", "away_team": "Buccaneers", "sport": "NFL"}
        bare_multi_at_text = (
            "NFL Brandon Kravitz– Money Moves– Nov 4, 11:47 AM Sun November 8th, 2026 – "
            "8:20 PM ET – Buccaneers at Bears Buccaneers at Bears"
        )
        mkt, pick, is_p = resolve_pick_analysis_target(bare_multi_at_text, is_prop=False, game_ctx=bare_multi_at_game)
        self.assertEqual(mkt, "moneyline")
        self.assertIn(pick, ("home", "away"))

        # 4. Verify build_row uses exactly the 5 active models and builds the correct URL
        row = build_row(
            {"mid": 857153, "pick_text": pick_text, "sports_data_id": 2514837},
            db_pick=None,
            game_ctx=game
        )
        self.assertEqual(row["analysis_button_state"], "active")
        self.assertEqual(row["analysis_url"], "/betsy/games/2514837/moneyline/home/")
        provider_keys = [p["key"] for p in row["providers"]]
        self.assertEqual(provider_keys, ["openai", "gemini", "gpt_oss", "claude", "grok"])
        self.assertNotIn("kimi", provider_keys)

    def test_signup_get(self):
        client = Client()
        response = client.get(reverse("signup"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Create Account")

    def test_signup_post_creates_user(self):
        client = Client()
        response = client.post(
            reverse("signup"),
            {
                "username": "newsignupuser",
                "password1": "ComplexPassword123!",
                "password2": "ComplexPassword123!",
            },
        )
        self.assertEqual(response.status_code, 302)
        new_user = User.objects.filter(username="newsignupuser").first()
        self.assertIsNotNone(new_user)
        self.assertEqual(new_user.profile.role, "FREE")

    def test_analysis_queue_view_handles_missing_attempts(self):
        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=101,
            market="moneyline",
            pick="home",
            selection_text="Yankees ML",
            context_hash="testhash123",
            requested_by=self.user,
        )
        ModelAnalysisAttempt.objects.create(
            snapshot=snapshot,
            provider="gemini",
            status="pending",
        )
        response = self.client.get(reverse("analysis_queue"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Yankees ML")
        self.assertNotIn("correlation_data", response.context)

    def test_analysis_queue_results_admin_only_view(self):
        # Non-admin user should be redirected back to analysis_queue
        self.user.is_staff = False
        self.user.is_superuser = False
        self.user.save()
        if hasattr(self.user, "profile"):
            self.user.profile.role = "PAID"
            self.user.profile.save()
        resp_non_admin = self.client.get(reverse("analysis_queue_results"))
        self.assertEqual(resp_non_admin.status_code, 302)
        self.assertIn(reverse("analysis_queue"), resp_non_admin.url)

        # Admin user can access the separate results view with correlation_data
        self.user.is_staff = True
        self.user.save()
        resp_admin = self.client.get(reverse("analysis_queue_results") + "?days=14")
        self.assertEqual(resp_admin.status_code, 200)
        self.assertIn("correlation_data", resp_admin.context)
        self.assertEqual(resp_admin.context["selected_days"], "14")

    def test_build_analysis_queue_model_correlation(self):
        from .analysis import build_analysis_queue_model_correlation
        corr_res = build_analysis_queue_model_correlation(days=14)
        self.assertIn("model_rows", corr_res)
        self.assertIn("tier_headers", corr_res)
        self.assertIn("total_graded", corr_res)
        self.assertEqual(corr_res["days"], 14)
        self.assertTrue(any(th["key"] == "ge_78" for th in corr_res["tier_headers"]))
        self.assertTrue(any(th["key"] == "ge_90" for th in corr_res["tier_headers"]))
        self.assertTrue(any(th["key"] == "85_90" for th in corr_res["tier_headers"]))
        self.assertTrue(any(th["key"] == "80_85" for th in corr_res["tier_headers"]))
        self.assertTrue(any(th["key"] == "75_80" for th in corr_res["tier_headers"]))

        corr_all = build_analysis_queue_model_correlation(days=None)
        self.assertEqual(corr_all["days_label"], "All Time")

    @patch("sports.views.queue_all_providers")
    @patch("sports.views.create_snapshot")
    def test_run_all_analysis_creates_new_snapshot(self, mock_create_snapshot, mock_queue_all):
        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=1,
            market="spread",
            pick="home",
            selection_text="Home Spread",
            context_hash="hash1",
            raw_data={"game": {"away_team": "Away", "home_team": "Home"}},
            requested_by=self.user,
        )
        new_snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=1,
            market="spread",
            pick="home",
            selection_text="Home Spread",
            context_hash="hash2",
            raw_data={"game": {"away_team": "Away", "home_team": "Home"}},
            requested_by=self.user,
        )
        mock_create_snapshot.return_value = new_snapshot
        mock_queue_all.return_value = [10, 11, 12]

        url = reverse("run_all_analysis", args=[snapshot.id])
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("ok"))
        self.assertIn("redirect_url", data)
        self.assertEqual(data.get("new_snapshot_id"), str(new_snapshot.id))
        mock_create_snapshot.assert_called_once_with(1, "spread", "home", requested_by=self.user)
        mock_queue_all.assert_called_once_with(new_snapshot, self.user)

    def test_post_analysis_to_slack_requires_summary(self):
        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=1,
            market="spread",
            pick="home",
            selection_text="Home Spread",
            context_hash="hash_no_sum",
            ai_summary="",
            requested_by=self.user,
        )
        url = reverse("post_analysis_to_slack", args=[snapshot.id])
        response = self.client.post(url, data=json.dumps({"comments": "Test"}), content_type="application/json")
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertFalse(data.get("ok"))
        self.assertIn("AI summary", data.get("error"))

    @patch("sports.views.post_manual_analysis_to_slack")
    def test_post_analysis_to_slack_success(self, mock_post_slack):
        mock_post_slack.return_value = {"ok": True, "channel": "betsy"}
        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=1,
            market="spread",
            pick="home",
            selection_text="Take Home Spread against Away",
            context_hash="hash_sum",
            ai_summary="• High confidence play.",
            requested_by=self.user,
        )
        url = reverse("post_analysis_to_slack", args=[snapshot.id])
        response = self.client.post(
            url,
            data=json.dumps({"comments": "Great line movement", "channel": "betsy-knn"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("ok"))
        mock_post_slack.assert_called_once()
        args, kwargs = mock_post_slack.call_args
        self.assertEqual(kwargs.get("comments"), "Great line movement")
        self.assertEqual(kwargs.get("channel"), "betsy-knn")

    @patch("sports.analysis.queue_all_providers")
    @patch("sports.analysis.create_snapshot")
    @patch("sports.analysis.latest_snapshot")
    def test_get_or_create_shared_snapshot_does_not_queue_models(self, mock_latest, mock_create, mock_queue):
        mock_latest.return_value = None
        fake_snapshot = SimpleNamespace(id="snap-123")
        mock_create.return_value = fake_snapshot

        snapshot, created = get_or_create_shared_snapshot(10, "spread", "home", requested_by=self.user)

        self.assertTrue(created)
        self.assertEqual(snapshot, fake_snapshot)
        mock_queue.assert_not_called()

    def test_free_user_access_shows_beta_marketing_page(self):
        free_user = User.objects.create_user(username="free_tester", password="password")
        self.assertEqual(free_user.profile.role, "FREE")
        self.client.force_login(free_user)

        # Visiting board renders the private beta marketing page
        res = self.client.get(reverse("board"))
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, "sports/beta_access.html")
        self.assertContains(res, "latest and greatest GPT models")
        for forbidden in ["OpenAI", "Gemini", "Claude", "Grok", "GPT-OSS"]:
            self.assertNotContains(res, forbidden)
        self.assertContains(res, "contact the administrator if you need access")
        self.assertContains(res, "Free / Beta Pending")

        # Visiting historical board also renders marketing page
        res_hist = self.client.get(reverse("board_historical"))
        self.assertEqual(res_hist.status_code, 200)
        self.assertTemplateUsed(res_hist, "sports/beta_access.html")

        # Visiting VSiN picks renders marketing page
        res_vsin = self.client.get(reverse("vsin_picks"))
        self.assertEqual(res_vsin.status_code, 200)
        self.assertTemplateUsed(res_vsin, "sports/beta_access.html")

        # Visiting Analysis Queue renders marketing page
        res_q = self.client.get(reverse("analysis_queue"))
        self.assertEqual(res_q.status_code, 200)
        self.assertTemplateUsed(res_q, "sports/beta_access.html")

        # Admin previewing free view also sees marketing page with exit preview pill
        admin_user = User.objects.create_user(username="joe_admin", password="password", is_superuser=True)
        self.client.force_login(admin_user)
        res_admin_preview = self.client.get(reverse("board") + "?preview=free")
        self.assertEqual(res_admin_preview.status_code, 200)
        self.assertTemplateUsed(res_admin_preview, "sports/beta_access.html")
        self.assertContains(res_admin_preview, "Exit Free Preview")

    def test_user_management_access_control(self):
        regular_user = User.objects.create_user(username="reg_user", password="password")
        admin_user = User.objects.create_user(username="adm_user", password="password", is_staff=True)

        self.client.force_login(regular_user)
        res_denied = self.client.get(reverse("user_management"))
        self.assertEqual(res_denied.status_code, 302)

        self.client.force_login(admin_user)
        res_ok = self.client.get(reverse("user_management"))
        self.assertEqual(res_ok.status_code, 200)
        self.assertContains(res_ok, "User Administration")

    def test_user_management_change_role_and_toggle_active(self):
        admin_user = User.objects.create_user(username="joe", password="password", is_superuser=True)
        target_user = User.objects.create_user(username="target_user", password="password")
        self.client.force_login(admin_user)

        response = self.client.post(reverse("user_management"), {
            "action": "change_role",
            "user_id": target_user.id,
            "role": "VIP",
        })
        self.assertEqual(response.status_code, 302)
        target_user.refresh_from_db()
        self.assertEqual(target_user.profile.role, "VIP")

        response = self.client.post(reverse("user_management"), {
            "action": "toggle_active",
            "user_id": target_user.id,
        })
        self.assertEqual(response.status_code, 302)
        target_user.refresh_from_db()
        self.assertFalse(target_user.is_active)

    def test_non_major_sports_default_min_sources_1(self):
        user = User.objects.create_user(username="test_sources_user", password="password")
        user.profile.role = "VIP"
        user.profile.save()
        self.client.force_login(user)

        # Major sport (MLB) without min_sources param defaults to 2+
        res_mlb = self.client.get(reverse("board") + "?sport=MLB")
        self.assertEqual(res_mlb.context["selected_min_sources"], 2)

        # Non-major sport (TEN) without min_sources param defaults to 1+
        res_ten = self.client.get(reverse("board") + "?sport=TEN")
        self.assertEqual(res_ten.context["selected_min_sources"], 1)

        # Non-major sport (SOC) without min_sources param defaults to 1+
        res_soc = self.client.get(reverse("board") + "?sport=SOC")
        self.assertEqual(res_soc.context["selected_min_sources"], 1)

    def test_board_historical_filtering(self):
        user = User.objects.create_user(username="historical_user", password="password")
        user.profile.role = "VIP"
        user.profile.save()
        self.client.force_login(user)

        res_active = self.client.get(reverse("board"))
        self.assertEqual(res_active.status_code, 200)
        self.assertFalse(res_active.context["is_historical"])

        res_hist = self.client.get(reverse("board_historical"))
        self.assertEqual(res_hist.status_code, 200)
        self.assertTrue(res_hist.context["is_historical"])
        self.assertGreaterEqual(len(res_hist.context["date_choices"]), 1)
        self.assertContains(res_hist, "Historical Board")

    def test_fetch_board_rows_is_historical_filter(self):
        from unittest.mock import patch, MagicMock
        from .board import fetch_board_rows

        mock_columns = ["id", "date", "sport", "away_team", "home_team", "rot", "dk_id",
                        "close", "close_ml", "close_t", "total", "wager_sum", "wager_sum_ml",
                        "raw_tix_sum", "tickets", "cash", "tickets_pg_ml", "cash_pg_ml",
                        "tickets_t", "cash_t", "tickets_dk", "cash_dk", "tickets_dk_ml",
                        "cash_dk_ml", "tickets_dk_t", "cash_dk_t", "tickets_circa", "cash_circa",
                        "tickets_circa_ml", "cash_circa_ml", "tickets_circa_t", "cash_circa_t",
                        "tickets_pk", "cash_pk", "tickets_pk_ml", "cash_pk_ml", "tickets_pk_t",
                        "cash_pk_t", "tickets_sbd", "cash_sbd", "tickets_sbd_ml", "cash_sbd_ml",
                        "tickets_sbd_t", "cash_sbd_t", "total_wagered_pk", "num_bets_pk",
                        "lm_spread_change_pk", "lm_total_change_pk", "lm_ml_change_pk",
                        "close_spread_pk", "close_total_pk", "close_ml_pk", "line_spread_dk",
                        "line_total_dk", "line_moneyline_dk", "is_final", "away_score",
                        "home_score", "cover", "cover_ml", "cover_t"]

        row_active = [None] * len(mock_columns)
        row_active[0] = 1
        row_active[mock_columns.index("is_final")] = False

        row_final = [None] * len(mock_columns)
        row_final[0] = 2
        row_final[mock_columns.index("is_final")] = True

        mock_cursor = MagicMock()
        mock_cursor.description = [(col,) for col in mock_columns]
        mock_cursor.fetchall.return_value = [row_active, row_final]

        with patch("django.db.connection.cursor", return_value=MagicMock(__enter__=MagicMock(return_value=mock_cursor))):
            active_rows = fetch_board_rows(is_historical=False)
            self.assertEqual(len(active_rows), 1)
            self.assertEqual(active_rows[0]["id"], 1)

            hist_rows = fetch_board_rows(is_historical=True)
            self.assertEqual(len(hist_rows), 1)
            self.assertEqual(hist_rows[0]["id"], 2)

    def test_forgot_password_and_reset_flow(self):
        from .models import PasswordResetCode
        self.client.logout()

        reset_user = User.objects.create_user(
            username="resetuser",
            email="resetuser@example.com",
            password="oldpassword123"
        )
        reset_user.profile.phone_number = "5551234567"
        reset_user.profile.save()

        # Request code via Email
        resp = self.client.post(reverse("forgot_password"), {
            "identifier": "resetuser@example.com",
            "delivery_method": "email"
        })
        self.assertEqual(resp.status_code, 302)

        code_obj = PasswordResetCode.objects.filter(user=reset_user).order_by("-created_at").first()
        self.assertIsNotNone(code_obj)
        self.assertEqual(code_obj.delivery_method, "email")
        self.assertTrue(code_obj.is_valid())

        # Submit code and new password
        reset_resp = self.client.post(reverse("reset_password"), {
            "code": code_obj.code,
            "new_password": "newpassword123",
            "confirm_password": "newpassword123"
        })
        self.assertEqual(reset_resp.status_code, 302)

        # Verify password updated
        reset_user.refresh_from_db()
        self.assertTrue(reset_user.check_password("newpassword123"))

        # Request code via SMS Text with Verizon carrier
        sms_resp = self.client.post(reverse("forgot_password"), {
            "identifier": "5551234567",
            "delivery_method": "sms",
            "carrier": "verizon"
        })
        self.assertEqual(sms_resp.status_code, 302)
        code_sms = PasswordResetCode.objects.filter(user=reset_user, delivery_method="sms").order_by("-created_at").first()
        self.assertIsNotNone(code_sms)
        self.assertEqual(code_sms.carrier, "verizon")

    def test_user_management_edit_contact_details(self):
        admin_usr = User.objects.create_superuser(username="adminusr", email="admin@example.com", password="pw")
        target_usr = User.objects.create_user(username="targetusr", email="old@example.com", password="pw")

        self.client.force_login(admin_usr)

        resp = self.client.post(reverse("user_management"), {
            "action": "update_details",
            "user_id": target_usr.id,
            "email": "new@example.com",
            "phone_number": "5559998888",
            "phone_carrier": "tmobile"
        })
        self.assertEqual(resp.status_code, 302)

        target_usr.refresh_from_db()
        self.assertEqual(target_usr.email, "new@example.com")
        self.assertEqual(target_usr.profile.phone_number, "5559998888")
        self.assertEqual(target_usr.profile.phone_carrier, "tmobile")

    def test_historical_board_days_lookback_and_pagination(self):
        url = reverse("board_historical")
        response_default = self.client.get(url)
        self.assertEqual(response_default.status_code, 200)
        self.assertEqual(response_default.context["selected_days"], "today_yesterday")
        days_keys = [c[0] for c in response_default.context["days_choices"]]
        self.assertNotIn("today", days_keys)
        self.assertIn("today_yesterday", days_keys)
        self.assertIn("14", days_keys)

        response = self.client.get(url, {"days": "3", "page": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_days"], "3")
        self.assertIsNotNone(response.context["pagination"])
        self.assertEqual(response.context["pagination"]["per_page"], 50)

        response7 = self.client.get(url, {"days": "7", "page": "1"})
        self.assertEqual(response7.status_code, 200)
        self.assertEqual(response7.context["selected_days"], "7")

        response10 = self.client.get(url, {"days": "10", "page": "1"})
        self.assertEqual(response10.status_code, 200)
        self.assertEqual(response10.context["selected_days"], "10")

    def test_check_starting_soon_alerts_script(self):
        script_path = os.path.join(settings.BASE_DIR, "..", "check_starting_soon_alerts.py")
        self.assertTrue(os.path.isfile(script_path))

        res = subprocess.run([sys.executable, script_path, "--dry-run"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        self.assertTrue("Evaluating" in res.stdout or "No upcoming" in res.stdout)

    def test_is_three_models_summary_complete(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from check_starting_soon_alerts import is_three_models_summary_complete, get_seconds_to_start
        from sports.models import GameAnalysisSnapshot, ModelAnalysisAttempt

        # None snapshot returns False
        self.assertFalse(is_three_models_summary_complete(None))

        # Snapshot with no attempts returns False
        snap = GameAnalysisSnapshot.objects.create(
            sports_data_id=999901,
            market="spread",
            pick="home",
        )
        self.assertFalse(is_three_models_summary_complete(snap))

        # Snapshot with running main models returns False
        att_openai = ModelAnalysisAttempt.objects.create(
            snapshot=snap,
            provider="openai",
            status=ModelAnalysisAttempt.STATUS_RUNNING,
        )
        self.assertFalse(is_three_models_summary_complete(snap))

        # Snapshot with completed attempts but ongoing placeholder summary returns False
        att_openai.status = ModelAnalysisAttempt.STATUS_COMPLETE
        att_openai.score = 8.0
        att_openai.analysis_text = "Solid pick"
        att_openai.save()

        att_gemini = ModelAnalysisAttempt.objects.create(
            snapshot=snap,
            provider="gemini",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=8.2,
            analysis_text="Agree with home side",
        )
        att_gpt = ModelAnalysisAttempt.objects.create(
            snapshot=snap,
            provider="gpt_oss",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=7.8,
            analysis_text="Positive expected value",
        )

        snap.ai_summary = "• Analysis is currently ongoing. Click the link below to wait for it if you want."
        snap.save()
        self.assertFalse(is_three_models_summary_complete(snap))
        self.assertFalse(is_three_models_summary_complete(snap, summary_text=snap.ai_summary))

        # Snapshot with empty summary returns False
        snap.ai_summary = ""
        snap.save()
        self.assertFalse(is_three_models_summary_complete(snap))

        # Snapshot with completed 3 main models and valid bullet-point summary returns True
        valid_summary = (
            "• Home side has strong starting pitching edge in late-season form.\n"
            "• Road bullpen is depleted following extra-inning game yesterday.\n"
            "• Line value supported across multiple books."
        )
        snap.ai_summary = valid_summary
        snap.save()
        self.assertTrue(is_three_models_summary_complete(snap))
        self.assertTrue(is_three_models_summary_complete(snap, summary_text=valid_summary))

        # If a secondary model (Claude) is still running, 3 main models summary is still True!
        ModelAnalysisAttempt.objects.create(
            snapshot=snap,
            provider="claude",
            status=ModelAnalysisAttempt.STATUS_RUNNING,
        )
        self.assertTrue(is_three_models_summary_complete(snap))

    def test_get_seconds_to_start(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from check_starting_soon_alerts import get_seconds_to_start
        from django.utils import timezone
        import datetime

        now = timezone.now()
        in_10m = now + datetime.timedelta(minutes=10)
        secs = get_seconds_to_start(in_10m, now)
        self.assertAlmostEqual(secs, 600.0, delta=2.0)

        # Safe fallback for None or invalid values
        self.assertEqual(get_seconds_to_start(None), 0.0)
        self.assertEqual(get_seconds_to_start("not-a-date"), 0.0)

    def test_team_total_alert_block_kit_parsing_and_actions(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from post_slack import parse_alert_line, build_alert_blocks

        msg = (
            "30 MIN WARNING: Soon MLB Take New York Yankees OVER Team Total "
            "rotation number: 901 threshold: TT Gap/Source: 38.5% (>35.0%) "
            "matchup: New York Yankees vs Boston Red Sox volume: $45,000 "
            "pk_move: -1.5 -> -2.0 avg_cash_side: 68% avg_tickets_side: 32% "
            "avg_cash_total: 75% avg_tickets_total: 25% ai_score: 8.2/10 "
            "url: https://gpt-bet.com/betsy/analysis/test-uuid"
        )
        parsed = parse_alert_line(msg)
        self.assertEqual(parsed["instruction"], "Take New York Yankees OVER Team Total")
        self.assertEqual(parsed["matchup"], "New York Yankees vs Boston Red Sox")
        self.assertEqual(parsed["rotation"], "901")
        self.assertEqual(parsed["avg_cash_side"], "68%")
        self.assertEqual(parsed["avg_tickets_side"], "32%")
        self.assertEqual(parsed["avg_cash_total"], "75%")
        self.assertEqual(parsed["avg_tickets_total"], "25%")
        self.assertEqual(parsed["ai_score"], "8.2/10")
        self.assertEqual(parsed["url"], "https://gpt-bet.com/betsy/analysis/test-uuid")

        blocks = build_alert_blocks(msg)
        self.assertTrue(len(blocks) >= 2)
        # Standard alerts do not have a header block; first block is the main section card
        section = blocks[0]
        self.assertEqual(section["type"], "section")
        self.assertIn("TAKE *NEW YORK YANKEES OVER TEAM TOTAL*", section["text"]["text"].upper())
        self.assertIn("*Matchup:* New York Yankees @ Boston Red Sox", section["text"]["text"])
        self.assertIn("Time: Soon", section["text"]["text"])

        # Check metric lines are bolded and present in section text
        card_text = section["text"]["text"]
        self.assertIn("*Threshold:* TT Gap/Source: 38.5% (&gt;35.0%)", card_text)
        self.assertIn("*Volume:* $45,000", card_text)
        self.assertIn("*Side Splits (on the away side):* Cash: 68% | Tickets: 32%", card_text)
        self.assertIn("*Total Splits (on the OVER):* Cash: 75% | Tickets: 25%", card_text)

        # Check Decision Tree alert header presence and clickable glossary link
        dt_msg = "🌳 DECISION TREE ALERT!: Soon MLB Take NYY against BOS threshold: Leaf 19"
        dt_blocks = build_alert_blocks(dt_msg)
        self.assertEqual(dt_blocks[0]["type"], "header")
        self.assertIn("Decision Tree", dt_blocks[0]["text"]["text"])
        self.assertIn("<https://gpt-bet.com/betsy/decision-tree/glossary#decision-trees|Decision Tree (Leaf 19)>", dt_blocks[1]["text"]["text"])

        # Check Average AI & Analysis block
        analysis_blocks = [b for b in blocks if b.get("type") == "section" and "Average AI & Analysis" in b.get("text", {}).get("text", "")]
        self.assertTrue(len(analysis_blocks) >= 1)
        self.assertIn("8.2/10", analysis_blocks[0]["text"]["text"])

        # Check action buttons (Run all models and Betsy's Picks should be removed; View analysis and Open on Bovada should be present)
        action_block = next((b for b in blocks if b["type"] == "actions"), None)
        self.assertIsNotNone(action_block)
        btn_texts = [e["text"]["text"] for e in action_block["elements"]]
        self.assertNotIn("Run all models", btn_texts)
        self.assertNotIn("🎯 Betsy's Picks", btn_texts)
        self.assertTrue(any("View Analysis" in t for t in btn_texts))
        self.assertTrue(any("Open on Bovada" in t for t in btn_texts))
        # Without betsy-knn channel, clone button should not be present
        self.assertFalse(any("Post to #" in t for t in btn_texts))

        bovada_btn = next((e for e in action_block["elements"] if "Open on Bovada" in e["text"]["text"]), None)
        self.assertIsNotNone(bovada_btn)
        self.assertEqual(bovada_btn["url"], "https://www.bovada.lv/sports/baseball/mlb")

        # When channel is betsy-knn, clone button SHOULD be present
        knn_blocks = build_alert_blocks(msg, channel_name="betsy-knn")
        knn_action_block = next((b for b in knn_blocks if b["type"] == "actions"), None)
        self.assertIsNotNone(knn_action_block)
        knn_btn_texts = [e["text"]["text"] for e in knn_action_block["elements"]]
        self.assertTrue(any("Post to #mlb" in t for t in knn_btn_texts))

    def test_soccer_ml_alert_block_kit_and_ongoing_status(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from post_slack import parse_alert_line, build_alert_blocks, CHANNEL_ID_MAP

        # Test channel resolution without double-hash
        for chan in ("#world-cup", "world-cup", "#worldcup", "worldcup", "soccer"):
            clean_chan = chan.lstrip("#")
            resolved = CHANNEL_ID_MAP.get(clean_chan)
            self.assertEqual(resolved, "C04CE1FSSHE")

        # Test Soccer Alert with ongoing analysis status
        msg = (
            "⚽ SOCCER ML ALERT!: 8:00 PM SOC Take Nicaragua (+440) ML against "
            "threshold: Soccer ML Gap: 46 (>=25, 1 source) "
            "matchup: Nicaragua @ Dominican Republic avg_cash: 60% avg_tickets: 14% "
            "ai_summary: • Analysis is currently ongoing. Click the link below to wait for it if you want. "
            "url: https://gpt-bet.com/betsy/analysis/30aa3ab8-6252-429c-b57e-7101209d65cf"
        )
        parsed = parse_alert_line(msg)
        self.assertEqual(parsed["sport"], "SOC")
        self.assertEqual(parsed["gametime"], "8:00 PM")
        self.assertEqual(parsed["matchup"], "Nicaragua @ Dominican Republic")
        self.assertEqual(parsed["avg_cash"], "60%")
        self.assertEqual(parsed["avg_tickets"], "14%")
        self.assertIn("Analysis is currently ongoing", parsed["ai_summary"])
        self.assertEqual(parsed["url"], "https://gpt-bet.com/betsy/analysis/30aa3ab8-6252-429c-b57e-7101209d65cf")

        blocks = build_alert_blocks(msg, channel_name="world-cup")
        self.assertGreaterEqual(len(blocks), 3)

        # Header block check
        self.assertEqual(blocks[0]["type"], "header")
        self.assertEqual(blocks[0]["text"]["text"], "⚽ Soccer ML Alert")

        # Card section: ensure dangling 'against' is removed
        card_text = blocks[1]["text"]["text"]
        self.assertIn("Take *Nicaragua (+440) ML*", card_text)
        self.assertNotIn("Take *Nicaragua (+440) ML* against", card_text)
        self.assertIn("*Matchup:* Nicaragua @ Dominican Republic", card_text)

        # Analysis section
        analysis_sec = next((b for b in blocks if "Analysis is currently ongoing" in b.get("text", {}).get("text", "")), None)
        self.assertIsNotNone(analysis_sec)

        # Actions block
        act_block = next((b for b in blocks if b.get("type") == "actions"), None)
        self.assertIsNotNone(act_block)
        view_btn = next((e for e in act_block["elements"] if "View Analysis" in e["text"]["text"]), None)
        self.assertIsNotNone(view_btn)
        self.assertEqual(view_btn["url"], "https://gpt-bet.com/betsy/analysis/30aa3ab8-6252-429c-b57e-7101209d65cf")

    def test_soccer_spread_alert_block_kit(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from post_slack import parse_alert_line, build_alert_blocks

        msg = (
            "⚽ SOCCER SPREAD ALERT!: 2:45 PM SOC Take Spain (-2 Goals) against Croatia "
            "threshold: Soccer Spread Gap: 31 (>=25, 1 source) "
            "matchup: Croatia @ Spain avg_cash: 98% avg_tickets: 67% "
            "ai_summary: • Spain holds dominant possession and tactical edge.\n"
            "url: https://gpt-bet.com/betsy/analysis/soc-spread-test"
        )
        parsed = parse_alert_line(msg)
        self.assertEqual(parsed["sport"], "SOC")
        self.assertEqual(parsed["gametime"], "2:45 PM")
        self.assertEqual(parsed["matchup"], "Croatia @ Spain")
        self.assertEqual(parsed["avg_cash"], "98%")
        self.assertEqual(parsed["avg_tickets"], "67%")
        self.assertEqual(parsed["url"], "https://gpt-bet.com/betsy/analysis/soc-spread-test")

        blocks = build_alert_blocks(msg, channel_name="world-cup")
        self.assertGreaterEqual(len(blocks), 2)
        self.assertEqual(blocks[0]["type"], "header")
        self.assertEqual(blocks[0]["text"]["text"], "⚽ Soccer Spread Alert")
        card_text = blocks[1]["text"]["text"]
        self.assertIn("Spain", card_text)
        self.assertIn("-2 Goals", card_text)

    def test_soccer_total_alert_block_kit(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from post_slack import parse_alert_line, build_alert_blocks

        msg = (
            "⚽ SOCCER TOTAL ALERT!: 2:45 PM SOC Take OVER 3 Goals in Turkey vs Italy "
            "threshold: Soccer Total Gap: 33 (>=25, 1 source) "
            "matchup: Italy @ Turkey avg_cash: 100% avg_tickets: 67% "
            "ai_summary: • Strong offensive indicators indicate high tempo.\n"
            "url: https://gpt-bet.com/betsy/analysis/soc-total-test"
        )
        parsed = parse_alert_line(msg)
        self.assertEqual(parsed["sport"], "SOC")
        self.assertEqual(parsed["gametime"], "2:45 PM")
        self.assertEqual(parsed["matchup"], "Italy @ Turkey")
        self.assertEqual(parsed["avg_cash"], "100%")
        self.assertEqual(parsed["avg_tickets"], "67%")

        blocks = build_alert_blocks(msg, channel_name="world-cup")
        self.assertGreaterEqual(len(blocks), 2)
        self.assertEqual(blocks[0]["type"], "header")
        self.assertEqual(blocks[0]["text"]["text"], "⚽ Soccer Total Alert")
        card_text = blocks[1]["text"]["text"]
        self.assertIn("OVER 3 GOALS", card_text)

    def test_health_decision_tree_alert_block_kit(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from post_slack import parse_alert_line, build_alert_blocks

        msg = (
            "🌳 🏥 HEALTH DECISION TREE ALERT!: 8:20 PM NFL Take Broncos (+1.5 Points) against  "
            "threshold: <https://gpt-bet.com/betsy/decision-tree/glossary#decision-trees|🏈 🏥 Health Underdog (84% Win)> "
            "matchup: Rams @ Broncos volume: $3,746,407 avg_cash: 41% avg_tickets: 59% ai_score: 6.4/10 "
            "ai_summary: • Denver holds significant physical and situational advantages at Mile High.\n"
            "• Sean Payton faces longtime rival Sean McVay with peak schematic motivation. "
            "url: https://gpt-bet.com/betsy/analysis/1f3bd9cc-18de-441b-aeed-05ea2d97ffd3 "
            "vsin: Arthur DiCesare: Broncos (+2.5) (-110) | Zachary Cohen: Money Line - Broncos (+127) [ 1.5 units ]"
        )
        parsed = parse_alert_line(msg)
        self.assertEqual(parsed["sport"], "NFL")
        self.assertEqual(parsed["gametime"], "8:20 PM")
        self.assertEqual(parsed["instruction"], "Take Broncos (+1.5 Points) against")
        self.assertEqual(parsed["matchup"], "Rams @ Broncos")
        self.assertEqual(parsed["volume"], "$3,746,407")
        self.assertEqual(parsed["avg_cash"], "41%")
        self.assertEqual(parsed["avg_tickets"], "59%")
        self.assertEqual(parsed["ai_score"], "6.4/10")
        self.assertIn("Denver holds significant physical", parsed["ai_summary"])
        self.assertEqual(parsed["url"], "https://gpt-bet.com/betsy/analysis/1f3bd9cc-18de-441b-aeed-05ea2d97ffd3")

        blocks = build_alert_blocks(msg, channel_name="betsy-knn")
        self.assertEqual(len(blocks), 5)

        # Header block
        self.assertEqual(blocks[0]["type"], "header")
        self.assertEqual(blocks[0]["text"]["text"], "🌳 🏥 Health Decision Tree Alert")

        # Card section
        card_text = blocks[1]["text"]["text"]
        self.assertIn("Take *Broncos (+1.5 Points)*", card_text)
        self.assertNotIn("Take *Broncos (+1.5 Points)* against", card_text)
        self.assertIn("*Matchup:* Rams @ Broncos", card_text)
        self.assertIn("Time: 8:20 PM", card_text)
        self.assertIn("*Threshold:* <https://gpt-bet.com/betsy/decision-tree/glossary#decision-trees|🏈 🏥 Health Underdog (84% Win)>", card_text)

        # Analysis section
        analysis_text = blocks[2]["text"]["text"]
        self.assertIn("*Average AI & Analysis:* 6.4/10", analysis_text)
        self.assertIn("Denver holds significant physical", analysis_text)

        # VSiN section
        vsin_text = blocks[3]["text"]["text"]
        self.assertIn("*⚡ VSiN Picks:*", vsin_text)
        self.assertIn("Arthur DiCesare", vsin_text)

        # Actions block: check clone to sport button for betsy-knn
        act_block = blocks[4]
        self.assertEqual(act_block["type"], "actions")
        clone_btn = next((e for e in act_block["elements"] if "Post to #nfl" in e["text"]["text"]), None)
        self.assertIsNotNone(clone_btn)

    def test_playerprops_decision_tree_alert_block_kit(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from post_slack import parse_alert_line, build_alert_blocks

        msg = (
            "🌳 🎯 DECISION TREE ALERT!: 3:00 PM NBA Take OVER 220 Points in  "
            "threshold: <https://gpt-bet.com/betsy/decision-tree/glossary#playerprops-decision-tree|🌳 🎯 NBA PP+PK Total (71% Win, +36% ROI)> "
            "matchup: Celtics @ Pistons volume: $3,198,259 avg_cash: 65% avg_tickets: 65% ai_score: 6.1/10 super_ai_score: 3.4/10 "
            "ai_summary: • Model Consensus: 6.1/10 (OpenAI: 6.8, Gemini: 5.7, Grok: 6.0, Kimi: 6.0, GPT-OSS: 6.0)"
        )
        parsed = parse_alert_line(msg)
        self.assertEqual(parsed["sport"], "NBA")
        self.assertEqual(parsed["gametime"], "3:00 PM")
        self.assertEqual(parsed["instruction"], "Take OVER 220 Points in")
        self.assertEqual(parsed["matchup"], "Celtics @ Pistons")
        self.assertEqual(parsed["volume"], "$3,198,259")
        self.assertEqual(parsed["avg_cash"], "65%")
        self.assertEqual(parsed["avg_tickets"], "65%")
        self.assertEqual(parsed["ai_score"], "6.1/10")
        self.assertEqual(parsed["super_ai_score"], "3.4/10")

        blocks = build_alert_blocks(msg, channel_name="betsy-knn")
        self.assertEqual(len(blocks), 4)

        # Header block
        self.assertEqual(blocks[0]["type"], "header")
        self.assertEqual(blocks[0]["text"]["text"], "🌳 🎯 Decision Tree Alert")

        # Card section
        card_text = blocks[1]["text"]["text"]
        self.assertIn("Take *OVER 220 POINTS*", card_text)
        self.assertNotIn("Take *OVER 220 POINTS* in", card_text)
        self.assertIn("*Matchup:* Celtics @ Pistons", card_text)
        self.assertIn("Time: 3:00 PM", card_text)
        self.assertIn("*Threshold:* <https://gpt-bet.com/betsy/decision-tree/glossary#playerprops-decision-tree|🌳 🎯 NBA PP+PK Total (71% Win, +36% ROI)>", card_text)
        self.assertIn("*Volume:* $3,198,259", card_text)
        self.assertIn("*Avg Splits (on the OVER):* Cash: 65% | Tickets: 65%", card_text)

        # Analysis section
        analysis_text = blocks[2]["text"]["text"]
        self.assertIn("*Average AI & Analysis:* 6.1/10 | *Super Grok/Fable:* 3.4/10", analysis_text)
        self.assertIn("Model Consensus: 6.1/10", analysis_text)

        # Actions block: check clone to sport button for betsy-knn
        act_block = blocks[3]
        self.assertEqual(act_block["type"], "actions")
        clone_btn = next((e for e in act_block["elements"] if "Post to #nba" in e["text"]["text"]), None)
        self.assertIsNotNone(clone_btn)

    def test_long_health_alert_clone_button_value_within_slack_limit(self):
        """Long H10 alerts (multi-badge threshold + AI summary + many VSiN picks) must not exceed
        Slack's 2000-char button value limit, which caused invalid_blocks -> raw text fallback."""
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from post_slack import build_alert_blocks, parse_alert_line, SLACK_BUTTON_VALUE_MAX

        badge = "<https://gpt-bet.com/betsy/decision-tree/glossary#decision-trees|{}>"
        threshold = " • ".join(badge.format(b) for b in (
            "🌳 🏥 10+ Health Gap (79% Win)", "🌳 🍃 Public Fade (89% Win)", "🏈 🏥 Health Steam Fav (64% Win)",
        ))
        summary = "\n".join(f"• Bullet {i} " + ("detailed handicapping reasoning " * 8) for i in range(4))
        vsin = " | ".join(f"Expert {i}: Player {i} (Colts) OVER {i}.5 [ Receiving Yards ] (-110)" for i in range(20))
        msg = (
            "🌳 🏥 10+ HEALTH GAP ALERT!: 9:30 AM NFL Take Colts (-5.5 Points) against rotation number: 451 "
            f"threshold: {threshold} matchup: Colts @ Commanders avg_cash: 73% avg_tickets: 51% ai_score: 5.9/10 "
            f"ai_summary: {summary} url: https://gpt-bet.com/betsy/analysis/9514950c-2b51-44d7-a0cc-f866af44b867 "
            f"vsin: {vsin}"
        )
        parsed = parse_alert_line(msg)
        self.assertEqual(parsed["gametime"], "9:30 AM")
        self.assertEqual(parsed["sport"], "NFL")
        self.assertEqual(parsed["instruction"], "Take Colts (-5.5 Points) against")
        self.assertEqual(parsed["matchup"], "Colts @ Commanders")
        blocks = build_alert_blocks(msg, channel_name="betsy-knn")
        self.assertEqual(blocks[0]["text"]["text"], "🌳 🏥 10+ Health Gap Alert")
        self.assertIn("10+ Health Gap", blocks[1]["text"]["text"])
        for block in blocks:
            for el in block.get("elements", []) if block.get("type") == "actions" else []:
                self.assertLessEqual(len(el.get("value", "")), SLACK_BUTTON_VALUE_MAX)
        act_block = blocks[-1]
        clone_btn = next(e for e in act_block["elements"] if "Post to #nfl" in e["text"]["text"])
        val = json.loads(clone_btn["value"])
        self.assertEqual(val["target_channel"], "nfl")
        self.assertTrue(val.get("from_message"))
        self.assertNotIn("line", val)

    def test_health_decision_tree_bypasses_ai_gate(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from check_starting_soon_alerts import health_bypass_decision, sport_channel_for

        markets = {"spread": {"combined_gap": -84.5}, "moneyline": {"combined_gap": -44.6}}
        h10 = {"type": "decision_tree", "is_health": True, "leaf_id": "H10", "market_key": "spread", "pick_key": "home"}
        steam = {"type": "decision_tree", "is_health": True, "leaf_id": "SteamFav", "market_key": "spread", "pick_key": "away"}
        steam_wrong = dict(steam, pick_key="home")
        fade = {"type": "decision_tree", "is_health": False, "leaf_id": "public_fade", "market_key": "spread", "pick_key": "away"}

        # H10 always qualifies, even against the gap
        self.assertTrue(health_bypass_decision([h10], markets)[0])
        # Other health leaves need the pick on the same side as the average gap
        self.assertTrue(health_bypass_decision([fade, steam], markets)[0])
        self.assertFalse(health_bypass_decision([steam_wrong], markets)[0])
        self.assertFalse(health_bypass_decision([steam], {})[0])
        # Non-health groups never bypass
        self.assertEqual(health_bypass_decision([fade], markets), (False, ""))
        self.assertEqual(sport_channel_for("NFL"), "nfl")
        self.assertEqual(sport_channel_for("NBA"), "nba")
        self.assertEqual(sport_channel_for("WNBA"), "wnba")

    def test_alert_card_formatting_and_vsin_grouping(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from post_slack import parse_alert_line, build_alert_blocks, format_vsin_picks_alert

        cfb_msg = (
            "30 MIN WARNING: 12:00 PM CFB Take UNDER 46.5 Points in "
            "threshold: >17.5 Gap/Source (Combined Total Gap: 35.0, 2 sources) "
            "matchup: in North Carolina vs TCU "
            "volume: $45,000 "
            "avg_cash: 65% "
            "avg_tickets: 40% "
            "vsin: Paul Stone: TCU (-8) (-108) | Colby Dant: North Carolina (+8.5) (-110) | "
            "Ryan McIntyre: North Carolina (+8.5) (-110) | Jensen Lewis: UNDER (47.5) (-125) [ 1.5 units ] | "
            "Ian Cameron: UNDER (47.5) (-125) | Zak Bigelow: UNDER (49.5) (-112)"
        )
        parsed = parse_alert_line(cfb_msg)
        self.assertEqual(parsed["instruction"], "Take UNDER 46.5 Points in")
        self.assertEqual(parsed["matchup"], "North Carolina vs TCU")

        blocks = build_alert_blocks(cfb_msg)
        card_text = blocks[0]["text"]["text"]
        lines = card_text.splitlines()

        # Line 1 has 'in' only after the Take play
        self.assertTrue(lines[0].startswith("Take *UNDER 46.5 POINTS* in"))
        # Line 2 has clean Matchup with NO 'in'
        self.assertEqual(lines[1], "*Matchup:* North Carolina @ TCU")
        self.assertEqual(lines[2], "Time: 12:00 PM")
        # Separate bolded metric lines
        self.assertIn("*Threshold:* &gt;17.5 Gap/Source (Combined Total Gap: 35.0, 2 sources)", lines)
        self.assertIn("*Volume:* $45,000", lines)
        self.assertIn("*Avg Splits (on the OVER):* Cash: 65% | Tickets: 40%", lines)

        # Check VSiN block duplicate grouping
        vsin_block = next((b for b in blocks if "VSiN Picks" in b.get("text", {}).get("text", "")), None)
        self.assertIsNotNone(vsin_block)
        vsin_text = vsin_block["text"]["text"]
        self.assertIn("• *2 Experts:* *North Carolina (+8.5) (-110)*", vsin_text)
        self.assertIn("• *2 Experts:* *UNDER (47.5) (-125) [ 1.5 units ]*", vsin_text)
        self.assertIn("• *Paul Stone:* TCU (-8) (-108)", vsin_text)

        nba_pre_msg = (
            "🌳 🏀 NBA PRESEASON ALERT!: 10:30 PM NBA Take Lakers (-2.5 Points) against  "
            "threshold: <https://gpt-bet.com/betsy/decision-tree/glossary#nba-preseason-decision-tree|🌳 🏀 Preseason Gap+LM (23-10)> "
            "matchup: Nuggets @ Lakers volume: $77,411 avg_cash: 48% avg_tickets: 68% "
            "ai_score: 7.0/10 super_ai_score: 6.0/10 "
            "ai_summary: • Dress rehearsal for starters.\n• Bench depth advantage. "
            "url: https://gpt-bet.com/betsy/analysis/242e6fc8-e630-427a-9ebd-b2b8abe482ab"
        )
        nba_parsed = parse_alert_line(nba_pre_msg)
        self.assertEqual(nba_parsed["sport"], "NBA")
        self.assertEqual(nba_parsed["gametime"], "10:30 PM")
        self.assertEqual(nba_parsed["instruction"], "Take Lakers (-2.5 Points) against")
        self.assertEqual(nba_parsed["matchup"], "Nuggets @ Lakers")
        nba_blocks = build_alert_blocks(nba_pre_msg, channel_name="betsy-knn")
        self.assertEqual(nba_blocks[0]["type"], "header")
        self.assertEqual(nba_blocks[0]["text"]["text"], "🌳 🏀 NBA Preseason Alert")
        self.assertIn("Take *Lakers (-2.5 Points)*", nba_blocks[1]["text"]["text"])
        self.assertIn("• *Zak Bigelow:* UNDER (49.5) (-112)", vsin_text)

    def test_cfb_team_matching_and_vsin_disagreement(self):
        from .board import (
            normalize_board_row,
            team_matches_text,
            categorize_vsin_pick,
            apply_vsin_consensus,
            attach_consensus,
        )

        away = "NC State Wolfpack"
        home = "Virginia Cavaliers"

        # Check team matching for NC State and Virginia
        self.assertTrue(team_matches_text(away, "NC State (+4) (-115)"))
        self.assertTrue(team_matches_text(away, "NC State (+5.5) (-106)"))
        self.assertTrue(team_matches_text(home, "Virginia (-4) (-108)"))
        self.assertFalse(team_matches_text(away, "Virginia (-4) (-108)"))
        self.assertFalse(team_matches_text(home, "NC State (+4) (-115)"))

        # Categorization
        mkey_nc, side_nc = categorize_vsin_pick("NC State (+4) (-115)", away, home)
        self.assertEqual(mkey_nc, "spread")
        self.assertEqual(side_nc, "away")

        mkey_va, side_va = categorize_vsin_pick("Virginia (-4) (-108)", away, home)
        self.assertEqual(mkey_va, "spread")
        self.assertEqual(side_va, "home")

        # Mixed picks should trigger disagreement, NOT consensus on Virginia
        now = timezone.now()
        row = normalize_board_row({
            "id": 9991,
            "date": now + timedelta(hours=1),
            "sport": "CFB",
            "away_team": away,
            "home_team": home,
            "is_final": False,
        })
        row["vsin_picks"] = [
            {"expert": "Chris Fallica", "text": "Virginia (-4) (-108)", "is_prop": False, "score": None},
            {"expert": "Colby Dant", "text": "NC State (+4) (-115)", "is_prop": False, "score": None},
            {"expert": "Ryan McIntyre", "text": "NC State (+4) (-115)", "is_prop": False, "score": None},
        ]

        apply_vsin_consensus([row])
        attach_consensus([row], {}, {})

        spread_m = next((m for m in row["markets"] if m["key"] == "spread"), None)
        self.assertIsNotNone(spread_m)
        self.assertTrue(spread_m.get("vsin_disagreement"))
        self.assertIsNone(spread_m.get("vsin_consensus_side"))
        self.assertIsNone(spread_m.get("vsin_consensus"))

        for opt in spread_m.get("pick_options", []):
            self.assertFalse(opt.get("is_vsin_consensus"))
            self.assertNotEqual(opt.get("icon_type"), "vsin")

    def test_is_actionable_game_criteria(self):
        from .board import is_actionable_game, normalize_board_row

        now = timezone.now()
        # Qualifying row: non-final, starts in 10 mins, MLB, Pikkit data, $50k volume, Side gap > 25%
        row = normalize_board_row({
            "id": 101,
            "date": now + timedelta(minutes=10),
            "sport": "MLB",
            "away_team": "Yankees",
            "home_team": "Red Sox",
            "pk_id": "pk123",
            "total_wagered_pk": 50000,
            "wager_sum": 50000,
            "is_final": False,
            "tickets_dk": 40,
            "cash_dk": 70,  # gap = +30 (Home)
            "tickets_circa": 35,
            "cash_circa": 65,  # gap = +30 (Home)
        })
        self.assertTrue(is_actionable_game(row, window_minutes=30, now=now))

        # Fails if volume < 30k
        row_low_vol = normalize_board_row({
            "id": 102,
            "date": now + timedelta(minutes=10),
            "sport": "MLB",
            "away_team": "Yankees",
            "home_team": "Red Sox",
            "pk_id": "pk123",
            "total_wagered_pk": 10000,
            "wager_sum": 10000,
            "is_final": False,
            "tickets_dk": 40,
            "cash_dk": 70,
        })
        self.assertFalse(is_actionable_game(row_low_vol, window_minutes=30, now=now))

        # Fails if Boxing
        row_box = normalize_board_row({
            "id": 103,
            "date": now + timedelta(minutes=10),
            "sport": "BOX",
            "away_team": "Fighter A",
            "home_team": "Fighter B",
            "pk_id": "pk123",
            "total_wagered_pk": 50000,
            "is_final": False,
            "tickets_dk": 40,
            "cash_dk": 70,
        })
        self.assertFalse(is_actionable_game(row_box, window_minutes=30, now=now))

        # Fails if starts 45 min away
        row_far = normalize_board_row({
            "id": 104,
            "date": now + timedelta(minutes=45),
            "sport": "MLB",
            "away_team": "Yankees",
            "home_team": "Red Sox",
            "pk_id": "pk123",
            "total_wagered_pk": 50000,
            "is_final": False,
            "tickets_dk": 40,
            "cash_dk": 70,
        })
        self.assertFalse(is_actionable_game(row_far, window_minutes=30, now=now))

        # Tennis qualifies at >= $15,000 volume (e.g. $18,604 Ruud @ Borges) and fails < $15,000
        row_ten_18k = normalize_board_row({
            "id": 105,
            "date": now + timedelta(minutes=10),
            "sport": "TEN",
            "away_team": "Casper Ruud",
            "home_team": "Nuno Borges",
            "pk_id": "pk_ten",
            "total_wagered_pk": 18604,
            "wager_sum": 3705,
            "is_final": False,
            "tickets_dk_ml": 96,
            "cash_dk_ml": 20,
            "tickets_pk_ml": 17,
            "cash_pk_ml": 13,
        })
        self.assertTrue(is_actionable_game(row_ten_18k, window_minutes=30, now=now))

        row_ten_10k = normalize_board_row({
            "id": 106,
            "date": now + timedelta(minutes=10),
            "sport": "TEN",
            "away_team": "Casper Ruud",
            "home_team": "Nuno Borges",
            "pk_id": "pk_ten",
            "total_wagered_pk": 10000,
            "wager_sum": 3705,
            "is_final": False,
            "tickets_dk_ml": 96,
            "cash_dk_ml": 20,
            "tickets_pk_ml": 17,
            "cash_pk_ml": 13,
        })
        self.assertFalse(is_actionable_game(row_ten_10k, window_minutes=30, now=now))

    def test_board_view_actionable_filter(self):
        url = reverse("board")
        response = self.client.get(url, {"filter": "actionable", "within": "90"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_actionable_filter"])
        self.assertEqual(response.context["within_minutes"], 90)
        self.assertContains(response, "Actionable Games Filter")
        self.assertContains(response, "starting within 90 minutes")

        # Test within 30 minutes
        response30 = self.client.get(url, {"filter": "actionable", "within": "30"})
        self.assertEqual(response30.status_code, 200)
        self.assertEqual(response30.context["within_minutes"], 30)
        self.assertContains(response30, "starting within 30 minutes")

    def test_board_view_ai_filter_and_sort(self):
        from .board import is_ai_graded_game, sort_board_rows

        # Test is_ai_graded_game
        row_with_ai = {
            "id": 1,
            "markets": [{"betsy_ai_score": 8.2, "vsin_ai_score": None, "combined_gap": 40}],
            "vsin_picks": [],
        }
        row_without_ai = {
            "id": 2,
            "markets": [{"betsy_ai_score": None, "vsin_ai_score": None, "combined_gap": 40}],
            "vsin_picks": [],
        }
        row_vsin_ai = {
            "id": 3,
            "markets": [{"betsy_ai_score": None, "vsin_ai_score": None, "combined_gap": 40}],
            "vsin_picks": [{"score": "7.8"}],
        }
        self.assertTrue(is_ai_graded_game(row_with_ai))
        self.assertFalse(is_ai_graded_game(row_without_ai))
        self.assertTrue(is_ai_graded_game(row_vsin_ai))

        # Test ai_score sort
        sorted_rows = sort_board_rows([row_without_ai, row_vsin_ai, row_with_ai], "ai_score")
        self.assertEqual([r["id"] for r in sorted_rows], [1, 3, 2])

        # Test view endpoint
        url = reverse("board")
        response = self.client.get(url, {"filter": "ai"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_ai_filter"])
        self.assertEqual(response.context["selected_sort"], "ai_score")
        self.assertContains(response, "AI-Actionable Games Filter")

    def test_board_view_top_signal_filter_and_sort(self):
        from .board import is_top_signal_game, sort_board_rows

        # Test is_top_signal_game
        row_gap_80 = {
            "id": 1,
            "markets": [
                {"key": "spread", "combined_gap": 80.0},
                {"key": "moneyline", "combined_gap": 20.0},
                {"key": "total", "combined_gap": 10.0},
            ],
        }
        row_gap_40 = {
            "id": 2,
            "markets": [
                {"key": "spread", "combined_gap": 40.0},
                {"key": "moneyline", "combined_gap": 30.0},
                {"key": "total", "combined_gap": 10.0},
            ],
        }
        self.assertTrue(is_top_signal_game(row_gap_80, thresh=75))
        self.assertFalse(is_top_signal_game(row_gap_80, thresh=85))
        self.assertFalse(is_top_signal_game(row_gap_80))  # default 85
        self.assertFalse(is_top_signal_game(row_gap_80, thresh=100))
        self.assertFalse(is_top_signal_game(row_gap_40, thresh=75))

        # Test individual_gap sort (largest individual market gap)
        row_high_ml = {
            "id": 3,
            "markets": [
                {"key": "spread", "combined_gap": 10.0},
                {"key": "moneyline", "combined_gap": 95.0},
                {"key": "total", "combined_gap": 15.0},
            ],
        }
        sorted_rows = sort_board_rows([row_gap_40, row_high_ml, row_gap_80], "individual_gap")
        self.assertEqual([r["id"] for r in sorted_rows], [3, 1, 2])

        # Test view endpoint with custom thresh=75
        url = reverse("board")
        response = self.client.get(url, {"filter": "top_signal", "thresh": "75"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_top_signal_filter"])
        self.assertEqual(response.context["selected_thresh"], 75)
        self.assertEqual(response.context["selected_sort"], "individual_gap")
        self.assertContains(response, "Top Signals Filter")
        self.assertContains(response, "signal threshold &ge; 75")

        # Test view endpoint with default thresh (85)
        response_default = self.client.get(url, {"filter": "top_signal"})
        self.assertEqual(response_default.status_code, 200)
        self.assertEqual(response_default.context["selected_thresh"], 85)
        self.assertContains(response_default, "signal threshold &ge; 85")

    @patch("sports.board.connection.cursor")
    def test_vsin_tennis_moved_match_attaches_and_baseball_series_isolated(self, mock_cursor_fn):
        from unittest.mock import MagicMock
        from .board import attach_vsin_picks, clean_vsin_pick_text, match_person_names

        # 1. Test clean_vsin_pick_text with nested brackets
        raw_pick = "[ATP Cincinnati - Money Line - Pablo Carreno Busta ( +104 ) vs Tomas Machac [ 1.5 units ]](/propicks/game/?gameid=00251TEN03427348)"
        cleaned = clean_vsin_pick_text(raw_pick)
        self.assertEqual(cleaned, "ATP Cincinnati - Money Line - Pablo Carreno Busta ( +104 ) vs Tomas Machac [ 1.5 units ]")

        # 2. Test match_person_names
        self.assertTrue(match_person_names("Pablo Carreno Busta", "Pablo Carreno Busta"))
        self.assertTrue(match_person_names("Carreno Busta", "Pablo Carreno Busta"))
        self.assertTrue(match_person_names("Tomas Machac", "Tomas Machac"))
        self.assertFalse(match_person_names("Tomas Machac", "Pablo Carreno Busta"))

        mock_cursor = MagicMock()
        mock_cursor_fn.return_value.__enter__.return_value = mock_cursor

        # Mock: 1st fetchall returns empty (unlinked), 2nd fetchall returns unlinked picks
        mock_cursor.fetchall.side_effect = [
            [],  # Direct join returns empty
            [
                (7545947, "00251TEN03427348", "TENNIS", "Zachary Cohen", "[ATP Cincinnati - Money Line - Pablo Carreno Busta ( +104 ) vs Tomas Machac [ 1.5 units ]](/propicks/game/?gameid=00251TEN03427348)", datetime(2026, 8, 13, 0, 56, 43), None, False),
                (8888881, "20260812MLB00001", "MLB", "Zachary Cohen", "New York Yankees vs Boston Red Sox - Moneyline", datetime(2026, 8, 12, 12, 0, 0), None, False),
            ],
            [],  # For MLB test run direct join
            [
                (8888881, "20260812MLB00001", "MLB", "Zachary Cohen", "New York Yankees vs Boston Red Sox - Moneyline", datetime(2026, 8, 12, 12, 0, 0), None, False),
            ],
        ]

        # 3. Test Tennis match attachment when pick was created on Aug 13 and game is on Aug 14
        tennis_game_row = {
            "id": 2436869,
            "sport": "TEN",
            "away_team": "Pablo Carreno Busta",
            "home_team": "Tomas Machac",
            "date": datetime(2026, 8, 14).date(),
            "raw_date": datetime(2026, 8, 14, 10, 0),
        }
        attach_vsin_picks([tennis_game_row])
        self.assertGreaterEqual(tennis_game_row["vsin_count"], 1)
        pick_experts = [p["expert"] for p in tennis_game_row["vsin_picks"]]
        self.assertIn("Zachary Cohen", pick_experts)

        # 4. Test Baseball protection: an MLB game on Aug 14 MUST NOT attach a pick from Aug 12
        mlb_game_row = {
            "id": 9999991,
            "sport": "MLB",
            "away_team": "New York Yankees",
            "home_team": "Boston Red Sox",
            "date": datetime(2026, 8, 14).date(),
            "raw_date": datetime(2026, 8, 14, 19, 5),
        }
        attach_vsin_picks([mlb_game_row])
        # Verify no picks with vsingameid for Aug 12 attached to Aug 14 game
        for p in mlb_game_row.get("vsin_picks", []):
            if p.get("vsingameid", "").startswith("20260812"):
                self.fail("MLB pick from 2026-08-12 incorrectly attached to 2026-08-14 game!")

    def test_historical_board_filters_and_outcome_evaluations(self):
        from .board import (
            is_unanimous_vsin_game,
            is_ai_graded_game,
            is_top_signal_game,
            sort_board_rows,
            summarize_rows,
            attach_consensus,
        )

        row_vsin = {
            "id": 101,
            "away_team": "Team A",
            "home_team": "Team B",
            "vsin_count": 3,
            "markets": [
                {
                    "key": "spread",
                    "label": "Spread",
                    "line_label": "+3.5",
                    "sharp_pick": "away",
                    "combined_gap": 25.0,
                    "winning_side": "away",
                    "vsin_consensus_side": "away",
                    "vsin_consensus": {"side": "away", "count": 3, "agrees": True, "label": "VSiN Consensus (3)"},
                    "betsy_side": None,
                    "betsy_ai_score": None,
                    "vsin_ai_score": None,
                    "pick_options": [{"value": "away"}, {"value": "home"}, {"value": "pass"}],
                }
            ],
        }

        row_ai = {
            "id": 102,
            "away_team": "Team C",
            "home_team": "Team D",
            "vsin_count": 1,
            "markets": [
                {
                    "key": "spread",
                    "label": "Spread",
                    "line_label": "-1.5",
                    "sharp_pick": "home",
                    "combined_gap": 40.0,
                    "source_count": 2,
                    "winning_side": "home",
                    "vsin_consensus_side": None,
                    "betsy_side": "home",
                    "betsy_ai_score": 8.4,
                    "vsin_ai_score": None,
                    "pick_options": [{"value": "away"}, {"value": "home"}, {"value": "pass"}],
                }
            ],
        }

        row_top = {
            "id": 103,
            "away_team": "Team E",
            "home_team": "Team F",
            "vsin_count": 0,
            "markets": [
                {
                    "key": "spread",
                    "label": "Spread",
                    "line_label": "-6.5",
                    "sharp_pick": "home",
                    "combined_gap": 85.0,
                    "source_count": 2,
                    "winning_side": "away",  # Sharp loss
                    "vsin_consensus_side": None,
                    "betsy_side": None,
                    "betsy_ai_score": None,
                    "vsin_ai_score": None,
                    "pick_options": [{"value": "away"}, {"value": "home"}, {"value": "pass"}],
                }
            ],
        }

        # Test filter checks
        self.assertTrue(is_unanimous_vsin_game(row_vsin))
        self.assertFalse(is_unanimous_vsin_game(row_ai))
        self.assertTrue(is_ai_graded_game(row_ai, thresh=7.0))
        self.assertFalse(is_ai_graded_game(row_top, thresh=7.0))
        self.assertTrue(is_top_signal_game(row_top, thresh=85))
        self.assertTrue(is_top_signal_game(row_top))  # default 85
        self.assertFalse(is_top_signal_game(row_vsin, thresh=85))

        # Test vsin_count sorting
        sorted_vsin = sort_board_rows([row_top, row_vsin, row_ai], "vsin_count")
        self.assertEqual([r["id"] for r in sorted_vsin], [101, 102, 103])

        # Test summarize_rows records
        test_rows = [row_vsin, row_ai, row_top]
        summary = summarize_rows(test_rows, min_side_gap=85, ai_thresh=7.0)
        self.assertEqual(summary["vsin_wins"], 1)
        self.assertEqual(summary["vsin_losses"], 0)
        self.assertEqual(summary["ai_wins"], 1)
        self.assertEqual(summary["ai_losses"], 0)
        self.assertEqual(summary["top_signal_wins"], 0)
        self.assertEqual(summary["top_signal_losses"], 1)

        # Test attach_consensus outcome evaluation depending on active_filter
        # 1. On filter=vsin: row_vsin is marked win
        attach_consensus([row_vsin], {}, {}, active_filter="vsin")
        self.assertTrue(row_vsin["markets"][0].get("is_win"))
        self.assertFalse(row_vsin["markets"][0].get("is_loss"))

        # 2. On filter=ai: row_ai is marked win
        attach_consensus([row_ai], {}, {}, active_filter="ai", ai_thresh=7.0)
        self.assertTrue(row_ai["markets"][0].get("is_win"))
        self.assertFalse(row_ai["markets"][0].get("is_loss"))

        # 3. On filter=top_signal: row_top is marked loss
        attach_consensus([row_top], {}, {}, active_filter="top_signal", thresh=85)
        self.assertFalse(row_top["markets"][0].get("is_win"))
        self.assertTrue(row_top["markets"][0].get("is_loss"))

        # Test historical_board view endpoint with filter=vsin
        url = reverse("board_historical")
        response = self.client.get(url, {"filter": "vsin"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_vsin_filter"])
        self.assertEqual(response.context["selected_sort"], "vsin_count")
        self.assertEqual(response.context["selected_thresh"], 85)
        self.assertEqual(response.context["selected_top_threshold"], "100_175")
        self.assertContains(response, "Unanimous VSiN Picks Filter")

    def test_bovada_ufc_parser_and_fighter_matching(self):
        from scrape_bovada_ufc import parse_bovada_ufc_fights, match_fighter_name

        sample_bovada_data = [
            {
                "path": [{"description": "UFC Fight Night"}],
                "events": [
                    {
                        "description": "Islam Makhachev vs Ian Machado Garry",
                        "startTime": 1786851900000,
                        "competitors": [
                            {"name": "Ian Machado Garry", "home": False},
                            {"name": "Islam Makhachev", "home": True},
                        ],
                        "displayGroups": [
                            {
                                "description": "Fight Odds",
                                "markets": [
                                    {
                                        "description": "Point Spread",
                                        "outcomes": [
                                            {"description": "Islam Makhachev", "price": {"handicap": "-9.5", "american": "EVEN"}},
                                            {"description": "Ian Machado Garry", "price": {"handicap": "9.5", "american": "-130"}},
                                        ],
                                    },
                                    {
                                        "description": "Fight Winner",
                                        "outcomes": [
                                            {"description": "Islam Makhachev", "price": {"american": "-350"}},
                                            {"description": "Ian Machado Garry", "price": {"american": "+280"}},
                                        ],
                                    },
                                    {
                                        "description": "Main Total Rounds Over/Under",
                                        "outcomes": [
                                            {"description": "Over", "price": {"handicap": "4.5", "american": "-170"}},
                                            {"description": "Under", "price": {"handicap": "4.5", "american": "+130"}},
                                        ],
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
        ]

        fights = parse_bovada_ufc_fights(sample_bovada_data)
        self.assertEqual(len(fights), 1)
        fight = fights[0]
        self.assertEqual(fight["home_name"], "Islam Makhachev")
        self.assertEqual(fight["away_name"], "Ian Machado Garry")
        self.assertEqual(fight["spread_home"], -9.5)
        self.assertEqual(fight["spread_away"], 9.5)
        self.assertEqual(fight["ml_home"], -350)
        self.assertEqual(fight["ml_away"], 280)
        self.assertEqual(fight["total_rounds"], 4.5)

        # Test fighter name matching variations
        self.assertTrue(match_fighter_name("Kaue Fernandes", "Kaua Fernandes"))
        self.assertTrue(match_fighter_name("Serghei Spivac", "Sergey Spivak"))
        self.assertTrue(match_fighter_name("Mackenzie Dern", "Mackenzie Dern"))
        self.assertFalse(match_fighter_name("Mackenzie Dern", "Gillian Robertson"))

    def test_soccer_translations_and_fallback(self):
        import update_game_start_times as u
        from django.db import connection

        with connection.cursor() as cur:
            cur.execute("""
                CREATE SCHEMA IF NOT EXISTS sports;
                CREATE TABLE IF NOT EXISTS sports.team_translations (
                    id SERIAL PRIMARY KEY,
                    sport TEXT NOT NULL,
                    raw_name TEXT NOT NULL,
                    translated_name TEXT NOT NULL,
                    source TEXT DEFAULT 'agy',
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    modified_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    CONSTRAINT uq_sport_raw_name UNIQUE (sport, raw_name)
                );
            """)
            # Insert translation
            cur.execute("""
                INSERT INTO sports.team_translations (sport, raw_name, translated_name, source)
                VALUES ('SOC', 'DC Utd', 'D.C. United', 'test')
                ON CONFLICT (sport, raw_name) DO UPDATE SET translated_name = 'D.C. United';
            """)

        translations = u.load_team_translations(connection, 'SOC')
        self.assertEqual(translations.get(('SOC', 'dc utd')), 'D.C. United')

        # Test clean_team_name with translations
        cleaned = u.clean_team_name('DC Utd', 'SOC', translations=translations)
        self.assertEqual(cleaned, 'D.C. United')

        # Test standard cleaning
        cleaned_std = u.clean_team_name('Alianza Atl. Sullana [PER]', 'SOC')
        self.assertEqual(cleaned_std, 'Alianza Atl. Sullana')

    def test_combined_filter_and_is_combined_signal_game(self):
        from .board import is_combined_signal_game, evaluate_combined_signal_game, sort_board_rows, summarize_rows, attach_consensus

        # Game A: Combined side gap = 55 + 50 = 105 (>= 100), TT gap = 105 + 10 = 115 (< 150)
        # Side excess = 5, TT excess = -35 -> Side chosen (Spread ATS)
        row_side_105 = {
            "id": 201,
            "away_team": "Team A",
            "home_team": "Team B",
            "markets": [
                {"key": "spread", "combined_gap": 55.0, "source_count": 3, "sharp_pick": "home", "winning_side": "home"},
                {"key": "moneyline", "combined_gap": 50.0, "source_count": 3, "sharp_pick": "home", "winning_side": "home"},
                {"key": "total", "combined_gap": 10.0, "source_count": 2, "sharp_pick": "over", "winning_side": "under"},
            ],
        }

        # Game B: Team total gap = abs(40 + 40) + abs(-80) = 80 + 80 = 160 (>= 150), side is 80 (< 100), all individual < 85
        # Side excess = -20, TT excess = 10 -> TT chosen (Away Under TT)
        row_tt_160 = {
            "id": 202,
            "away_team": "Team C",
            "home_team": "Team D",
            "away_score": 2,
            "home_score": 5,
            "markets": [
                {"key": "spread", "line": -1.5, "combined_gap": 40.0, "source_count": 3, "sharp_pick": "home", "winning_side": "away"},
                {"key": "moneyline", "combined_gap": 40.0, "source_count": 3, "sharp_pick": "home", "winning_side": "away"},
                {"key": "total", "line": 8.5, "combined_gap": -80.0, "source_count": 3, "sharp_pick": "under", "winning_side": "under"},
            ],
        }

        # Game C: Low gaps (side = 30 + 20 = 50, TT = 50 + 20 = 70)
        row_low = {
            "id": 203,
            "away_team": "Team E",
            "home_team": "Team F",
            "markets": [
                {"key": "spread", "combined_gap": 30.0, "source_count": 2, "sharp_pick": "away", "winning_side": "away"},
                {"key": "moneyline", "combined_gap": 20.0, "source_count": 2, "sharp_pick": "away", "winning_side": "away"},
                {"key": "total", "combined_gap": 20.0, "source_count": 2, "sharp_pick": "over", "winning_side": "over"},
            ],
        }

        # Verify is_combined_signal_game and evaluate_combined_signal_game
        eval_a = evaluate_combined_signal_game(row_side_105, min_combined_side=100, min_tt=150)
        self.assertTrue(eval_a["qualifies"])
        self.assertEqual(eval_a["chosen_type"], "side")
        self.assertEqual(eval_a["chosen_market_key"], "spread")
        self.assertEqual(eval_a["recommended_pick"], "home")
        self.assertIn("Side/ATS (Team B)", eval_a["badge_text"])
        self.assertEqual(eval_a["outcome"], "win")

        eval_b = evaluate_combined_signal_game(row_tt_160, min_combined_side=100, min_tt=150)
        self.assertTrue(eval_b["qualifies"])
        self.assertEqual(eval_b["chosen_type"], "tt")
        self.assertEqual(eval_b["chosen_market_key"], "total")
        self.assertEqual(eval_b["recommended_pick"], "under")
        self.assertIn("TT: Team C UNDER", eval_b["badge_text"])
        self.assertEqual(eval_b["outcome"], "win")

        self.assertTrue(is_combined_signal_game(row_side_105, min_combined_side=100, min_tt=150))
        self.assertTrue(is_combined_signal_game(row_tt_160, min_combined_side=100, min_tt=150))
        self.assertFalse(is_combined_signal_game(row_low, min_combined_side=100, min_tt=150))

        # Test tie-breaking: both qualify, choose whichever excess is greater
        # Side gap = 105 (excess = 5 over 100), TT gap = 105 + 55 = 160 (excess = 10 over 150) -> TT chosen
        row_both_qualify_tt_wins = {
            "id": 205,
            "away_team": "Team A",
            "home_team": "Team B",
            "markets": [
                {"key": "spread", "combined_gap": 55.0, "source_count": 3, "sharp_pick": "home", "winning_side": "home"},
                {"key": "moneyline", "combined_gap": 50.0, "source_count": 3, "sharp_pick": "home", "winning_side": "home"},
                {"key": "total", "combined_gap": 55.0, "source_count": 3, "sharp_pick": "over", "winning_side": "over"},
            ],
        }
        eval_both = evaluate_combined_signal_game(row_both_qualify_tt_wins, min_combined_side=100, min_tt=150)
        self.assertEqual(eval_both["chosen_type"], "tt")

        # Side gap = 125 (excess = 25 over 100), TT gap = 125 + 30 = 155 (excess = 5 over 150) -> Side chosen
        row_both_qualify_side_wins = {
            "id": 206,
            "away_team": "Team A",
            "home_team": "Team B",
            "markets": [
                {"key": "spread", "combined_gap": 65.0, "source_count": 3, "sharp_pick": "home", "winning_side": "home"},
                {"key": "moneyline", "combined_gap": 60.0, "source_count": 3, "sharp_pick": "home", "winning_side": "home"},
                {"key": "total", "combined_gap": 30.0, "source_count": 3, "sharp_pick": "over", "winning_side": "over"},
            ],
        }
        eval_both_side = evaluate_combined_signal_game(row_both_qualify_side_wins, min_combined_side=100, min_tt=150)
        self.assertEqual(eval_both_side["chosen_type"], "side")

        # Test Polarity for TT:
        # S < 0, T > 0 -> Away OVER
        row_pol1 = {
            "id": 207,
            "away_team": "Road",
            "home_team": "Host",
            "markets": [
                {"key": "spread", "combined_gap": -50.0, "source_count": 2},
                {"key": "moneyline", "combined_gap": -50.0, "source_count": 2},
                {"key": "total", "combined_gap": 80.0, "source_count": 2},
            ],
        }
        self.assertIn("Road OVER", evaluate_combined_signal_game(row_pol1)["badge_text"])

        # S < 0, T < 0 -> Home UNDER
        row_pol2 = {
            "id": 208,
            "away_team": "Road",
            "home_team": "Host",
            "markets": [
                {"key": "spread", "combined_gap": -50.0, "source_count": 2},
                {"key": "moneyline", "combined_gap": -50.0, "source_count": 2},
                {"key": "total", "combined_gap": -80.0, "source_count": 2},
            ],
        }
        self.assertIn("Host UNDER", evaluate_combined_signal_game(row_pol2)["badge_text"])

        # Test summarize_rows: exactly 1 win per qualifying game
        summary = summarize_rows([row_side_105, row_tt_160, row_low], min_combined_side_gap=100, min_tt_gap=150)
        self.assertEqual(summary["combined_wins"], 2)  # 1 from row_side_105, 1 from row_tt_160
        self.assertEqual(summary["combined_losses"], 0)
        self.assertIn("combined_pct", summary)

        # Test attach_consensus with active_filter="combined": only chosen market gets graded
        attach_consensus([row_side_105], {}, {}, active_filter="combined", min_combined_side=100, min_tt=150)
        self.assertTrue(row_side_105["markets"][0].get("is_win"))
        self.assertTrue(row_side_105["markets"][0].get("is_combined_chosen"))
        self.assertFalse(row_side_105["markets"][1].get("is_win", False))  # Moneyline NOT graded
        self.assertFalse(row_side_105["markets"][2].get("is_win", False))

        # Game D: 1 source only on spread/ml with combined gap = 55 + 50 = 105
        row_1_source = {
            "id": 204,
            "away_team": "Team G",
            "home_team": "Team H",
            "markets": [
                {"key": "spread", "combined_gap": 55.0, "source_count": 1, "sharp_pick": "home", "winning_side": "home"},
                {"key": "moneyline", "combined_gap": 50.0, "source_count": 1, "sharp_pick": "home", "winning_side": "home"},
            ],
        }

        # When min_sources=2, row_1_source is NOT considered a combined signal game
        self.assertFalse(is_combined_signal_game(row_1_source, min_combined_side=100, min_tt=150, min_sources=2))
        self.assertTrue(is_combined_signal_game(row_1_source, min_combined_side=100, min_tt=150, min_sources=1))

        # summarize_rows with min_sources=2 must NOT count row_1_source as a combined win
        summary_min_src_2 = summarize_rows([row_1_source], min_combined_side_gap=100, min_tt_gap=150, min_sources=2)
        self.assertEqual(summary_min_src_2["combined_wins"], 0)

        summary_min_src_1 = summarize_rows([row_1_source], min_combined_side_gap=100, min_tt_gap=150, min_sources=1)
        self.assertEqual(summary_min_src_1["combined_wins"], 1)

        # attach_consensus with min_sources=2 must NOT highlight row_1_source as win/loss
        attach_consensus([row_1_source], {}, {}, active_filter="combined", min_combined_side=100, min_tt=150, min_sources=2)
        self.assertFalse(row_1_source["markets"][0].get("is_win", False))
        self.assertFalse(row_1_source["markets"][0].get("is_loss", False))

        # Test view endpoint for ?filter=combined on historical board
        url = reverse("board_historical")
        response = self.client.get(url, {"filter": "combined", "side_thresh": "110", "tt_thresh": "160"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_combined_filter"])
        self.assertEqual(response.context["selected_combined_side"], 110)
        self.assertEqual(response.context["selected_combined_tt"], 160)
        self.assertEqual(response.context["selected_sort"], "total_combined")
        self.assertContains(response, "Combined Signals Filter")

        # Test view endpoint for ?filter=combined with top_threshold=125_200
        response_top = self.client.get(url, {"filter": "combined", "top_threshold": "125_200"})
        self.assertEqual(response_top.status_code, 200)
        self.assertTrue(response_top.context["is_combined_filter"])
        self.assertEqual(response_top.context["selected_top_threshold"], "125_200")
        self.assertEqual(response_top.context["selected_combined_side"], 125)
        self.assertEqual(response_top.context["selected_combined_tt"], 200)
        self.assertContains(response_top, "Combined Signals Filter")

        # Test view endpoint for ?filter=combined with top_threshold=100_175
        response_100_175 = self.client.get(url, {"filter": "combined", "top_threshold": "100_175"})
        self.assertEqual(response_100_175.status_code, 200)
        self.assertTrue(response_100_175.context["is_combined_filter"])
        self.assertEqual(response_100_175.context["selected_top_threshold"], "100_175")
        self.assertEqual(response_100_175.context["selected_combined_side"], 100)
        self.assertEqual(response_100_175.context["selected_combined_tt"], 175)

        # Test default AI threshold is 7.8 on historical board and main board
        response_ai_default = self.client.get(url, {"filter": "ai"})
        self.assertEqual(response_ai_default.context["selected_ai_thresh"], 7.8)

        url_main = reverse("board")
        response_main_ai = self.client.get(url_main)
        self.assertEqual(response_main_ai.context["selected_ai_thresh"], 7.8)

    def test_combined_filter_individual_gap_85_supercedes_combined_play(self):
        from .board import evaluate_combined_signal_game, is_combined_signal_game, summarize_rows, attach_consensus

        # 1. Game with exactly one individual gap >= 85 (e.g. Spread gap = -92.0)
        # Even though combined side gap is -92 + -40 = -132 (>= 100), the individual Spread play is the main play
        game_one_85 = {
            "id": 301,
            "away_team": "Padres",
            "home_team": "Mets",
            "markets": [
                {"key": "spread", "combined_gap": -92.0, "source_count": 3, "sharp_pick": "away", "winning_side": "away"},
                {"key": "moneyline", "combined_gap": -40.0, "source_count": 3, "sharp_pick": "away", "winning_side": "away"},
                {"key": "total", "combined_gap": 15.0, "source_count": 2, "sharp_pick": "over", "winning_side": "under"},
            ],
        }

        eval_one = evaluate_combined_signal_game(game_one_85, min_combined_side=100, min_tt=175, min_sources=2, min_individual_gap=85)
        self.assertTrue(eval_one["qualifies"])
        self.assertEqual(eval_one["chosen_type"], "individual")
        self.assertEqual(eval_one["chosen_market_key"], "spread")
        self.assertEqual(eval_one["recommended_pick"], "away")
        self.assertIn("Top Signal: Spread (Padres)", eval_one["badge_text"])
        self.assertEqual(eval_one["outcome"], "win")
        self.assertEqual(len(eval_one["plays"]), 1)

        # 2. Game with two individual gaps >= 85 (e.g. ML gap = -96.09 (Loss), Total gap = -108.42 (Win))
        # Both must be counted as main plays (1 Win + 1 Loss)
        game_two_85s = {
            "id": 302,
            "away_team": "Nationals",
            "home_team": "Rangers",
            "markets": [
                {"key": "spread", "combined_gap": 29.09, "source_count": 4, "sharp_pick": "home", "winning_side": "home"},
                {"key": "moneyline", "combined_gap": -96.09, "source_count": 4, "sharp_pick": "away", "winning_side": "home"},
                {"key": "total", "combined_gap": -108.42, "source_count": 4, "sharp_pick": "under", "winning_side": "under"},
            ],
        }

        eval_two = evaluate_combined_signal_game(game_two_85s, min_combined_side=100, min_tt=175, min_sources=2, min_individual_gap=85)
        self.assertTrue(eval_two["qualifies"])
        self.assertEqual(eval_two["chosen_type"], "individual")
        self.assertEqual(len(eval_two["plays"]), 2)
        # Check that both individual plays exist: Total (Win) and ML (Loss)
        play_total = next(p for p in eval_two["plays"] if p["market_key"] == "total")
        play_ml = next(p for p in eval_two["plays"] if p["market_key"] == "moneyline")
        self.assertEqual(play_total["outcome"], "win")
        self.assertEqual(play_ml["outcome"], "loss")

        # summarize_rows must tally BOTH plays from game_two_85s -> 1 Win, 1 Loss
        summary_two = summarize_rows([game_two_85s], min_side_gap=85, min_combined_side_gap=100, min_tt_gap=175, min_sources=2)
        self.assertEqual(summary_two["combined_wins"], 1)
        self.assertEqual(summary_two["combined_losses"], 1)

        # Combined summary with both games: 2 Wins (Padres spread, Nationals total) + 1 Loss (Nationals ML)
        summary_all = summarize_rows([game_one_85, game_two_85s], min_side_gap=85, min_combined_side_gap=100, min_tt_gap=175, min_sources=2)
        self.assertEqual(summary_all["combined_wins"], 2)
        self.assertEqual(summary_all["combined_losses"], 1)

        # attach_consensus with active_filter="combined":
        # In game_two_85s, BOTH ML (loss) and Total (win) markets must be marked and highlighted!
        attach_consensus([game_two_85s], {}, {}, active_filter="combined", thresh=85, min_combined_side=100, min_tt=175, min_sources=2)
        ml_market = next(m for m in game_two_85s["markets"] if m["key"] == "moneyline")
        tot_market = next(m for m in game_two_85s["markets"] if m["key"] == "total")
        sp_market = next(m for m in game_two_85s["markets"] if m["key"] == "spread")

        self.assertTrue(ml_market.get("is_combined_chosen"))
        self.assertTrue(ml_market.get("is_loss"))
        self.assertIn("Top Signal: ML", ml_market.get("combined_badge", ""))

        self.assertTrue(tot_market.get("is_combined_chosen"))
        self.assertTrue(tot_market.get("is_win"))
        self.assertIn("Top Signal: Total UNDER", tot_market.get("combined_badge", ""))

        # Spread had gap 29.09 (< 85), so it should NOT be chosen as a combined play
        self.assertFalse(sp_market.get("is_combined_chosen", False))

    def test_per_source_filter_and_is_per_source_game(self):
        from .board import is_per_source_game, sort_board_rows, summarize_rows, attach_consensus

        # Gap threshold = max(2, source_count) * thresh
        # For default thresh = 25.0:
        # 1 source: req = 50.0
        # 2 sources: req = 50.0
        # 3 sources: req = 75.0
        # 4 sources: req = 100.0

        # Game 1: 4 sources with gap +105 (>= 100) -> PASS
        row_4_sources_pass = {
            "id": 301,
            "away_team": "Team G",
            "home_team": "Team H",
            "markets": [
                {
                    "key": "spread",
                    "combined_gap": 105.0,
                    "source_count": 4,
                    "sharp_pick": "home",
                    "winning_side": "home",
                }
            ],
        }

        # Game 2: 4 sources with gap +88 (< 100) -> FAIL at 25.0, PASS at 22.0 (req = 4 * 22 = 88)
        row_4_sources_88 = {
            "id": 302,
            "away_team": "Team I",
            "home_team": "Team J",
            "markets": [
                {
                    "key": "spread",
                    "combined_gap": 88.0,
                    "source_count": 4,
                    "sharp_pick": "home",
                    "winning_side": "home",
                }
            ],
        }

        # Game 3: 3 sources with negative gap -80 (abs(-80) >= 75) -> PASS
        row_3_sources_negative = {
            "id": 303,
            "away_team": "Team K",
            "home_team": "Team L",
            "markets": [
                {
                    "key": "spread",
                    "combined_gap": -80.0,
                    "source_count": 3,
                    "sharp_pick": "away",
                    "winning_side": "home",  # Sharp loss
                }
            ],
        }

        # Game 4: 2 sources with gap +52 (>= 50) -> PASS
        row_2_sources_52 = {
            "id": 304,
            "away_team": "Team M",
            "home_team": "Team N",
            "markets": [
                {
                    "key": "spread",
                    "combined_gap": 52.0,
                    "source_count": 2,
                    "sharp_pick": "home",
                    "winning_side": "home",
                }
            ],
        }

        # Game 5: 1 source with gap +40 (< 50) -> FAIL at 25.0
        row_1_source_40 = {
            "id": 305,
            "away_team": "Team O",
            "home_team": "Team P",
            "markets": [
                {
                    "key": "spread",
                    "combined_gap": 40.0,
                    "source_count": 1,
                    "sharp_pick": "home",
                    "winning_side": "home",
                }
            ],
        }

        # Verify is_per_source_game
        self.assertTrue(is_per_source_game(row_4_sources_pass, thresh=25.0))
        self.assertFalse(is_per_source_game(row_4_sources_88, thresh=25.0))
        self.assertTrue(is_per_source_game(row_4_sources_88, thresh=22.0))
        self.assertTrue(is_per_source_game(row_3_sources_negative, thresh=25.0))
        self.assertTrue(is_per_source_game(row_2_sources_52, thresh=25.0))
        self.assertFalse(is_per_source_game(row_1_source_40, thresh=25.0))
        # At thresh=20.0, req for 1 source is max(2,1)*20 = 40 -> PASS
        self.assertTrue(is_per_source_game(row_1_source_40, thresh=20.0))

        # Test summarize_rows
        summary = summarize_rows([row_4_sources_pass, row_3_sources_negative, row_2_sources_52, row_1_source_40], per_source_thresh=25.0)
        self.assertEqual(summary["per_source_wins"], 2)  # row_4_sources_pass (301) + row_2_sources_52 (304)
        self.assertEqual(summary["per_source_losses"], 1)  # row_3_sources_negative (303)
        self.assertEqual(summary["per_source_pct"], "66.7%")

        # Test attach_consensus with active_filter="per_source"
        attach_consensus([row_4_sources_pass], {}, {}, active_filter="per_source", per_source_thresh=25.0)
        self.assertTrue(row_4_sources_pass["markets"][0].get("is_win"))

        # Test view endpoint for ?filter=per_source on historical board
        url = reverse("board_historical")
        response = self.client.get(url, {"filter": "per_source", "per_source_thresh": "25.0"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_per_source_filter"])
        self.assertEqual(response.context["selected_per_source_thresh"], "25.0")
        self.assertEqual(response.context["selected_sort"], "per_source")
        self.assertContains(response, "Per-Source Filter")

    def test_dk_zero_zero_eliminated_on_spread_and_total_but_kept_on_moneyline(self):
        from .board import normalize_board_row
        from .auto_alerts import qualifying_candidates

        # Game with DK 0/0 on spread and total, but 0/0 on ML, and valid Circa splits
        raw_game = {
            "id": 401,
            "sport": "MLB",
            "date": timezone.now() + timedelta(minutes=15),
            "away_team": "Team Alpha",
            "home_team": "Team Beta",
            # Spread: DK is 0/0 (should be excluded), Circa is 70/30 (gap = 40)
            "tickets_dk": 0,
            "cash_dk": 0,
            "tickets_circa": 70,
            "cash_circa": 30,
            # Moneyline: DK is 0/0 (should be KEPT), Circa is 60/40
            "tickets_dk_ml": 0,
            "cash_dk_ml": 0,
            "tickets_circa_ml": 60,
            "cash_circa_ml": 40,
            # Total: DK is 0/0 (should be excluded), Circa is 80/20 (gap = -60)
            "tickets_dk_t": 0,
            "cash_dk_t": 0,
            "tickets_circa_t": 80,
            "cash_circa_t": 20,
        }

        row = normalize_board_row(raw_game)
        spread_market = row["markets"][0]
        ml_market = row["markets"][1]
        total_market = row["markets"][2]

        # 1. Check Spread market: DK must NOT be in sources
        spread_source_keys = [s["key"] for s in spread_market["sources"]]
        self.assertNotIn("dk", spread_source_keys)
        self.assertIn("circa", spread_source_keys)
        self.assertEqual(spread_market["source_count"], 1)
        self.assertEqual(spread_market["combined_gap"], 40.0)
        self.assertEqual(spread_market["avg_gap"], 40.0)

        # 2. Check Total market: DK must NOT be in sources
        total_source_keys = [s["key"] for s in total_market["sources"]]
        self.assertNotIn("dk", total_source_keys)
        self.assertIn("circa", total_source_keys)
        self.assertEqual(total_market["source_count"], 1)
        self.assertEqual(total_market["combined_gap"], -60.0)
        self.assertEqual(total_market["avg_gap"], -60.0)

        # 3. Check Moneyline market: DK MUST be in sources (0/0 is real for ML)
        ml_source_keys = [s["key"] for s in ml_market["sources"]]
        self.assertIn("dk", ml_source_keys)
        self.assertIn("circa", ml_source_keys)
        self.assertEqual(ml_market["source_count"], 2)

        # 4. Check Alerts: with min_sources=2, Spread and Total are excluded because DK was 0/0 and eliminated
        candidates = qualifying_candidates(raw_game, gap_threshold=30, min_sources=2)
        # Only markets with >= 2 valid sources qualify. Spread and Total only have 1 source (Circa) so they don't qualify
        candidate_markets = [c.market for c in candidates]
        self.assertNotIn("spread", candidate_markets)
        self.assertNotIn("total", candidate_markets)

    def test_historical_board_beta_sandbox(self):
        from .board import resolve_pick_score, fetch_betsy_ai_scores, attach_consensus, summarize_rows
        from .models import GameAnalysisSnapshot, ModelAnalysisAttempt

        # 1. Access Control
        beta_url = reverse("board_historical_beta")

        # Non-admin user redirect
        self.client.force_login(self.user)
        response = self.client.get(beta_url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("board_historical"))

        # Admin user access
        admin_user = User.objects.create_superuser(username="adminuser", password="password", email="admin@example.com")
        self.client.force_login(admin_user)
        response_admin = self.client.get(beta_url)
        self.assertEqual(response_admin.status_code, 200)
        self.assertTrue(response_admin.context["is_beta"])
        self.assertTrue(response_admin.context["is_historical"])
        self.assertEqual(response_admin.context["selected_ai_model"], "moe")
        self.assertEqual(response_admin.context["selected_ai_thresh"], 7.8)
        self.assertContains(response_admin, "AI Model")
        self.assertContains(response_admin, "Beta AI Model Sandbox")

        # 2. Test Model Selection query parameters
        response_openai = self.client.get(beta_url, {"ai_model": "openai", "ai_thresh": "8.5"})
        self.assertEqual(response_openai.status_code, 200)
        self.assertEqual(response_openai.context["selected_ai_model"], "openai")
        self.assertEqual(response_openai.context["selected_ai_thresh"], 8.5)

        response_gemini = self.client.get(beta_url, {"ai_model": "gemini", "ai_thresh": "7.0"})
        self.assertEqual(response_gemini.status_code, 200)
        self.assertEqual(response_gemini.context["selected_ai_model"], "gemini")
        self.assertEqual(response_gemini.context["selected_ai_thresh"], 7.0)

        response_oss = self.client.get(beta_url, {"ai_model": "oss", "ai_thresh": "6.5"})
        self.assertEqual(response_oss.status_code, 200)
        self.assertEqual(response_oss.context["selected_ai_model"], "oss")
        self.assertEqual(response_oss.context["selected_ai_thresh"], 6.5)

        response_claude = self.client.get(beta_url, {"ai_model": "claude", "ai_thresh": "8.0"})
        self.assertEqual(response_claude.status_code, 200)
        self.assertEqual(response_claude.context["selected_ai_model"], "claude")
        self.assertEqual(response_claude.context["selected_ai_thresh"], 8.0)

        # 3. Test resolve_pick_score logic
        self.assertEqual(resolve_pick_score(avg_score=7.0, sc_openai=8.5, sc_gemini=6.0, sc_claude=7.5, sc_ai=8.0, model_type="openai"), 8.5)
        self.assertEqual(resolve_pick_score(avg_score=7.0, sc_openai=8.5, sc_gemini=6.0, sc_claude=7.5, sc_ai=8.0, model_type="gemini"), 6.0)
        self.assertEqual(resolve_pick_score(avg_score=7.0, sc_openai=8.5, sc_gemini=6.0, sc_claude=7.5, sc_ai=8.0, model_type="oss"), 8.0)
        self.assertEqual(resolve_pick_score(avg_score=7.0, sc_openai=8.5, sc_gemini=6.0, sc_claude=7.5, sc_ai=8.0, model_type="claude"), 7.5)
        self.assertEqual(resolve_pick_score(avg_score=7.0, sc_openai=8.5, sc_gemini=6.0, sc_claude=7.5, sc_ai=8.0, model_type="moe"), 7.0)

        # 4. Test fetch_betsy_ai_scores with specific provider attempts
        snap = GameAnalysisSnapshot.objects.create(
            sports_data_id=88888,
            market="spread",
            pick="away",
            selection_text="Team A",
            context_hash="hash88888",
            context_markdown="context",
        )
        ModelAnalysisAttempt.objects.create(
            snapshot=snap,
            provider="openai",
            status="complete",
            score=8.5,
            attempt_number=1,
        )
        ModelAnalysisAttempt.objects.create(
            snapshot=snap,
            provider="gemini",
            status="complete",
            score=5.5,
            attempt_number=1,
        )

        test_row = {"id": 88888, "markets": [{"key": "spread"}]}
        
        # Test MoE average ( (8.5 + 5.5)/2 = 7.0 )
        fetch_betsy_ai_scores([test_row], model_type="moe")
        self.assertEqual(test_row["markets"][0]["betsy_ai_score"], 7.0)

        # Test OpenAI only (8.5 >= 7.5 -> betsy_side = "away")
        fetch_betsy_ai_scores([test_row], model_type="openai")
        self.assertEqual(test_row["markets"][0]["betsy_ai_score"], 8.5)
        self.assertEqual(test_row["markets"][0]["betsy_side"], "away")

        # Test Gemini only (5.5)
        fetch_betsy_ai_scores([test_row], model_type="gemini")
        self.assertEqual(test_row["markets"][0]["betsy_ai_score"], 5.5)
        self.assertIsNone(test_row["markets"][0].get("betsy_side"))

    @patch("update_live_scores.update_live_scores")
    def test_sofascore_soccer_rules_and_live_scores_refresh(self, mock_update):
        from update_live_scores import is_soccer_sport

        self.assertTrue(is_soccer_sport("SOC"))
        self.assertTrue(is_soccer_sport("SOCCER"))
        self.assertTrue(is_soccer_sport("WSOC"))
        self.assertTrue(is_soccer_sport("MLS"))
        self.assertFalse(is_soccer_sport("MLB"))
        self.assertFalse(is_soccer_sport("TEN"))

        # Test refresh_live_scores endpoint
        url = reverse("refresh_live_scores")
        mock_update.return_value = {
            "status": "ok",
            "sport": "MLB",
            "checked": 15,
            "matched": 15,
            "updated": 15,
        }

        response = self.client.post(url, {"sport": "MLB"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["sport"], "MLB")

    def test_mma_fight_duration_and_grading(self):
        from update_game_start_times import calculate_mma_fight_duration
        from sports.board import grade_market_outcome

        # 1. Test calculate_mma_fight_duration helper
        # R1 KO at 0:43 (43 seconds)
        entity_r1_ko = {
            "winnerCode": 1,
            "winType": "KO",
            "finalRound": 1,
            "time": {"period1": 43, "played": 43},
        }
        dur, wcode, wtype, fround = calculate_mma_fight_duration(entity_r1_ko)
        self.assertEqual(dur, 0.14)
        self.assertEqual(wcode, 1)
        self.assertEqual(wtype, "KO")

        # R2 TKO at 3:10 (190 seconds in R2)
        entity_r2_tko = {
            "winnerCode": 1,
            "winType": "TKO",
            "finalRound": 2,
            "time": {"period1": 300, "period2": 190, "played": 490},
        }
        dur, wcode, wtype, fround = calculate_mma_fight_duration(entity_r2_tko)
        self.assertEqual(dur, 1.63)
        self.assertEqual(wcode, 1)

        # 3-Round Decision (UD)
        entity_3r_dec = {
            "winnerCode": 2,
            "winType": "UD",
            "finalRound": 3,
            "time": {"period1": 300, "period2": 300, "period3": 300, "played": 900},
        }
        dur, wcode, wtype, fround = calculate_mma_fight_duration(entity_3r_dec)
        self.assertEqual(dur, 3.0)
        self.assertEqual(wcode, 2)

        # 2. Test board.py grade_market_outcome with UFC duration scores
        # R1 KO winner Home (0.14 - 0.0), Total 1.5, Spread -3.5
        r1_ko_game = {
            "is_final": True,
            "sport": "UFC",
            "home_score": 0.14,
            "away_score": 0.0,
            "cover_ml": 1,
            "cover": 1.0,
            "cover_t": -1.0,
        }
        self.assertEqual(grade_market_outcome(r1_ko_game, "moneyline", None), "home")
        self.assertEqual(grade_market_outcome(r1_ko_game, "spread", -3.5), "home")
        self.assertEqual(grade_market_outcome(r1_ko_game, "total", 1.5), "under")

        # R2 TKO winner Home (1.63 - 0.0), Total 1.5, Spread -3.5 (no pre-set cover)
        r2_tko_game = {
            "is_final": True,
            "sport": "UFC",
            "home_score": 1.63,
            "away_score": 0.0,
            "cover_ml": 1,
        }
        self.assertEqual(grade_market_outcome(r2_tko_game, "moneyline", None), "home")
        self.assertEqual(grade_market_outcome(r2_tko_game, "spread", -3.5), "home")
        self.assertEqual(grade_market_outcome(r2_tko_game, "total", 1.5), "over")
        self.assertEqual(grade_market_outcome(r2_tko_game, "total", 2.5), "under")

        # 3-Round Decision winner Away (0.0 - 3.0), Total 2.5
        dec_game = {
            "is_final": True,
            "sport": "MMA",
            "home_score": 0.0,
            "away_score": 3.0,
            "cover_ml": -1,
        }
        self.assertEqual(grade_market_outcome(dec_game, "moneyline", None), "away")
        self.assertEqual(grade_market_outcome(dec_game, "spread", 3.5), "away")
        self.assertEqual(grade_market_outcome(dec_game, "total", 2.5), "over")

    def test_rlm_badge_and_sharp_gap_reverse(self):
        from .board import build_market, MARKET_SPECS

        spread_spec = next(s for s in MARKET_SPECS if s["key"] == "spread")
        total_spec = next(s for s in MARKET_SPECS if s["key"] == "total")

        # 1. Normal Line Movement (same direction as tickets & sharp gap) -> displays LM, is_lm_highlight = False
        raw_normal = {
            "tickets_dk": 30, "cash_dk": 30,  # 30% Away tickets -> 70% Home tickets
            "lm_spread_change_pk": 2.5,  # Moved +2.5% Home with 70% Home tickets
        }
        res_normal = build_market(raw_normal, spread_spec)
        self.assertEqual(res_normal["lm_label"], "+2.5% LM → Home")
        self.assertFalse(res_normal["is_lm_big"])
        self.assertFalse(res_normal["is_lm_highlight"])

        # 2. Line Movement against Public Tickets but WITH Sharp Gap -> displays glowing LM (is_lm_highlight = True, label = "+16.0% LM")
        raw_glow_lm = {
            "tickets_dk": 91, "cash_dk": 7,  # 91% Away tickets (Home tickets 9%), Gap = +84 (Sharp Home)
            "lm_spread_change_pk": 16.0,  # Moved +16.0% Home (WITH Sharp Gap, but against 91% Away tickets)
        }
        res_glow_lm = build_market(raw_glow_lm, spread_spec)
        self.assertEqual(res_glow_lm["lm_label"], "+16.0% LM → Home")
        self.assertTrue(res_glow_lm["is_lm_highlight"])

        # 3. Reverse Line Movement against Sharp Gap -> displays RLM (is_reverse_sharp_gap = True, label = "-3.0% RLM")
        raw_rlm_gap = {
            "tickets_dk": 50, "cash_dk": 20,  # Gap = +30 (Sharp Home)
            "lm_spread_change_pk": -3.0,  # Moved -3.0% Away (against Sharp Home lean)
        }
        res_rlm_gap = build_market(raw_rlm_gap, spread_spec)
        self.assertEqual(res_rlm_gap["lm_label"], "-3.0% RLM → Away")
        self.assertIn("Sharp Home lean", res_rlm_gap["lm_tooltip"])

        # 4. Totals RLM against Sharp Gap (Gap = +25 Sharp Over, LM = -2.0% Under) -> label = "-2.0% RLM"
        raw_tot_gap = {
            "tickets_dk_t": 50, "cash_dk_t": 75,  # Cash - Tickets = +25 (Sharp Over)
            "lm_total_change_pk": -2.0,  # Moved -2.0% Under (against Sharp Over lean)
        }
        res_tot_gap = build_market(raw_tot_gap, total_spec)
        self.assertEqual(res_tot_gap["lm_label"], "-2.0% RLM → Under")
        self.assertIn("Sharp Over lean", res_tot_gap["lm_tooltip"])

        # 5. Big spread move (>= 20%) names the team and flags a move against a 20+ Pikkit gap
        raw_big = {
            "home_team": "Hornets", "away_team": "Nets",
            "tickets_pk": 70, "cash_pk": 40,  # Pikkit home tickets 70 / cash 40 -> gap -30 (Sharp Away)
            "lm_spread_change_pk": 24.3,  # Moved +24.3% toward Home
        }
        res_big = build_market(raw_big, spread_spec)
        self.assertTrue(res_big["is_lm_big"])
        self.assertEqual(res_big["lm_label"], "+24.3% RLM → Hornets")
        self.assertEqual(res_big["lm_big_note"], "vs Pikkit gap -30")
        self.assertIn("Big spread move", res_big["lm_tooltip"])
        # Totals never get the big-move flag
        res_big_tot = build_market({"tickets_pk_t": 50, "cash_pk_t": 50, "lm_total_change_pk": 30.0}, total_spec)
        self.assertFalse(res_big_tot["is_lm_big"])

    def test_decision_tree_glossary_rendering(self):
        self.client.force_login(self.user)
        url = reverse("decision_tree_glossary")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Glossary")
        self.assertContains(response, "🌳 Multi-Sport High-Volume Model")
        self.assertContains(response, "NFL & NBA Health-Advantage Decision Tree Models")
        self.assertContains(response, "🌳 🏥 Sharp Dog")
        self.assertContains(response, "🏈 🏥 Sharp Health Fav")
        self.assertContains(response, "🏈 🏥 Health Steam Fav")
        self.assertContains(response, "🏀 🍃 Sharp Dog Steam")
        self.assertNotContains(response, "🏀 🏥 Health Dog Steam")
        self.assertNotContains(response, "🌳 🏀 CBB Fade Over Steam")
        self.assertNotContains(response, "🌳 🎯 PP Fade + DK Sharp")
        self.assertContains(response, "All-Time Audited")
        self.assertContains(response, "cbb-decision-tree")
        self.assertContains(response, "CBB Covers+Top10 Fade")
        self.assertContains(response, "EUR Home Fav Dual Sharp")
        self.assertContains(response, "Over Sweet-Spot")
        self.assertContains(response, "playerprops-decision-tree")
        self.assertContains(response, "PlayerProps 2x-Symmetrized Multi-Book Models")
        self.assertContains(response, "🌳 🎯 NBA PK vs PP Public")
        self.assertContains(response, "🌳 🎯 NBA PP+PK Total")
        self.assertNotContains(response, "🌳 🎾 PK vs PP Public ML")

    @patch("gemini.gemini_summary.summarize_analyses", return_value="• High-level wrestling control edge noted.\n• Best expression is ML.")
    def test_ai_summary_generation_and_persistence(self, mock_summary):
        from sports.analysis import generate_and_save_ai_summary
        from sports.models import GameAnalysisSnapshot, ModelAnalysisAttempt

        snap = GameAnalysisSnapshot.objects.create(
            sports_data_id=778899,
            market="moneyline",
            pick="home",
            selection_text="Pereira vs Ankalaev - Magomed Ankalaev ML",
            context_hash="testhash123",
            context_markdown="# Splits",
            raw_data={"game": {"id": 778899, "away_team": "Pereira", "home_team": "Ankalaev", "sport": "UFC"}},
        )
        ModelAnalysisAttempt.objects.create(
            snapshot=snap,
            provider="openai",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=8.5,
            analysis_text="Strong ground control advantage and takedown defense. Prediction: strong_agree Confidence: 8.5/10",
        )
        ModelAnalysisAttempt.objects.create(
            snapshot=snap,
            provider="gemini",
            status=ModelAnalysisAttempt.STATUS_COMPLETE,
            score=8.0,
            analysis_text="Elite wrestling pace will neutralize striking. Prediction: strong_agree Confidence: 8.0/10",
        )

        summary = generate_and_save_ai_summary(snap)
        self.assertTrue(bool(summary))
        self.assertTrue(summary.startswith("•"))
        snap.refresh_from_db()
        self.assertEqual(snap.ai_summary, summary)

    def test_vsin_alert_formatting_bold_duplicates_and_truncation(self):
        import sys
        from pathlib import Path
        repo_dir = Path(__file__).resolve().parents[2]
        if str(repo_dir) not in sys.path:
            sys.path.insert(0, str(repo_dir))
        from post_slack import format_vsin_picks_alert

        raw_vsin = (
            "Wes Reynolds: Under 46.5 | Dave Tuley: Under 46.5 | "
            "Matt Youmans: Cowboys -3.5 | Gill Alexander: Under 46.5 | "
            "Brent Musburger: Eagles +3.5 | Stormy Buonantony: Over 46.5 | "
            "Patrick Meagher: Cowboys ML | Femi Abebefe: 1H Under 23.5 | "
            "Tim Murray: Giants +7"
        )
        formatted = format_vsin_picks_alert(raw_vsin, url="https://gpt-bet.com/betsy/analysis/123")
        lines = formatted.splitlines()

        # Should cap at 6 unique pick lines + 1 'click for more' line = 7 lines
        self.assertEqual(len(lines), 7)
        # Duplicate pick 'Under 46.5' should be aggregated into '3 Experts' and bolded
        self.assertIn("• *3 Experts:* *Under 46.5*", lines[0])
        # Non-duplicate pick should show expert name and unbolded pick
        self.assertTrue(any("• *Matt Youmans:* Cowboys -3.5" in l for l in lines))
        # Click for more link should be present
        self.assertIn("_click for more_", lines[6])
        self.assertIn("https://gpt-bet.com/betsy/analysis/123", lines[6])

    @patch("sports.views.attach_vsin_picks")
    def test_game_analysis_detail_view_renders_summary_and_vsin_picks(self, mock_attach):
        from sports.models import GameAnalysisSnapshot

        self.client.force_login(self.user)
        snap = GameAnalysisSnapshot.objects.create(
            sports_data_id=778899,
            market="moneyline",
            pick="home",
            selection_text="Pereira vs Ankalaev - Magomed Ankalaev ML",
            context_hash="testhash123",
            context_markdown="# Splits",
            ai_summary="• High-level wrestling control edge noted across models.\n• Best expression is ML.",
            raw_data={"game": {"id": 778899, "away_team": "Pereira", "home_team": "Ankalaev", "sport": "UFC", "markets": []}},
        )

        url = reverse("analysis_snapshot_detail", args=[snap.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Summary:")
        self.assertContains(response, "High-level wrestling control edge")

    def test_group_vsin_picks_deduplication_and_expert_counts(self):
        from sports.board import group_vsin_picks

        raw_picks = [
            {"expert": "John Doe", "text": "NYY -1.5", "score": 8.0, "is_prop": False},
            {"expert": "Jane Smith", "text": "NYY -1.5", "score": 8.4, "is_prop": False},
            {"expert": "Mike Ross", "text": "NYY -1.5", "score": 7.6, "is_prop": False},
            {"expert": "Solo Expert", "text": "Over 8.5", "score": 7.9, "is_prop": False},
        ]

        grouped = group_vsin_picks(raw_picks)
        self.assertEqual(len(grouped), 2)

        # First group: 3 experts on NYY -1.5
        grp1 = grouped[0]
        self.assertEqual(grp1["text"], "NYY -1.5")
        self.assertEqual(grp1["experts_count"], 3)
        self.assertEqual(grp1["expert_label"], "3 Experts:")
        self.assertEqual(grp1["experts_csv"], "John Doe, Jane Smith, Mike Ross")
        self.assertEqual(grp1["score"], 8.0)

        # Second group: 1 expert
        grp2 = grouped[1]
        self.assertEqual(grp2["text"], "Over 8.5")
        self.assertEqual(grp2["experts_count"], 1)
        self.assertEqual(grp2["expert_label"], "Solo Expert:")
        self.assertEqual(grp2["experts_csv"], "Solo Expert")
        self.assertEqual(grp2["score"], 7.9)

    def test_volume_glow_thresholds(self):
        from sports.board import normalize_board_row

        # Low volume (< 30k)
        low_row = normalize_board_row({"id": 1, "total_wagered_pk": 15000.0, "away_team": "Team A", "home_team": "Team B"})
        self.assertEqual(low_row["volume_glow_class"], "volume-glow-none")

        # Medium volume (>= 30k and < 100k)
        med_row = normalize_board_row({"id": 2, "total_wagered_pk": 45000.0, "away_team": "Team A", "home_team": "Team B"})
        self.assertEqual(med_row["volume_glow_class"], "volume-glow-30k")

        # High volume (>= 100k and < 1M)
        high_row = normalize_board_row({"id": 3, "total_wagered_pk": 150000.0, "away_team": "Team A", "home_team": "Team B"})
        self.assertEqual(high_row["volume_glow_class"], "volume-glow-100k")

        # Mega volume (>= 1M)
        mega_row = normalize_board_row({"id": 4, "total_wagered_pk": 1250000.0, "away_team": "Team A", "home_team": "Team B"})
        self.assertEqual(mega_row["volume_glow_class"], "volume-glow-1m")

    def test_prepare_ai_filter_rows_and_777_split(self):
        from sports.board import prepare_ai_filter_rows

        # Game 1: high total (8.2 >= 7.77) and low spread (7.2 < 7.77) -> should duplicate!
        game1 = {
            "id": 1,
            "away_team": "NYY",
            "home_team": "BOS",
            "markets": [
                {"key": "spread", "betsy_ai_score": 7.2},
                {"key": "total", "betsy_ai_score": 8.2},
            ],
            "vsin_picks": [],
        }

        # Game 2: high spread only (8.0 >= 7.77)
        game2 = {
            "id": 2,
            "away_team": "LAD",
            "home_team": "SF",
            "markets": [
                {"key": "spread", "betsy_ai_score": 8.0},
            ],
            "vsin_picks": [],
        }

        # Game 3: low total only (6.8 < 7.77)
        game3 = {
            "id": 3,
            "away_team": "CHC",
            "home_team": "STL",
            "markets": [
                {"key": "total", "betsy_ai_score": 6.8},
            ],
            "vsin_picks": [],
        }

        prepared = prepare_ai_filter_rows([game1, game2, game3], threshold=7.77)
        # Total rows should be 4 (game1 duplicated once above, once below; game2 above; game3 below)
        self.assertEqual(len(prepared), 4)

        # First 2 rows must be >= 7.77 (top tier), sorted descending (8.2 then 8.0)
        self.assertEqual(prepared[0]["ai_display_tier"], "top")
        self.assertEqual(prepared[0]["ai_sort_score"], 8.2)
        self.assertEqual(prepared[0]["id"], 1)

        self.assertEqual(prepared[1]["ai_display_tier"], "top")
        self.assertEqual(prepared[1]["ai_sort_score"], 8.0)
        self.assertEqual(prepared[1]["id"], 2)
        self.assertTrue(prepared[1].get("is_last_above_ai_line"))

        # Last 2 rows must be < 7.77 (below tier), sorted descending (7.2 then 6.8)
        self.assertEqual(prepared[2]["ai_display_tier"], "below")
        self.assertEqual(prepared[2]["ai_sort_score"], 7.2)
        self.assertEqual(prepared[2]["id"], 1)

        self.assertEqual(prepared[3]["ai_display_tier"], "below")
        self.assertEqual(prepared[3]["ai_sort_score"], 6.8)
        self.assertEqual(prepared[3]["id"], 3)


class LiveInPlayTests(TestCase):
    def setUp(self):
        from sports.models import UserProfile
        self.user = User.objects.create_user(username="inplay_vip_user", password="secret_password", email="inplay@example.com")
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.role = "VIP"
        profile.save()
        self.snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=987654,
            market="moneyline",
            pick="away",
            selection_text="Atlanta Braves ML",
            context_markdown="# Splits\nDK: 70% cash",
            full_summary_text="Full 5-Model Synthesis: Braves have edge.",
            super_grok_fable_summary_text="Super Grok/Fable: Lean Braves.",
            ai_summary="Core AI: Agree Braves.",
            raw_data={"game": {"id": 987654, "away_team": "Atlanta Braves", "home_team": "Washington Nationals"}},
        )

    def test_live_in_play_analysis_model(self):
        from sports.models import LiveInPlayAnalysis
        analysis = LiveInPlayAnalysis.objects.create(
            snapshot=self.snapshot,
            sports_data_id=987654,
            provider=LiveInPlayAnalysis.PROVIDER_DEEP_THINK,
            provider_label="Gemini Deep Think",
            live_score="Atlanta Braves 4 - Washington Nationals 2 (Top 5th)",
            status=LiveInPlayAnalysis.STATUS_COMPLETE,
            analysis_text="Great live value on Braves bullpen.",
        )
        self.assertEqual(analysis.provider, "deep_think")
        self.assertEqual(analysis.status, "complete")
        self.assertIn("Atlanta Braves 4", analysis.live_score)

    def test_build_in_play_prompt_includes_health_grades_and_context(self):
        from sports.live_in_play import build_in_play_prompt
        game_data = {
            "away_team": "Atlanta Braves",
            "home_team": "Washington Nationals",
            "live_score_str": "Atlanta Braves 4 - Washington Nationals 2 (Top 5th)",
            "health_grades_text": "Atlanta Braves Health: 88.5, Washington Nationals Health: 72.1, Gap: +16.4 (Large Advantage Braves)",
        }
        prompt = build_in_play_prompt(game_data, self.snapshot)
        self.assertIn("This game is currently Atlanta Braves 4 - Washington Nationals 2 (Top 5th).", prompt)
        self.assertIn("Atlanta Braves Health: 88.5", prompt)
        self.assertIn("Full 5-Model Synthesis: Braves have edge.", prompt)
        self.assertIn("Super Grok / Fable Summary:", prompt)
        self.assertIn("DK: 70% cash", prompt)
        self.assertIn("evaluate if there are any LIVE bets that could have high expected VALUE/ROI", prompt)

    @patch("sports.live_in_play.run_live_in_play_analysis")
    def test_run_live_in_play_endpoint(self, mock_run):
        client = Client()
        client.force_login(self.user)
        url = reverse("run_live_in_play", args=[self.snapshot.id])
        response = client.post(
            url,
            data=json.dumps({"model": "claude_fable"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["provider"], "claude_fable")
        self.assertEqual(payload["provider_label"], "Claude Fable 5.1")
        self.assertEqual(payload["status"], "pending")

        # Verify status endpoint returns live in play payload
        status_url = reverse("analysis_status", args=[self.snapshot.id])
        status_res = client.get(status_url)
        self.assertEqual(status_res.status_code, 200)
        status_payload = status_res.json()
        self.assertIn("live_in_play_analyses", status_payload)
        self.assertEqual(len(status_payload["live_in_play_analyses"]), 1)
        self.assertEqual(status_payload["live_in_play_analyses"][0]["provider"], "claude_fable")

    @patch("sports.views.is_free_user", return_value=False)
    @patch("sports.analysis.fetch_game_context")
    def test_render_preview_analysis_page(self, mock_fetch, mock_free):
        mock_fetch.return_value = {
            "id": 987654,
            "sport": "MLB",
            "away_team": "Atlanta Braves",
            "home_team": "Washington Nationals",
            "date": "2026-09-02",
            "tickets": 100,
            "cash": 100,
        }
        client = Client()
        client.force_login(self.user)
        url = reverse("game_analysis_detail", args=[987654, "spread", "away"])
        res = client.get(url)
        content = res.content.decode("utf-8")
        self.assertIn("Run with live in-play context", content)
        self.assertIn("in-play-model-select", content)
        self.assertIn('value="claude_fable" selected>🎭 Claude Fable 5.1 (Default)', content)
        self.assertIn('value="deep_think">🧠 Gemini Deep Think', content)
        # When pregame (status is None or scheduled), controls are hidden with display: none
        self.assertIn('id="live-in-play-controls" style="display: none;', content)

        # When game is in-progress, controls are visible with display: inline-flex
        mock_fetch.return_value["status"] = "inprogress"
        res_live = client.get(url)
        content_live = res_live.content.decode("utf-8")
        self.assertIn('id="live-in-play-controls" style="display: inline-flex;', content_live)
        self.assertIn("⚡ Run with live in-play context", content_live)

        # When game is at halftime and no Deep Think task is running, in-play controls remain enabled
        mock_fetch.return_value["status"] = "halftime"
        mock_fetch.return_value["sport"] = "CFB"
        res_halftime = client.get(url)
        content_halftime = res_halftime.content.decode("utf-8")
        self.assertIn('id="live-in-play-controls" style="display: inline-flex;', content_halftime)
        self.assertIn("⚡ Run with live in-play context", content_halftime)
        self.assertNotIn("Deep Think in progress (Shared system)", content_halftime)

    def test_check_halftime_deep_think_in_progress(self):
        from sports.analysis import check_halftime_deep_think_in_progress
        from sports.models import LiveInPlayAnalysis

        # When no Deep Think task is actively running, returns False so users are not blocked
        self.assertFalse(check_halftime_deep_think_in_progress(101, game={"sport": "NFL", "status": "halftime"}))
        self.assertFalse(check_halftime_deep_think_in_progress(102, game={"sport": "CFB", "status": "halftime"}))
        self.assertFalse(check_halftime_deep_think_in_progress(103, game={"sport": "NBA", "status": "halftime"}))

        # Other sports or statuses do not indicate automated halftime Deep Think
        self.assertFalse(check_halftime_deep_think_in_progress(105, game={"sport": "MLB", "status": "halftime"}))
        self.assertFalse(check_halftime_deep_think_in_progress(106, game={"sport": "NFL", "status": "2nd Quarter"}))
        self.assertFalse(check_halftime_deep_think_in_progress(107, game={"sport": "NFL", "status": "final", "is_final": True}))

        # If second_half_deep_think_status == "running" on a snapshot, it is in progress
        snap = GameAnalysisSnapshot.objects.create(
            sports_data_id=888999,
            market="spread",
            pick="home",
            selection_text="Test @ Test",
            context_hash="hash888",
            second_half_deep_think_status=GameAnalysisSnapshot.SECOND_HALF_STATUS_RUNNING,
            second_half_deep_think_started_at=timezone.now(),
        )
        self.assertTrue(check_halftime_deep_think_in_progress(888999, game={"sport": "NFL", "status": "halftime"}, snapshot=snap))

        # If already completed with text, no longer in progress
        snap.second_half_deep_think_status = GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE
        snap.second_half_deep_think_text = "Completed Deep Think."
        snap.save()
        self.assertFalse(check_halftime_deep_think_in_progress(888999, game={"sport": "NFL", "status": "halftime"}, snapshot=snap))

        # If LiveInPlayAnalysis has deep_think pending or running
        live_task = LiveInPlayAnalysis.objects.create(
            snapshot=snap,
            sports_data_id=888999,
            provider=LiveInPlayAnalysis.PROVIDER_DEEP_THINK,
            status=LiveInPlayAnalysis.STATUS_RUNNING,
        )
        self.assertTrue(check_halftime_deep_think_in_progress(888999, game={"sport": "NFL", "status": "halftime"}, snapshot=snap))

    def test_is_game_in_progress_logic(self):
        from sports.analysis import is_game_in_progress

        self.assertFalse(is_game_in_progress(None))
        self.assertFalse(is_game_in_progress({}))
        self.assertFalse(is_game_in_progress({"status": "scheduled", "is_final": False}))
        self.assertFalse(is_game_in_progress({"status": "notstarted", "is_final": False}))
        self.assertFalse(is_game_in_progress({"status": None, "is_final": False}))
        self.assertFalse(is_game_in_progress({"status": "finished", "is_final": True}))
        self.assertFalse(is_game_in_progress({"status": "STATUS_FINAL", "is_final": True}))
        self.assertFalse(is_game_in_progress({"status": "inprogress", "is_final": True}))

        # Active in-progress states
        self.assertTrue(is_game_in_progress({"status": "inprogress", "is_final": False}))
        self.assertTrue(is_game_in_progress({"status": "STATUS_IN_PROGRESS", "is_final": False}))
        self.assertTrue(is_game_in_progress({"status": "live", "is_final": False}))
        self.assertTrue(is_game_in_progress({"status": "halftime", "is_final": False}))
        self.assertTrue(is_game_in_progress({"status": "3rd Quarter", "is_final": False}))
        self.assertTrue(is_game_in_progress({"status": "Top 5th", "is_final": False}))
        self.assertTrue(is_game_in_progress({"status": "delayed", "is_final": False, "away_score": 1, "home_score": 2}))
        # Game with points on board is in-progress even if status string was left as notstarted
        self.assertTrue(is_game_in_progress({"status": "notstarted", "is_final": False, "away_score": 45, "home_score": 14}))

    def test_resolve_spread_and_total_line_outliers(self):
        from sports.analysis import resolve_spread_line, resolve_total_line, selection_text

        # Spread outlier rejection (Pikkit alt line 24.5 vs DK 3.0 and close 3.5)
        corrupted_game = {
            "away_team": "LSU Tigers",
            "home_team": "Ole Miss Rebels",
            "close_spread_pk": 24.5,
            "line_spread_dk": 3.0,
            "close": 3.5,
        }
        self.assertEqual(resolve_spread_line(corrupted_game), 3.0)
        # Verify selection_text reflects the non-corrupted spread
        text_away = selection_text(corrupted_game, "spread", "away")
        self.assertIn("LSU Tigers (-3) Spread", text_away)
        self.assertNotIn("24.5", text_away)

        # Total outlier rejection (Pikkit alt line 31.5 vs DK 48.5)
        corrupted_total_game = {
            "away_team": "Team A",
            "home_team": "Team B",
            "close_total_pk": 31.5,
            "line_total_dk": 48.5,
            "close_t": 48.0,
        }
        self.assertEqual(resolve_total_line(corrupted_total_game), 48.5)
        text_over = selection_text(corrupted_total_game, "total", "over")
        self.assertIn("Over 48.5 Total", text_over)
        self.assertNotIn("31.5", text_over)

    @patch("sports.live_in_play.run_live_in_play_analysis")
    def test_run_live_in_play_default_model(self, mock_run):
        client = Client()
        client.force_login(self.user)
        url = reverse("run_live_in_play", args=[self.snapshot.id])
        response = client.post(
            url,
            data=json.dumps({}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["provider"], "claude_fable")
        self.assertEqual(payload["provider_label"], "Claude Fable 5.1")

    def test_delete_analysis_snapshot_admin(self):
        admin = User.objects.create_superuser(username="admin_test", password="password", email="admin2@example.com")
        client = Client()
        client.force_login(admin)
        url = reverse("delete_analysis_snapshot", args=[self.snapshot.id])
        res = client.post(url, HTTP_ACCEPT="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["ok"])
        self.assertFalse(GameAnalysisSnapshot.objects.filter(id=self.snapshot.id).exists())

    def test_delete_analysis_snapshot_non_admin_forbidden(self):
        client = Client()
        client.force_login(self.user)
        url = reverse("delete_analysis_snapshot", args=[self.snapshot.id])
        res = client.post(url, HTTP_ACCEPT="application/json")
        self.assertEqual(res.status_code, 403)
        self.assertTrue(GameAnalysisSnapshot.objects.filter(id=self.snapshot.id).exists())

    def test_delete_live_in_play_single_admin(self):
        from sports.models import LiveInPlayAnalysis
        admin = User.objects.create_superuser(username="admin_test2", password="password", email="admin3@example.com")
        lip = LiveInPlayAnalysis.objects.create(sports_data_id=987654, provider="deep_think")
        client = Client()
        client.force_login(admin)
        url = reverse("delete_live_in_play_item", args=[lip.id])
        res = client.post(url, HTTP_ACCEPT="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(LiveInPlayAnalysis.objects.filter(id=lip.id).exists())

    def test_delete_live_in_play_all_admin(self):
        from sports.models import LiveInPlayAnalysis
        admin = User.objects.create_superuser(username="admin_test3", password="password", email="admin4@example.com")
        LiveInPlayAnalysis.objects.create(sports_data_id=987654, provider="deep_think")
        LiveInPlayAnalysis.objects.create(sports_data_id=987654, provider="gemini_38")
        client = Client()
        client.force_login(admin)
        url = reverse("delete_all_live_in_play_game", args=[987654])
        res = client.post(url, HTTP_ACCEPT="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(LiveInPlayAnalysis.objects.filter(sports_data_id=987654).exists())


class PikkitTeamMatchingTestCase(TestCase):
    def test_pikkit_mlb_abbreviation_matching(self):
        from pikkit_probe_event_range import find_matching_dk_game, team_tokens_match, resolve_team_alias

        # Test alias resolution
        self.assertEqual(resolve_team_alias("SFO", "MLB"), "San Francisco Giants")
        self.assertEqual(resolve_team_alias("PIT", "MLB"), "Pittsburgh Pirates")
        self.assertEqual(resolve_team_alias("CWS", "MLB"), "Chicago White Sox")
        self.assertEqual(resolve_team_alias("OAK", "MLB"), "Oakland Athletics")

        # Test token matching
        self.assertTrue(team_tokens_match("San Francisco Giants", "San Francisco Giants"))
        self.assertTrue(team_tokens_match("Oakland Athletics", "Athletics"))
        self.assertTrue(team_tokens_match("Chicago White Sox", "Chicago White Sox"))

        # Test mock cursor matching
        class MockCursor:
            def __init__(self):
                self._query = None
                self._params = None

            def execute(self, query, params=None):
                self._query = query
                self._params = params

            def fetchone(self):
                return None

            def fetchall(self):
                # Returns: id, away_team, home_team, date, sport, pk_id
                import datetime
                return [
                    (101, "SFO", "PIT", datetime.datetime(2026, 9, 3, 12, 35), "MLB", None),
                    (102, "TOR", "CLE", datetime.datetime(2026, 9, 3, 13, 10), "MLB", None),
                    (103, "OAK", "SEA", datetime.datetime(2026, 9, 3, 21, 40), "MLB", None),
                ]

        mock_cur = MockCursor()

        parsed_sfo = {
            "away_team": "San Francisco Giants",
            "home_team": "Pittsburgh Pirates",
            "game_date": "2026-09-03 12:35:00",
            "sport": "MLB",
            "pk_id": "pk_sfo_1"
        }
        cid, a, h = find_matching_dk_game(mock_cur, parsed_sfo, translations={})
        self.assertEqual(cid, 101)
        self.assertEqual(a, "SFO")
        self.assertEqual(h, "PIT")

        parsed_oak = {
            "away_team": "Athletics",
            "home_team": "Seattle Mariners",
            "game_date": "2026-09-03 21:40:00",
            "sport": "MLB",
            "pk_id": "pk_oak_1"
        }
        cid_oak, a_oak, h_oak = find_matching_dk_game(mock_cur, parsed_oak, translations={})
        self.assertEqual(cid_oak, 103)
        self.assertEqual(a_oak, "OAK")
        self.assertEqual(h_oak, "SEA")


class DKHomeLinesTestCase(TestCase):
    def test_extract_dk_home_lines(self):
        from dk_splits_db import extract_dk_home_lines

        class MockTD:
            def __init__(self, text):
                self.text = text

        # Away: Colorado (+6.5, 50.5, +195)
        # Home: Georgia Tech (-6.5, 50.5, -195)
        away_data = [
            MockTD(""), MockTD("Colorado"), MockTD("+6.5 -110"), MockTD("20%"), MockTD("30%"),
            MockTD("50.5"), MockTD("40%"), MockTD("50%"), MockTD("+195"), MockTD("60%"), MockTD("70%")
        ]
        home_data = [
            MockTD(""), MockTD("Georgia Tech"), MockTD("-6.5 -110"), MockTD("80%"), MockTD("70%"),
            MockTD("50.5"), MockTD("60%"), MockTD("50%"), MockTD("-195"), MockTD("40%"), MockTD("30%")
        ]

        sp, tot, ml = extract_dk_home_lines(away_data, home_data)
        self.assertEqual(sp, -6.5)
        self.assertEqual(tot, 50.5)
        self.assertEqual(ml, -195.0)

        # Test fallback when home line is missing
        home_missing = [MockTD(""), MockTD("Georgia Tech"), MockTD("-"), MockTD(""), MockTD(""), MockTD("-"), MockTD(""), MockTD(""), MockTD("-")]
        sp_fb, tot_fb, ml_fb = extract_dk_home_lines(away_data, home_missing)
        self.assertEqual(sp_fb, -6.5)
        self.assertEqual(tot_fb, 50.5)
        self.assertEqual(ml_fb, -215.0)

    def test_resolve_game_moneyline_odds(self):
        from sports.board import _resolve_game_moneyline_odds

        # Game with Georgia Tech -195 home
        row = {
            "raw": {
                "line_moneyline_dk": -195.0,
                "close_ml_pk": None,
                "close_ml": None,
            }
        }
        away_odds, home_odds = _resolve_game_moneyline_odds(row)
        self.assertEqual(home_odds, -195.0)
        self.assertEqual(away_odds, 175.0)

    def test_implied_team_totals_home_spread(self):
        from splits_helper import calculate_implied_team_totals

        # Total: 50.5, Georgia Tech favored by 6.5 (home spread = -6.5)
        context = {
            "line_total_dk": 50.5,
            "line_spread_dk": -6.5,
        }
        away_tt, home_tt = calculate_implied_team_totals(context)
        self.assertEqual(home_tt, 28.5)
        self.assertEqual(away_tt, 22.0)

    def test_selection_text_away_moneyline_10pct_vig(self):
        from sports.analysis import selection_text

        game = {
            "away_team": "Colorado Buffaloes",
            "home_team": "Georgia Tech Yellow Jackets",
            "close_ml_pk": -195.0,
        }
        # Home selection
        self.assertEqual(
            selection_text(game, "moneyline", "home"),
            "Colorado Buffaloes @ Georgia Tech Yellow Jackets - Georgia Tech Yellow Jackets (-195) Moneyline"
        )
        # Away selection with 10% vig (-195 -> +175)
        self.assertEqual(
            selection_text(game, "moneyline", "away"),
            "Colorado Buffaloes @ Georgia Tech Yellow Jackets - Colorado Buffaloes (+175) Moneyline"
        )

    def test_impute_three_way_soccer_moneyline(self):
        from sports.board import impute_three_way_soccer_moneyline, _resolve_game_moneyline_odds
        from sports.analysis import selection_text

        # Test 1: Home Favorite -150 -> Away should be positive odds around +340 (3-way with draw), NOT +135
        away_ml = impute_three_way_soccer_moneyline(-150.0)
        self.assertEqual(away_ml, 340.0)

        # Test 2: Home Underdog +200 -> Away should be around +120 (3-way with draw), NOT -220
        away_ml_dog = impute_three_way_soccer_moneyline(200.0)
        self.assertEqual(away_ml_dog, 120.0)

        # Test 3: Home Heavy Underdog +320 -> Away is favorite around -135
        away_ml_fav = impute_three_way_soccer_moneyline(320.0)
        self.assertEqual(away_ml_fav, -135.0)

        # Test 4: _resolve_game_moneyline_odds for SOC sport
        soc_row = {
            "raw": {
                "sport": "SOC",
                "line_moneyline_dk": 200.0,
            }
        }
        away_odds, home_odds = _resolve_game_moneyline_odds(soc_row)
        self.assertEqual(home_odds, 200.0)
        self.assertEqual(away_odds, 120.0)

        # Test 5: selection_text with SOC sport imputes 3-way line for away team
        soc_game = {
            "sport": "SOC",
            "away_team": "Senegal",
            "home_team": "Mozambique",
            "line_moneyline_dk": 700.0,
        }
        # Home selection
        self.assertEqual(
            selection_text(soc_game, "moneyline", "home"),
            "Senegal @ Mozambique - Mozambique (+700) Moneyline"
        )
        # Away selection: 3-way imputed odds (-245), not 2-way (-770)
        self.assertEqual(
            selection_text(soc_game, "moneyline", "away"),
            "Senegal @ Mozambique - Senegal (-245) Moneyline"
        )

        # Test 6: format_alert_pick_instruction for soccer road team 3-way line
        from check_starting_soon_alerts import format_alert_pick_instruction
        inst_home = format_alert_pick_instruction("moneyline", "home", "Mozambique", "Senegal", raw_game=soc_game, sport_prefix="SOC")
        self.assertEqual(inst_home, "Take Mozambique (+700) ML against")

        inst_away = format_alert_pick_instruction("moneyline", "away", "Mozambique", "Senegal", raw_game=soc_game, sport_prefix="SOC")
        self.assertEqual(inst_away, "Take Senegal (-245) ML against")

        # Test 7: format_alert_pick_instruction for soccer where home is favorite -150
        soc_fav = {"sport": "SOC", "line_moneyline_dk": -150.0}
        inst_fav_away = format_alert_pick_instruction("moneyline", "away", "Arsenal", "Chelsea", raw_game=soc_fav, sport_prefix="SOC")
        self.assertEqual(inst_fav_away, "Take Chelsea (+340) ML against")

        # Test 8: is_actionable_game for soccer with ML gap >= 25 (exempt from Pikkit and volume requirements)
        from sports.board import is_actionable_game, normalize_board_row
        now_dt = datetime.now()
        soc_board_raw = {
            "id": 9999,
            "sport": "SOC",
            "home_team": "Algeria",
            "away_team": "Zambia",
            "date": now_dt + timedelta(minutes=15),
            "line_moneyline_dk": -200.0,
            "tickets_dk_ml": 20,
            "cash_dk_ml": 55,  # gap = +35 >= 25
            "pk_id": None,
            "wager_sum": None,
        }
        soc_norm = normalize_board_row(soc_board_raw)
        self.assertTrue(is_actionable_game(soc_norm, window_minutes=30, now=now_dt))

        # Test 9: is_actionable_game and qualifying_candidates for soccer with Spread gap >= 25
        from sports.auto_alerts import qualifying_candidates
        soc_spread_raw = {
            "id": 9998,
            "sport": "SOC",
            "home_team": "Spain",
            "away_team": "Croatia",
            "date": now_dt + timedelta(minutes=15),
            "line_spread_dk": -2.0,
            "tickets_dk": 67,
            "cash_dk": 98,  # gap = -31 (away) >= 25
            "pk_id": None,
            "wager_sum": None,
        }
        soc_sp_norm = normalize_board_row(soc_spread_raw)
        self.assertTrue(is_actionable_game(soc_sp_norm, window_minutes=30, now=now_dt))
        cands_sp = qualifying_candidates(soc_spread_raw)
        self.assertTrue(any(c.market == "spread" and abs(c.combined_gap) >= 25 for c in cands_sp))

        # Test 10: is_actionable_game and qualifying_candidates for soccer with Total gap >= 25
        soc_tot_raw = {
            "id": 9997,
            "sport": "SOC",
            "home_team": "Turkey",
            "away_team": "Italy",
            "date": now_dt + timedelta(minutes=15),
            "line_total_dk": 3.0,
            "tickets_dk_t": 67,
            "cash_dk_t": 100,  # gap = +33 (over) >= 25
            "pk_id": None,
            "wager_sum": None,
        }
        soc_tot_norm = normalize_board_row(soc_tot_raw)
        self.assertTrue(is_actionable_game(soc_tot_norm, window_minutes=30, now=now_dt))
        cands_tot = qualifying_candidates(soc_tot_raw)
        self.assertTrue(any(c.market == "total" and abs(c.combined_gap) >= 25 for c in cands_tot))


class ParallelModelExecutionTests(TestCase):
    def test_provider_cli_mapping(self):
        from sports.analysis import PROVIDER_CLI_MAP
        self.assertEqual(PROVIDER_CLI_MAP.get("openai"), "codex")
        self.assertEqual(PROVIDER_CLI_MAP.get("claude"), "claude")
        self.assertEqual(PROVIDER_CLI_MAP.get("grok"), "grok")
        self.assertEqual(PROVIDER_CLI_MAP.get("gemini"), "agy")
        self.assertEqual(PROVIDER_CLI_MAP.get("gpt_oss"), "agy")

    def test_agy_execution_lock_context(self):
        from sports.analysis import agy_execution_lock
        with agy_execution_lock():
            pass  # Successfully acquired and released

    @patch("sports.analysis.run_attempt")
    def test_run_attempts_executes_concurrently_in_threads(self, mock_run_attempt):
        import time
        import threading
        from sports.analysis import run_attempts

        active_threads = []
        max_concurrent = [0]
        lock = threading.Lock()

        def slow_run_attempt(attempt_id):
            with lock:
                active_threads.append(attempt_id)
                if len(active_threads) > max_concurrent[0]:
                    max_concurrent[0] = len(active_threads)
            time.sleep(0.05)
            with lock:
                active_threads.remove(attempt_id)

        mock_run_attempt.side_effect = slow_run_attempt

        run_attempts([101, 102, 103, 104])

        self.assertEqual(mock_run_attempt.call_count, 4)
        # Concurrency should be > 1 since run_attempts executes in parallel threads
        self.assertGreater(max_concurrent[0], 1)

    def test_claude_fable_robust_json_parsing(self):
        import importlib.util
        from pathlib import Path
        repo_dir = Path(settings.BASE_DIR).resolve().parent
        fable_path = repo_dir / "claude" / "claude-fable.py"
        spec = importlib.util.spec_from_file_location("claude_fable", str(fable_path))
        cf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cf)

        # Output with conversational preamble, sources, JSON, and footer
        sample = (
            "t +175 it's roughly -5% to -13% EV and is strictly dominated.\n\n"
            "**Sources:** [CFN](https://example.com)\n\n"
            "```json\n"
            "{\n"
            '  "analysis": "Correct side, wrong price. Colorado live dog.",\n'
            '  "prediction_value": 4.2,\n'
            '  "confidence": "confident",\n'
            '  "supporting_factors": ["Point 1", "Point 2"],\n'
            '  "keyword": ""\n'
            "}\n"
            "```\n\n"
            "Confidence: confident\n"
            "Prediction Value: 4.2/10\n"
        )
        pred = cf.extract_prediction_or_fallback(sample)
        self.assertIsNotNone(pred)
        self.assertEqual(pred["prediction_value"], 4.2)
        self.assertEqual(pred["confidence"], "confident")
        self.assertEqual(len(pred["supporting_factors"]), 2)

        resp = cf.build_response_text(pred)
        self.assertIn("Confidence: confident", resp)
        self.assertIn("Prediction Value: 4.2/10", resp)


class PublicPaidUserTests(TestCase):
    def setUp(self):
        from .models import UserProfile
        self.client = Client()
        self.public_paid_user = User.objects.create_user(username="publicuser", password="secretpassword")
        self.public_profile = self.public_paid_user.profile
        self.public_profile.role = "PUBLIC_PAID"
        self.public_profile.save()

        self.free_user = User.objects.create_user(username="freeuser", password="secretpassword")
        self.free_profile = self.free_user.profile

        self.vip_user = User.objects.create_user(username="vipuser", password="secretpassword")
        self.vip_profile = self.vip_user.profile
        self.vip_profile.role = "VIP"
        self.vip_profile.save()

        self.admin_user = User.objects.create_superuser(username="adminuser", password="secretpassword", email="admin@example.com")
        self.admin_profile = self.admin_user.profile
        self.admin_profile.role = "ADMIN"
        self.admin_profile.save()

    def test_public_paid_role_model(self):
        from .models import UserProfile
        self.assertEqual(self.public_profile.role, "PUBLIC_PAID")
        self.assertIn(("PUBLIC_PAID", "Public-Paid"), UserProfile.ROLE_CHOICES)

    def test_user_role_context_processor(self):
        from django.test import RequestFactory
        from .context_processors import user_role

        factory = RequestFactory()

        # 1. Free user on public. host shows regular free view (not public-paid unless status is public-paid)
        req1 = factory.get("/", HTTP_HOST="public.gpt-bet.com")
        req1.user = self.free_user
        ctx1 = user_role(req1)
        self.assertFalse(ctx1["is_public_paid"])
        self.assertTrue(ctx1["is_free"])
        self.assertEqual(ctx1["user_role"], "FREE")
        self.assertTrue(ctx1["is_public_host"])

        # 1b. Public paid user on public. host gets public-paid view
        req1b = factory.get("/", HTTP_HOST="public.gpt-bet.com")
        req1b.user = self.public_paid_user
        ctx1b = user_role(req1b)
        self.assertTrue(ctx1b["is_public_paid"])
        self.assertFalse(ctx1b["is_free"])
        self.assertEqual(ctx1b["user_role"], "PUBLIC_PAID")
        self.assertTrue(ctx1b["is_public_host"])

        # 2. PUBLIC_PAID user role
        req2 = factory.get("/", HTTP_HOST="gpt-bet.com")
        req2.user = self.public_paid_user
        ctx2 = user_role(req2)
        self.assertTrue(ctx2["is_public_paid"])
        self.assertFalse(ctx2["is_public_host"])

        # 3. Admin previewing public_paid
        req3 = factory.get("/?preview=public_paid", HTTP_HOST="gpt-bet.com")
        req3.user = self.admin_user
        ctx3 = user_role(req3)
        self.assertTrue(ctx3["is_public_paid"])
        self.assertTrue(ctx3["is_public_paid_preview"])

        # 4. Standard free user on regular host
        req4 = factory.get("/", HTTP_HOST="gpt-bet.com")
        req4.user = self.free_user
        ctx4 = user_role(req4)
        self.assertFalse(ctx4["is_public_paid"])
        self.assertTrue(ctx4["is_free"])

        # 5. VIP user on regular host
        req5 = factory.get("/", HTTP_HOST="gpt-bet.com")
        req5.user = self.vip_user
        ctx5 = user_role(req5)
        self.assertFalse(ctx5["is_public_paid"])
        self.assertTrue(ctx5["is_vip"])

    def test_is_free_user_helper(self):
        from django.test import RequestFactory
        from .views import is_free_user

        factory = RequestFactory()

        # PUBLIC_PAID user is not blocked as a free user
        req1 = factory.get("/")
        req1.user = self.public_paid_user
        self.assertFalse(is_free_user(self.public_paid_user, req1))

        # Free user on regular domain IS blocked
        req2 = factory.get("/")
        req2.user = self.free_user
        self.assertTrue(is_free_user(self.free_user, req2))

        # Free user on public. subdomain IS still blocked as free user because they don't have free-paid status yet
        req3 = factory.get("/", HTTP_HOST="public.gpt-bet.com")
        req3.user = self.free_user
        self.assertTrue(is_free_user(self.free_user, req3))

        # PUBLIC_PAID user on public. subdomain is not blocked as a free user
        req4 = factory.get("/", HTTP_HOST="public.gpt-bet.com")
        req4.user = self.public_paid_user
        self.assertFalse(is_free_user(self.public_paid_user, req4))

    def test_nfl_subdomain_default_routing(self):
        from django.contrib.auth.models import AnonymousUser
        from django.test import RequestFactory
        from .views import root_redirect, board

        factory = RequestFactory()

        # 1. Unauthenticated visitor to nfl.gpt-bet.com root is redirected to login with NFL default next param
        req_unauth = factory.get("/", HTTP_HOST="nfl.gpt-bet.com")
        req_unauth.user = AnonymousUser()
        res_unauth = root_redirect(req_unauth)
        self.assertEqual(res_unauth.status_code, 302)
        self.assertIn("/accounts/login/?next=", res_unauth.url)
        self.assertIn("date%3Dnfl_week", res_unauth.url)
        self.assertIn("sport%3DNFL", res_unauth.url)

        # 2. Authenticated user to nfl.gpt-bet.com root is redirected to /betsy/?date=nfl_week&sport=NFL
        req_auth = factory.get("/", HTTP_HOST="nfl.gpt-bet.com")
        req_auth.user = self.vip_user
        res_auth = root_redirect(req_auth)
        self.assertEqual(res_auth.status_code, 302)
        self.assertEqual(res_auth.url, "/betsy/?date=nfl_week&sport=NFL")

        # 3. Unauthenticated request to /betsy/ is redirected to login via @login_required
        req_board_unauth = factory.get("/betsy/", HTTP_HOST="nfl.gpt-bet.com")
        req_board_unauth.user = AnonymousUser()
        res_board_unauth = board(req_board_unauth)
        self.assertEqual(res_board_unauth.status_code, 302)
        self.assertIn("/accounts/login/", res_board_unauth.url)

        # 4. Authenticated request to /betsy/ on nfl. host renders NFL Week slate
        req_board = factory.get("/betsy/", HTTP_HOST="nfl.gpt-bet.com")
        req_board.user = self.vip_user
        res_board = board(req_board)
        self.assertEqual(res_board.status_code, 200)
        content = res_board.content.decode("utf-8")
        self.assertIn('<option value="nfl_week" selected>', content)
        self.assertIn('data-sport="NFL"', content)
        self.assertNotIn('<option value="nfl_thu_sun"', content)

    def test_cross_subdomain_session_middleware(self):
        from django.http import HttpResponse
        from django.test import RequestFactory
        from .middleware import CrossSubdomainSessionMiddleware
        from django.conf import settings

        factory = RequestFactory()

        def dummy_view(request):
            res = HttpResponse("OK")
            res.set_cookie(settings.SESSION_COOKIE_NAME, "testsession123")
            res.set_cookie(settings.CSRF_COOKIE_NAME, "testcsrf456")
            return res

        middleware = CrossSubdomainSessionMiddleware(dummy_view)

        # 1. Request on betsy.gpt-bet.com scopes session cookie to .gpt-bet.com, leaves CSRF host-only
        req_betsy = factory.get("/", HTTP_HOST="betsy.gpt-bet.com")
        res_betsy = middleware(req_betsy)
        self.assertEqual(res_betsy.cookies[settings.SESSION_COOKIE_NAME]["domain"], ".gpt-bet.com")
        self.assertEqual(res_betsy.cookies[settings.CSRF_COOKIE_NAME]["domain"], "")

        # 2. Request on nfl.gpt-bet.com scopes session cookie to .gpt-bet.com, leaves CSRF host-only
        req_nfl = factory.get("/", HTTP_HOST="nfl.gpt-bet.com")
        res_nfl = middleware(req_nfl)
        self.assertEqual(res_nfl.cookies[settings.SESSION_COOKIE_NAME]["domain"], ".gpt-bet.com")
        self.assertEqual(res_nfl.cookies[settings.CSRF_COOKIE_NAME]["domain"], "")

        # 3. Request on testserver / localhost leaves domain untouched (host-only)
        req_local = factory.get("/", HTTP_HOST="testserver")
        res_local = middleware(req_local)
        self.assertEqual(res_local.cookies[settings.SESSION_COOKIE_NAME]["domain"], "")
        self.assertEqual(res_local.cookies[settings.CSRF_COOKIE_NAME]["domain"], "")

        # 4. Inbound request with existing sessionid cookie gets re-issued with .gpt-bet.com domain
        # and purges any domain-scoped CSRF cookie
        def empty_view(request):
            return HttpResponse("No cookie set")

        middleware_reissue = CrossSubdomainSessionMiddleware(empty_view)
        req_existing = factory.get("/", HTTP_HOST="betsy.gpt-bet.com")
        req_existing.COOKIES[settings.SESSION_COOKIE_NAME] = "existingsession789"
        res_existing = middleware_reissue(req_existing)
        self.assertIn(settings.SESSION_COOKIE_NAME, res_existing.cookies)
        self.assertEqual(res_existing.cookies[settings.SESSION_COOKIE_NAME].value, "existingsession789")
        self.assertEqual(res_existing.cookies[settings.SESSION_COOKIE_NAME]["domain"], ".gpt-bet.com")
        self.assertIn(settings.CSRF_COOKIE_NAME, res_existing.cookies)
        self.assertEqual(res_existing.cookies[settings.CSRF_COOKIE_NAME]["domain"], ".gpt-bet.com")
        self.assertEqual(res_existing.cookies[settings.CSRF_COOKIE_NAME]["max-age"], 0)

    def test_update_consensus_api(self):
        from .models import ConsensusPrediction
        url = reverse("consensus_update")

        # 1. Unauthenticated request returns 401 JSON with login_url
        anon_client = Client(enforce_csrf_checks=True)
        res_anon = anon_client.post(
            url,
            data=json.dumps({"sports_data_id": 1, "market": "spread", "pick": "home"}),
            content_type="application/json",
        )
        self.assertEqual(res_anon.status_code, 401)
        data_anon = res_anon.json()
        self.assertFalse(data_anon["ok"])
        self.assertIn("login_url", data_anon)

        # 2. Authenticated request succeeds even without CSRF header (csrf_exempt)
        user = User.objects.create_user(username="consensustester", password="password123")
        auth_client = Client(enforce_csrf_checks=True)
        auth_client.force_login(user)

        with patch("sports.views.sports_data_exists", return_value=True):
            res_auth = auth_client.post(
                url,
                data=json.dumps({"sports_data_id": 9999, "market": "spread", "pick": "home"}),
                content_type="application/json",
            )
        self.assertEqual(res_auth.status_code, 200)
        data_auth = res_auth.json()
        self.assertTrue(data_auth["ok"])
        self.assertEqual(data_auth["pick"], "home")
        self.assertIn("detail_url", data_auth)

    def test_sanitize_board_row_for_public(self):
        from .board import sanitize_board_row_for_public, normalize_board_row

        raw = {
            "id": 99,
            "sport": "MLB",
            "away_team": "Yankees",
            "home_team": "Red Sox",
            "tickets_dk": 60,
            "cash_dk": 40,
            "tickets_circa": 45,
            "cash_circa": 55,
            "tickets_pk": 50,
            "cash_pk": 50,
            "tickets_sbd": 52,
            "cash_sbd": 48,
            "tickets_pp": 65,
            "cash_pp": 35,
            "away_health_score": 93.4,
            "home_health_score": 75.2,
            "health_gap": 18.2,
            "health_gap_delta": "+18.2 pts (Yankees)",
            "vsin_count": 3,
            "total_wagered_pk": 12500.0,
            "num_bets_pk": 42,
            "source_badges": ["DK", "Circa", "Pikkit", "SBD"],
        }
        row = normalize_board_row(raw)
        row["source_badges"] = ["DK", "Circa", "Pikkit", "SBD"]
        row["away_health_score"] = 93.4
        row["home_health_score"] = 75.2
        row["health_gap_delta"] = "+18.2 pts (Yankees)"
        row["vsin_count"] = 3
        row["markets"][0]["dt_leaf_title"] = "NBA Pikkit Cash vs PlayerProps Tickets"
        row["markets"][0]["dt_leaf_badge"] = "🌳 🎯 NBA PK vs PP Public"
        row["markets"][0]["combined_badge"] = "🌳 🎯 NBA PK vs PP Public (69% Win, +32% ROI)"

        sanitized = sanitize_board_row_for_public(row)

        # Source badges cleared
        self.assertEqual(sanitized["source_badges"], [])
        self.assertEqual(sanitized["vsin_count"], 0)
        self.assertEqual(sanitized["total_wagered_pk"], "-")

        # Health categories
        self.assertEqual(sanitized["away_health_score"], "Healthy")
        self.assertEqual(sanitized["away_health_class"], "health-green")
        self.assertEqual(sanitized["home_health_score"], "Devastated")
        self.assertEqual(sanitized["health_gap_delta"], "Advantage (Yankees)")
        self.assertEqual(sanitized["health_gap_label"], "Health Advantage (Yankees)")

        # Market sources sanitization
        for m in sanitized["markets"]:
            for s in m["sources"]:
                self.assertNotIn("DraftKings", s["label"])
                self.assertNotIn("Circa", s["label"])
                self.assertNotIn("Pikkit", s["label"])
                self.assertNotIn("SBD", s["label"])
                self.assertNotIn("PlayerProps", s["label"])
                self.assertIn(s["label"], ["Public Book 1", "Sharp Book 1", "Public Syndicate Data", "Small Stakes Book 1", "Recreational Public Book 2"])
        self.assertNotIn("PlayerProps", sanitized["markets"][0]["dt_leaf_title"])
        self.assertIn("Recreational Public Book 2", sanitized["markets"][0]["dt_leaf_title"])
        self.assertIn("Recreational Public Book 2", sanitized["markets"][0]["dt_leaf_badge"])
        self.assertIn("Recreational Public Book 2", sanitized["markets"][0]["combined_badge"])

    def test_protected_endpoints_redirect_for_public_paid(self):
        self.client.force_login(self.public_paid_user)

        # vsin_picks redirects to public_glossary
        resp_vsin = self.client.get(reverse("vsin_picks"))
        self.assertEqual(resp_vsin.status_code, 302)
        self.assertEqual(resp_vsin.url, reverse("public_glossary"))

        # decision_tree_glossary redirects to public_glossary
        resp_dt = self.client.get(reverse("decision_tree_glossary"))
        self.assertEqual(resp_dt.status_code, 302)
        self.assertEqual(resp_dt.url, reverse("public_glossary"))

        # analysis_queue redirects to board
        resp_queue = self.client.get(reverse("analysis_queue"))
        self.assertEqual(resp_queue.status_code, 302)
        self.assertEqual(resp_queue.url, reverse("board"))

        # board_historical redirects to betsy_picks
        resp_hist = self.client.get(reverse("board_historical"))
        self.assertEqual(resp_hist.status_code, 302)
        self.assertEqual(resp_hist.url, reverse("betsy_picks"))

        # board_historical_beta redirects to betsy_picks
        resp_beta = self.client.get(reverse("board_historical_beta"))
        self.assertEqual(resp_beta.status_code, 302)
        self.assertEqual(resp_beta.url, reverse("betsy_picks"))

    def test_public_paid_login_redirect_and_root_redirect(self):
        # 1. Public-paid login without next defaults to Betsy's Picks
        self.client.logout()
        resp_login = self.client.post(reverse("login"), {
            "username": "publicuser",
            "password": "secretpassword",
        })
        self.assertEqual(resp_login.status_code, 302)
        self.assertEqual(resp_login.url, reverse("betsy_picks"))

        # 2. Public-paid login with next=/betsy/ or / redirects to Betsy's Picks
        self.client.logout()
        resp_login_next = self.client.post(reverse("login") + "?next=" + reverse("board"), {
            "username": "publicuser",
            "password": "secretpassword",
        })
        self.assertEqual(resp_login_next.status_code, 302)
        self.assertEqual(resp_login_next.url, reverse("betsy_picks"))

        # 3. Public-paid login with specific custom destination (glossary) respects it
        self.client.logout()
        resp_login_glossary = self.client.post(reverse("login") + "?next=" + reverse("public_glossary"), {
            "username": "publicuser",
            "password": "secretpassword",
        })
        self.assertEqual(resp_login_glossary.status_code, 302)
        self.assertEqual(resp_login_glossary.url, reverse("public_glossary"))

        # 4. VIP user login without next defaults to Board
        self.client.logout()
        resp_vip_login = self.client.post(reverse("login"), {
            "username": "vipuser",
            "password": "secretpassword",
        })
        self.assertEqual(resp_vip_login.status_code, 302)
        self.assertEqual(resp_vip_login.url, reverse("board"))

        # 5. Root URL / redirects public-paid user to Betsy's Picks
        self.client.force_login(self.public_paid_user)
        resp_root_pub = self.client.get("/")
        self.assertEqual(resp_root_pub.status_code, 302)
        self.assertEqual(resp_root_pub.url, reverse("betsy_picks"))

        # 6. Root URL / redirects VIP user to Board
        self.client.force_login(self.vip_user)
        resp_root_vip = self.client.get("/")
        self.assertEqual(resp_root_vip.status_code, 302)
        self.assertEqual(resp_root_vip.url, reverse("board"))

    def test_public_paid_navbar_excludes_historical_board(self):
        from .context_processors import set_betsy_picks_visible
        # By default Betsy's Picks is hidden
        set_betsy_picks_visible(False, persist=False)
        self.client.force_login(self.public_paid_user)
        resp_board = self.client.get(reverse("board"))
        self.assertEqual(resp_board.status_code, 200)
        self.assertNotIn("🎯 <span>Betsy's Picks</span>", resp_board.content.decode("utf-8"))
        self.assertNotIn("Historical Board", resp_board.content.decode("utf-8"))

        # When unhidden via Admin Tools, Public-paid user sees Betsy's Picks in navbar and NOT Historical Board
        set_betsy_picks_visible(True, persist=False)
        try:
            resp = self.client.get(reverse("betsy_picks"))
            self.assertEqual(resp.status_code, 200)
            content = resp.content.decode("utf-8")
            self.assertIn("🎯 <span>Betsy's Picks</span>", content)
            self.assertNotIn("Historical Board", content)
        finally:
            set_betsy_picks_visible(False, persist=False)

        # VIP user sees Historical Board in navbar
        self.client.force_login(self.vip_user)
        resp_vip = self.client.get(reverse("board"))
        self.assertEqual(resp_vip.status_code, 200)
        content_vip = resp_vip.content.decode("utf-8")
        self.assertIn("Historical Board", content_vip)

    def test_public_glossary_view(self):
        # 1. Public-paid user can access
        self.client.force_login(self.public_paid_user)
        resp = self.client.get(reverse("public_glossary"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")

        # Contains required accuracy quote
        self.assertIn("AI MoE scores of 7.75 or better have achieved over 70% accuracy", content)
        self.assertIn("Public Book 1", content)
        self.assertIn("Sharp Book 1", content)
        self.assertIn("Public Syndicate Data", content)
        self.assertIn("Small Stakes Book 1", content)
        self.assertIn("Recreational Public Book 2", content)
        self.assertNotIn("PlayerProps", content)
        self.assertIn("Healthy", content)
        self.assertIn("Unhealthy", content)
        self.assertIn("Devastated", content)

        # 2. Public host access allows view
        self.client.logout()
        resp_host = self.client.get(reverse("public_glossary"), HTTP_HOST="public.gpt-bet.com")
        self.assertEqual(resp_host.status_code, 200)

        # 3. Preview public_paid allows view
        self.client.force_login(self.admin_user)
        resp_prev = self.client.get(reverse("public_glossary") + "?preview=public_paid")
        self.assertEqual(resp_prev.status_code, 200)

        # 4. Standard admin user without preview can view
        resp_admin = self.client.get(reverse("public_glossary"))
        self.assertEqual(resp_admin.status_code, 200)

        # 5. VIP user is redirected to decision_tree_glossary
        self.client.force_login(self.vip_user)
        resp_vip = self.client.get(reverse("public_glossary"))
        self.assertEqual(resp_vip.status_code, 302)
        self.assertEqual(resp_vip.url, reverse("decision_tree_glossary"))

        # 6. Admin previewing VIP is redirected to decision_tree_glossary
        self.client.force_login(self.admin_user)
        resp_admin_vip = self.client.get(reverse("public_glossary") + "?preview=vip")
        self.assertEqual(resp_admin_vip.status_code, 302)
        self.assertEqual(resp_admin_vip.url, reverse("decision_tree_glossary"))

        # 7. Free user is served beta access page
        self.client.force_login(self.free_user)
        resp_free = self.client.get(reverse("public_glossary"))
        self.assertEqual(resp_free.status_code, 200)
        self.assertTemplateUsed(resp_free, "sports/beta_access.html")

        # 8. Anonymous user on standard host is served beta access page
        self.client.logout()
        resp_anon = self.client.get(reverse("public_glossary"))
        self.assertEqual(resp_anon.status_code, 200)
        self.assertTemplateUsed(resp_anon, "sports/beta_access.html")

        # 9. Admin previewing free is served beta access page
        self.client.force_login(self.admin_user)
        resp_admin_free = self.client.get(reverse("public_glossary") + "?preview=free")
        self.assertEqual(resp_admin_free.status_code, 200)
        self.assertTemplateUsed(resp_admin_free, "sports/beta_access.html")

    def test_game_analysis_page_sanitization_for_public_paid(self):
        from .models import GameAnalysisSnapshot

        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=99999,
            market="spread",
            pick="home",
            selection_text="Home Team -1.5",
            context_hash="abc1234567890",
            context_markdown="# Splits",
            ai_summary="MoE Consensus indicates strong market alignment on Home Team.",
            requested_by=self.public_paid_user,
            raw_data={"game": {"id": 99999, "away_team": "Away Team", "home_team": "Home Team", "sport": "MLB", "markets": []}},
        )

        self.client.force_login(self.public_paid_user)
        resp = self.client.get(reverse("analysis_snapshot_detail", args=[snapshot.id]))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")

        # Shows Upgrade marketing page
        self.assertTemplateUsed(resp, "sports/beta_access.html")
        self.assertIn("Upgrade", content)
        self.assertIn("betsyGPT's detailed mixture of expert handicap", content)
        self.assertIn("recomendations for highly profitable derritative bets", content)

        # Hides full analysis and internal model cards
        self.assertNotIn("MoE Model Summary", content)
        self.assertNotIn("OpenAI 4o", content)
        self.assertNotIn("VSiN Expert Consensus", content)
        self.assertNotIn("Post to #betsy", content)
        self.assertNotIn("Snapshot history", content)

    def test_board_view_public_paid_preview_hides_all_vsin_picks(self):
        self.client.force_login(self.admin_user)
        sample_row = {
            "id": 12345,
            "date": datetime.now().date(),
            "sport": "MLB",
            "away_team": "Yankees",
            "home_team": "Red Sox",
            "tickets_dk": 60,
            "cash_dk": 40,
            "vsin_count": 2,
            "vsin_tooltip": "2 VSiN Expert Picks",
            "vsin_side_picks": [{"expert": "Expert A", "text": "Yankees -1.5", "score": 8.0}],
            "vsin_side_picks_grouped": [{"expert_label": "Expert A", "text": "Yankees -1.5", "score": 8.0, "experts_count": 1}],
            "vsin_total_picks": [{"expert": "Expert B", "text": "Over 8.5", "score": 7.5}],
            "vsin_total_picks_grouped": [{"expert_label": "Expert B", "text": "Over 8.5", "score": 7.5, "experts_count": 1}],
            "markets": [],
            "source_badges": ["DK", "Circa"],
        }
        with patch("sports.views.fetch_board_rows", return_value=[sample_row]):
            # 1. Admin without preview=public_paid sees VSiN picks
            resp_vip = self.client.get(reverse("board"))
            self.assertEqual(resp_vip.status_code, 200)
            vip_content = resp_vip.content.decode("utf-8")
            self.assertIn("vsin-pick-list", vip_content)
            self.assertIn("Expert A", vip_content)

            # 2. With ?preview=public_paid, no VSiN picks appear anywhere on left-hand side
            resp_pub = self.client.get(reverse("board") + "?preview=public_paid")
            self.assertEqual(resp_pub.status_code, 200)
            pub_content = resp_pub.content.decode("utf-8")
            self.assertNotIn('<div class="vsin-pick-list">', pub_content)
            self.assertNotIn('<div class="vsin-pick-item">', pub_content)
            self.assertNotIn("pill-vsin", pub_content)
            self.assertNotIn("Expert A", pub_content)
            self.assertNotIn("Expert B", pub_content)
            self.assertNotIn("⚡ VSiN", pub_content)

    def test_board_does_not_render_vsin_ai_score(self):
        from unittest.mock import patch
        from datetime import datetime

        sample_row = {
            "id": 99001,
            "date": datetime.now().date(),
            "sport": "MLB",
            "away_team": "Away",
            "home_team": "Home",
            "tickets_dk": 50,
            "cash_dk": 50,
            "vsin_count": 0,
            "markets": [{
                "key": "spread",
                "label": "Spread",
                "consensus_label": "Betsy consensus",
                "pick_options": [],
                "vsin_ai_score": 8.5,
                "betsy_ai_score": 8.5,
                "sharp_pick": None,
                "combined_gap": 25,
                "line_label": "+1.5",
                "splits": [],
            }],
            "source_badges": ["DK", "Circa"],
        }
        with patch("sports.views.fetch_board_rows", return_value=[sample_row]):
            self.client.force_login(self.vip_user)
            resp = self.client.get(reverse("board"))
            self.assertEqual(resp.status_code, 200)
            content = resp.content.decode("utf-8")
            self.assertNotIn("vsin-ai-score", content)
            self.assertIn("betsy-ai-score", content)


class BetsyPicksViewTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute('CREATE SCHEMA IF NOT EXISTS "temp";')
            cur.execute('''
                CREATE TABLE IF NOT EXISTS "temp"."picks" (
                    mid integer primary key,
                    vsingameid text,
                    sport text,
                    expert_name text,
                    prop boolean,
                    result boolean,
                    created_at timestamp with time zone,
                    modified_at timestamp with time zone,
                    score_openai double precision,
                    score_gemini double precision,
                    score_claude double precision,
                    score_grok double precision,
                    score_kimi double precision,
                    score_gpt_oss double precision,
                    gpt_oss_score double precision,
                    average_score double precision,
                    slack_message_id double precision,
                    pick_text text,
                    prediction_openai_text text,
                    prediction_gemini_text text,
                    prediction_claude_text text,
                    prediction_grok_text text,
                    prediction_kimi_text text,
                    prediction_gpt_oss_text text,
                    gpt_oss_text text,
                    sports_data_id integer,
                    ai_summary text
                );
            ''')
            cur.execute('CREATE SCHEMA IF NOT EXISTS "sports";')
            cur.execute('''
                CREATE TABLE IF NOT EXISTS "sports"."data" (
                    id integer primary key,
                    home_team text,
                    away_team text,
                    sport text,
                    date text,
                    is_final boolean,
                    cover text,
                    cover_t text,
                    cover_ml text,
                    home_score real,
                    away_score real,
                    lm_spread_change_pk double precision,
                    lm_total_change_pk double precision,
                    lm_ml_change_pk double precision
                );
            ''')
            for col_name in ("lm_spread_change_pk", "lm_total_change_pk", "lm_ml_change_pk"):
                cur.execute(f'ALTER TABLE "sports"."data" ADD COLUMN IF NOT EXISTS {col_name} double precision;')

    def setUp(self):
        from .models import UserProfile
        from .context_processors import set_betsy_picks_visible
        set_betsy_picks_visible(True, persist=False)
        self.admin_user = User.objects.create_superuser(
            username="admin_betsy", email="admin@example.com", password="password"
        )
        self.vip_user = User.objects.create_user(
            username="vip_betsy", email="vip@example.com", password="password"
        )
        UserProfile.objects.update_or_create(user=self.vip_user, defaults={"role": "VIP"})

        self.free_user = User.objects.create_user(
            username="free_betsy", email="free@example.com", password="password"
        )
        UserProfile.objects.update_or_create(user=self.free_user, defaults={"role": "FREE"})

        self.public_paid_user = User.objects.create_user(
            username="public_paid_betsy", email="public@example.com", password="password"
        )
        UserProfile.objects.update_or_create(user=self.public_paid_user, defaults={"role": "PUBLIC_PAID"})

    def tearDown(self):
        from .context_processors import set_betsy_picks_visible
        set_betsy_picks_visible(False, persist=False)

    def test_betsy_picks_hidden_by_default_and_admin_tasks_toggle(self):
        from .context_processors import is_betsy_picks_visible, set_betsy_picks_visible, get_site_settings_path
        set_betsy_picks_visible(False, persist=False)

        # 1. When hidden, VIP user does not see Betsy's Picks in navbar and /betsy/betsy-picks/ redirects to board
        self.client.force_login(self.vip_user)
        resp_board = self.client.get(reverse("board"))
        self.assertEqual(resp_board.status_code, 200)
        self.assertNotIn("🎯 <span>Betsy's Picks</span>", resp_board.content.decode("utf-8"))

        resp_picks_hidden = self.client.get(reverse("betsy_picks"))
        self.assertEqual(resp_picks_hidden.status_code, 302)
        self.assertEqual(resp_picks_hidden.url, reverse("board"))

        # 2. Admin can unhide Betsy's Picks in Admin Tasks
        self.client.force_login(self.admin_user)
        resp_admin_tasks = self.client.get(reverse("admin_tasks"))
        self.assertEqual(resp_admin_tasks.status_code, 200)
        self.assertContains(resp_admin_tasks, "Unhide Betsy's Picks")

        try:
            resp_toggle_on = self.client.post(
                reverse("admin_tasks"),
                {"action": "toggle_betsy_picks", "visibility": "show"},
            )
            self.assertEqual(resp_toggle_on.status_code, 302)
            self.assertTrue(is_betsy_picks_visible())

            resp_picks_visible = self.client.get(reverse("betsy_picks"))
            self.assertEqual(resp_picks_visible.status_code, 200)
            self.assertIn("🎯 <span>Betsy's Picks</span>", resp_picks_visible.content.decode("utf-8"))

            # 3. Admin can hide it back in Admin Tasks
            resp_toggle_off = self.client.post(
                reverse("admin_tasks"),
                {"action": "toggle_betsy_picks", "visibility": "hide"},
            )
            self.assertEqual(resp_toggle_off.status_code, 302)
            self.assertFalse(is_betsy_picks_visible())
        finally:
            settings_path = get_site_settings_path()
            if settings_path.is_file():
                settings_path.unlink()
            set_betsy_picks_visible(True, persist=False)

    def test_betsy_picks_access_control(self):
        # 1. Anonymous user redirected to login
        resp_anon = self.client.get(reverse("betsy_picks"))
        self.assertEqual(resp_anon.status_code, 302)
        self.assertIn("/accounts/login/", resp_anon.url)

        # 2. Free user sees Private Beta Access page
        self.client.force_login(self.free_user)
        resp_free = self.client.get(reverse("betsy_picks"))
        self.assertEqual(resp_free.status_code, 200)
        self.assertContains(resp_free, "Private Beta Access")
        self.assertNotIn("Betsy's Picks", resp_free.content.decode("utf-8"))

        # 3. Public-Paid user has access to Betsy's Picks
        self.client.force_login(self.public_paid_user)
        resp_pub = self.client.get(reverse("betsy_picks"))
        self.assertEqual(resp_pub.status_code, 200)
        pub_content = resp_pub.content.decode("utf-8")
        self.assertIn("Betsy's Picks", pub_content)
        self.assertIn("PUBLIC-PAID", pub_content)

        # 3b. When Public-Paid user clicks "View analysis", they get the Upgrade marketing page
        resp_pub_analysis = self.client.get(reverse("game_analysis_detail", args=[999999, "spread", "home"]))
        self.assertEqual(resp_pub_analysis.status_code, 200)
        self.assertContains(resp_pub_analysis, "Upgrade")
        self.assertContains(resp_pub_analysis, "betsyGPT's detailed mixture of expert handicap")
        self.assertContains(resp_pub_analysis, "recomendations for highly profitable derritative bets based on the in depth GPT handicap analysis")
        self.assertNotContains(resp_pub_analysis, "Request VIP Access")

        # Free user gets regular beta access page without Upgrade copy
        self.client.force_login(self.free_user)
        resp_free_analysis = self.client.get(reverse("game_analysis_detail", args=[999999, "spread", "home"]))
        self.assertEqual(resp_free_analysis.status_code, 200)
        self.assertContains(resp_free_analysis, "Request VIP Access")
        self.assertNotContains(resp_free_analysis, "⭐ Upgrade")

        # 4. VIP user has full access
        self.client.force_login(self.vip_user)
        resp_vip = self.client.get(reverse("betsy_picks"))
        self.assertEqual(resp_vip.status_code, 200)
        self.assertIn("Betsy's Picks", resp_vip.content.decode("utf-8"))

        # 5. Admin user has full access
        self.client.force_login(self.admin_user)
        resp_admin = self.client.get(reverse("betsy_picks"))
        self.assertEqual(resp_admin.status_code, 200)
        self.assertIn("Betsy's Picks", resp_admin.content.decode("utf-8"))

    def test_betsy_picks_metrics_and_intervals(self):
        self.client.force_login(self.vip_user)
        resp = self.client.get(reverse("betsy_picks"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")

        # Must display the 4 score intervals with 7.77 high-end threshold
        self.assertIn("7.77 – 10.0", content)
        self.assertIn("High Conviction", content)
        self.assertIn("6.00 – 7.76", content)
        self.assertIn("Solid Value", content)
        self.assertIn("5.00 – 5.99", content)
        self.assertIn("Neutral", content)
        self.assertIn("1.00 – 4.99", content)
        self.assertIn("Fade", content)

        # Must keep Total Picks card at >=7.77 and include RLM breakdown
        self.assertIn("Total Picks (>=7.77)", content)
        self.assertIn("w/o RLM:", content)
        self.assertIn("w/ RLM:", content)

        # Must remove Source and Analyzed boxes
        self.assertNotIn('<div class="metric-label">Source</div>', content)
        self.assertNotIn('<div class="metric-label">Analyzed</div>', content)

        # Single page: No subtabs
        self.assertNotIn("browser-tabs", content)
        self.assertNotIn("Active Picks", content)
        self.assertNotIn("Completed Picks", content)

    def test_betsy_picks_lookback_and_tier_filtering(self):
        self.client.force_login(self.vip_user)

        # Test lookback 60 days
        resp_60 = self.client.get(reverse("betsy_picks") + "?days=60")
        self.assertEqual(resp_60.status_code, 200)

        # Test specific tier filter
        resp_t2 = self.client.get(reverse("betsy_picks") + "?days=30&tier=t2")
        self.assertEqual(resp_t2.status_code, 200)
        self.assertContains(resp_t2, "Filtered by Score Interval: T2")

    def test_betsy_picks_ai_snapshot_rendering_and_three_model_avg(self):
        from django.db import connection
        from sports.models import GameAnalysisSnapshot, ModelAnalysisAttempt

        # Insert game into sports.data
        with connection.cursor() as cur:
            cur.execute("""
                INSERT INTO "sports"."data" (id, home_team, away_team, sport, date, is_final, cover_t, home_score, away_score)
                VALUES (999901, 'Yankees', 'Red Sox', 'MLB', '2026-08-30 19:05:00', true, 'over', 6.0, 4.0)
                ON CONFLICT (id) DO UPDATE SET is_final = true, cover_t = 'over';
            """)

        # Create GameAnalysisSnapshot for total over
        snap = GameAnalysisSnapshot.objects.create(
            sports_data_id=999901,
            market="total",
            pick="over",
            selection_text="Red Sox @ Yankees - OVER (8.5)",
            context_hash="hash_999901",
            context_markdown="Context",
        )

        # 3 main models: Gemini=8.6, OpenAI=8.0, GPT-OSS=8.0 -> avg = (8.6+8.0+8.0)/3 = 8.2
        # Secondary model: Claude=5.0 (should NOT drag down the score!)
        ModelAnalysisAttempt.objects.create(snapshot=snap, provider="gemini", status="complete", score=8.6)
        ModelAnalysisAttempt.objects.create(snapshot=snap, provider="openai", status="complete", score=8.0)
        ModelAnalysisAttempt.objects.create(snapshot=snap, provider="gpt_oss", status="complete", score=8.0)
        ModelAnalysisAttempt.objects.create(snapshot=snap, provider="claude", status="complete", score=5.0)

        self.client.force_login(self.vip_user)
        resp = self.client.get(reverse("betsy_picks") + "?days=30&market=total")
        self.assertEqual(resp.status_code, 200)

        content = resp.content.decode("utf-8")
        # Check that the 3-model average is displayed (8.2, not dragged down to 7.4 by Claude)
        self.assertIn("8.2", content)
        self.assertIn("WIN", content)
        self.assertIn("Red Sox @ Yankees", content)
        self.assertIn("OVER", content)
        self.assertIn("vsin-date-text", content)
        self.assertIn("Aug 30", content)
        self.assertIn("7:05 PM ET", content)

    def test_betsy_picks_excludes_snapshots_without_openai_score(self):
        from django.db import connection
        from sports.models import GameAnalysisSnapshot, ModelAnalysisAttempt

        # Insert game into sports.data
        with connection.cursor() as cur:
            cur.execute("""
                INSERT INTO "sports"."data" (id, home_team, away_team, sport, date, is_final, cover_t, home_score, away_score)
                VALUES (999903, 'Braves', 'Mets', 'MLB', '2026-08-30 19:10:00', true, 'over', 5.0, 3.0)
                ON CONFLICT (id) DO UPDATE SET is_final = true, cover_t = 'over';
            """)

        # Create GameAnalysisSnapshot for total over
        snap_errored_openai = GameAnalysisSnapshot.objects.create(
            sports_data_id=999903,
            market="total",
            pick="over",
            selection_text="Mets @ Braves - OVER (8.0)",
            context_hash="hash_999903",
            context_markdown="Context",
        )

        # Gemini and GPT-OSS completed with high scores, but OpenAI errored out
        ModelAnalysisAttempt.objects.create(snapshot=snap_errored_openai, provider="gemini", status="complete", score=8.8)
        ModelAnalysisAttempt.objects.create(snapshot=snap_errored_openai, provider="gpt_oss", status="complete", score=8.4)
        ModelAnalysisAttempt.objects.create(snapshot=snap_errored_openai, provider="openai", status="failed", score=None)

        self.client.force_login(self.vip_user)
        resp = self.client.get(reverse("betsy_picks") + "?days=30")
        self.assertEqual(resp.status_code, 200)

        content = resp.content.decode("utf-8")
        # Snapshots without completed OpenAI scores must be excluded
        self.assertNotIn("Mets @ Braves", content)

    def test_betsy_picks_grades_team_total_outcomes(self):
        from django.db import connection
        from sports.models import GameAnalysisSnapshot, ModelAnalysisAttempt
        from sports.board import grade_market_outcome

        raw_game = {
            "id": 999904,
            "home_team": "UAB Blazers",
            "away_team": "Navy Midshipmen",
            "sport": "CFB",
            "date": "2026-09-25 19:00:00",
            "is_final": True,
            "home_score": 24.0,
            "away_score": 20.0,
        }

        # Direct grade_market_outcome tests
        self.assertEqual(grade_market_outcome(raw_game, "team_total", 28.5, pick="away_under"), "away_under")
        self.assertEqual(grade_market_outcome(raw_game, "team_total", 28.5, pick="home_over"), "home_under")
        self.assertEqual(grade_market_outcome(raw_game, "team_total", 24.0, pick="home_over"), "push")

        # Insert game into sports.data
        with connection.cursor() as cur:
            cur.execute("""
                INSERT INTO "sports"."data" (id, home_team, away_team, sport, date, is_final, home_score, away_score)
                VALUES (999904, 'UAB Blazers', 'Navy Midshipmen', 'CFB', '2026-09-25 19:00:00', true, 24.0, 20.0)
                ON CONFLICT (id) DO UPDATE SET is_final = true, home_score = 24.0, away_score = 20.0;
            """)

        snap_tt = GameAnalysisSnapshot.objects.create(
            sports_data_id=999904,
            market="team_total",
            pick="away_under",
            selection_text="Navy Midshipmen @ UAB Blazers - Navy Midshipmen Under 28.5 Team Total",
            context_hash="hash_999904",
            context_markdown="Context",
        )

        ModelAnalysisAttempt.objects.create(snapshot=snap_tt, provider="openai", status="complete", score=8.0)
        ModelAnalysisAttempt.objects.create(snapshot=snap_tt, provider="gemini", status="complete", score=8.5)
        ModelAnalysisAttempt.objects.create(snapshot=snap_tt, provider="gpt_oss", status="complete", score=8.0)

        self.client.force_login(self.vip_user)
        resp = self.client.get(reverse("betsy_picks") + "?days=30&market=team_total")
        self.assertEqual(resp.status_code, 200)

        content = resp.content.decode("utf-8")
        self.assertIn("Navy Midshipmen Under 28.5 Team Total", content)
        self.assertIn("WIN (20-24)", content)
        self.assertNotIn("PENDING", content)

    def test_betsy_picks_public_paid_hides_model_names(self):
        from django.db import connection
        from sports.models import GameAnalysisSnapshot, ModelAnalysisAttempt

        # Insert game into sports.data
        with connection.cursor() as cur:
            cur.execute("""
                INSERT INTO "sports"."data" (id, home_team, away_team, sport, date, is_final, cover, home_score, away_score)
                VALUES (999902, 'Dodgers', 'Giants', 'MLB', '2026-08-30 20:05:00', true, 'home', 5.0, 4.0)
                ON CONFLICT (id) DO UPDATE SET is_final = true, cover = 'home';
            """)

        snap = GameAnalysisSnapshot.objects.create(
            sports_data_id=999902,
            market="spread",
            pick="home",
            selection_text="Giants @ Dodgers - Dodgers (-1.5)",
            context_hash="hash_999902",
            context_markdown="Context",
        )

        ModelAnalysisAttempt.objects.create(snapshot=snap, provider="gemini", status="complete", score=8.5)
        ModelAnalysisAttempt.objects.create(snapshot=snap, provider="openai", status="complete", score=8.0)
        ModelAnalysisAttempt.objects.create(snapshot=snap, provider="gpt_oss", status="complete", score=8.0)
        ModelAnalysisAttempt.objects.create(snapshot=snap, provider="claude", status="complete", score=8.0)

        # 1. Public-paid user sees AI Score but NO model names
        self.client.force_login(self.public_paid_user)
        resp_pub = self.client.get(reverse("betsy_picks") + "?days=30")
        self.assertEqual(resp_pub.status_code, 200)
        pub_content = resp_pub.content.decode("utf-8")

        self.assertIn("AI Consensus Score", pub_content)
        self.assertIn("AI SCORE", pub_content)
        self.assertIn("8.2", pub_content)

        # Must NOT show model names
        for model_name in ["OPENAI", "OpenAI", "GEMINI", "Gemini", "CLAUDE", "Claude", "GROK", "Grok", "GPT-OSS", "GPT_OSS"]:
            self.assertNotIn(model_name, pub_content)

        # 2. Admin previewing free-paid via ?preview=free-paid also hides model names
        self.client.force_login(self.admin_user)
        resp_preview = self.client.get(reverse("betsy_picks") + "?days=30&preview=free-paid")
        self.assertEqual(resp_preview.status_code, 200)
        preview_content = resp_preview.content.decode("utf-8")
        self.assertIn("AI Consensus Score", preview_content)
        for model_name in ["OPENAI", "OpenAI", "GEMINI", "Gemini", "CLAUDE", "Claude", "GROK", "Grok", "GPT-OSS", "GPT_OSS"]:
            self.assertNotIn(model_name, preview_content)

        # 3. Regular VIP user DOES see model names
        self.client.force_login(self.vip_user)
        resp_vip = self.client.get(reverse("betsy_picks") + "?days=30")
        self.assertEqual(resp_vip.status_code, 200)
        vip_content = resp_vip.content.decode("utf-8")
        self.assertIn("AI Model Scores", vip_content)
        self.assertIn("OPENAI", vip_content)
        self.assertIn("GEMINI", vip_content)

    def test_betsy_picks_market_dropdown_and_limit_options(self):
        self.client.force_login(self.vip_user)
        # Default request should default to spread, limit 500
        resp = self.client.get(reverse("betsy_picks"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")
        self.assertIn("Bet Type", content)
        self.assertIn("Spread (Default)", content)
        self.assertIn("Total (Over/Under)", content)
        self.assertIn("Moneyline", content)
        self.assertIn("Team Total", content)
        self.assertIn("All Bet Types", content)
        self.assertIn('name="market"', content)
        self.assertIn('value="1000"', content)
        self.assertIn('value="500" selected', content)

        # Explicit limit up to 1000
        resp_1000 = self.client.get(reverse("betsy_picks") + "?market=spread&limit=1000")
        self.assertEqual(resp_1000.status_code, 200)
        self.assertIn('value="1000" selected', resp_1000.content.decode("utf-8"))


class ScoreDisplayAndLiveCoveringTests(TestCase):
    def test_extract_game_result_score_standard_sports(self):
        from sports.board import extract_game_result_score

        # NFL / standard sides
        raw = {"away_score": 28, "home_score": 21, "sport": "NFL"}
        self.assertEqual(extract_game_result_score(raw, "spread"), "28-21")
        self.assertEqual(extract_game_result_score(raw, "moneyline"), "28-21")
        self.assertEqual(extract_game_result_score(raw, "total"), "Total: 49")

    def test_extract_game_result_score_tennis(self):
        from sports.board import extract_game_result_score

        # Tennis sets vs games
        raw = {
            "away_score": 19,
            "home_score": 14,
            "away_reg_score": 2,
            "home_reg_score": 1,
            "sport": "TEN",
        }
        # Moneyline shows sets
        self.assertEqual(extract_game_result_score(raw, "moneyline"), "2-1")
        # Spread shows games
        self.assertEqual(extract_game_result_score(raw, "spread"), "19-14")
        # Total shows total games
        self.assertEqual(extract_game_result_score(raw, "total"), "Total: 33")

    def test_check_live_covering_spread_and_ml(self):
        from sports.board import check_live_covering

        # Home -3.5, currently Home 24, Away 14 -> Diff: (24 - 3.5) - 14 = 6.5 > 0 -> Home covering, Away failing
        raw = {"away_score": 14, "home_score": 24, "sport": "CFB"}
        self.assertEqual(check_live_covering(raw, "spread", "home", -3.5), "covering")
        self.assertEqual(check_live_covering(raw, "spread", "away", 3.5), "failing")
        self.assertEqual(check_live_covering(raw, "moneyline", "home"), "covering")
        self.assertEqual(check_live_covering(raw, "moneyline", "away"), "failing")
        # Totals are always neutral
        self.assertEqual(check_live_covering(raw, "total", "over", 45.5), "neutral")
        self.assertEqual(check_live_covering(raw, "total", "under", 45.5), "neutral")

    def test_check_live_covering_tennis_sets(self):
        from sports.board import check_live_covering

        # Tennis: Away leads 1-0 in sets
        raw = {
            "away_score": 6,
            "home_score": 3,
            "away_reg_score": 1,
            "home_reg_score": 0,
            "sport": "TEN",
        }
        self.assertEqual(check_live_covering(raw, "moneyline", "away"), "covering")
        self.assertEqual(check_live_covering(raw, "moneyline", "home"), "failing")

    def test_compute_game_outcome_in_progress_and_final(self):
        from sports.board import compute_game_outcome

        # In-progress game
        raw_live = {
            "away_team": "Celtics",
            "home_team": "Lakers",
            "away_score": 85,
            "home_score": 92,
            "is_final": False,
            "sport": "NBA",
        }
        res_live = compute_game_outcome(raw_live, "spread", "home", -4.5)
        self.assertEqual(res_live["is_final"], False)
        self.assertEqual(res_live["result_class"], "pending-covering")
        self.assertEqual(res_live["short_score"], "85-92")

        # Final game
        raw_final = {
            "away_team": "Chiefs",
            "home_team": "Eagles",
            "away_score": 38,
            "home_score": 35,
            "is_final": True,
            "sport": "NFL",
        }
        res_final = compute_game_outcome(raw_final, "spread", "away", 1.5)
        self.assertEqual(res_final["is_final"], True)
        self.assertEqual(res_final["result_label"], "WIN")
        self.assertEqual(res_final["result_class"], "win")
        self.assertEqual(res_final["short_score"], "38-35")

    def test_vsin_markdown_score_parsing(self):
        from sports.vsin import parse_vsin_pair, build_row

        meta = ["[NFL](url)", "Expert Name - Show Name", "", "DraftKings"]
        picks_side = ["49 - 14 --- WIN", "Chiefs -3.5"]
        parsed = parse_vsin_pair(meta, picks_side)
        self.assertEqual(parsed["result_label"], "WIN")
        self.assertEqual(parsed["result_score"], "49-14")

        row = build_row(parsed, None, None)
        self.assertEqual(row["result_display"], "WIN (49-14)")

        # Single total score: "28 --- LOSS"
        picks_tot = ["28 --- LOSS", "Total Over 35"]
        parsed_tot = parse_vsin_pair(meta, picks_tot)
        self.assertEqual(parsed_tot["result_label"], "LOSS")
        self.assertEqual(parsed_tot["result_score"], "28")

        row_tot = build_row(parsed_tot, None, None)
        self.assertEqual(row_tot["result_display"], "LOSS (Total: 28)")


class MobileHealthGradesTests(TestCase):
    def test_mobile_view_renders_health_badges_and_gap(self):
        from django.template.loader import render_to_string
        row = {
            "id": 999999,
            "sport_prefix": "NFL",
            "date_label": "Sep 13",
            "away_team": "Bears",
            "home_team": "Panthers",
            "away_health_score": "89.0",
            "away_health_class": "health-yellow",
            "away_health_style": "background: rgba(234, 179, 8, 0.22);",
            "away_health_title": "SIC Health Score: 89.0",
            "home_health_score": "81.4",
            "home_health_class": "health-yellow",
            "home_health_style": "background: rgba(234, 179, 8, 0.22);",
            "home_health_title": "SIC Health Score: 81.4",
            "health_diff": 7.6,
            "health_gap_delta": "Δ 7.6",
            "health_gap_class": "health-gap-solid",
            "health_gap_style": "background: rgba(234, 179, 8, 0.22);",
            "health_gap_tooltip": "Moderate Health Edge",
            "health_gap_label": "Health Grade Gap (Bears +7.6)",
            "health_gap_label_color": "#facc15",
            "markets": [],
        }
        html = render_to_string("sports/board.html", {"rows": [row]})
        self.assertIn("mobile-board-cards", html)
        self.assertIn("mobile-teams", html)
        self.assertIn("89.0", html)
        self.assertIn("81.4", html)
        self.assertIn("mobile-health-gap", html)
        self.assertIn("Δ 7.6", html)
        self.assertIn("Health Grade Gap (Bears +7.6)", html)


class BoardLayoutAndFilterTests(SimpleTestCase):
    def test_regular_board_has_prominent_search_and_no_threshold_dropdowns(self):
        from django.template.loader import render_to_string
        context = {
            "is_beta": False,
            "is_historical": False,
            "selected_sport": "ALL",
            "selected_sort": "time",
            "selected_date": "today",
            "selected_min_sources": 2,
            "selected_top_threshold": "100_175",
            "selected_per_source_thresh": "25",
            "selected_thresh_key": "85",
            "min_source_choices": [1, 2, 3],
            "top_threshold_choices": [("100_175", "Indiv >=85 / Side >=100 / TT >=175")],
            "per_source_threshold_choices": [("25", "25.0")],
            "top_signal_choices": [("85", ">=85")],
            "sport_cards": [{"code": "ALL", "label": "All", "is_active": True, "icon": "all", "icon_color": "#22c55e"}],
            "date_quick_pills": [{"val": "today", "label": "Today", "sublabel": "Sep 20", "is_active": True, "icon": "calendar"}],
            "sort_pills": [{"key": "signal", "label": "Top Signals", "icon": "signal", "is_active": False, "tooltip": "Sort by signal"}],
            "summary": {"game_count": 10, "market_count": 20, "decision_tree_game_count": 2},
            "rows": [],
        }
        html = render_to_string("sports/board.html", context)

        # Prominent search feature in hero top bar
        self.assertIn('class="hero-top-bar"', html)
        self.assertIn('class="hero-search-prominent"', html)
        self.assertIn('id="board-search-input"', html)

        # Threshold / top gap dropdowns are removed from regular board
        self.assertNotIn('<select name="top_threshold"', html)
        self.assertNotIn('<select name="per_source_thresh"', html)
        self.assertNotIn('<select name="thresh"', html)

        # Hidden inputs preserve state on regular board
        self.assertIn('<input type="hidden" name="top_threshold"', html)
        self.assertIn('<input type="hidden" name="per_source_thresh"', html)
        self.assertIn('<input type="hidden" name="thresh"', html)

        # AI-graded, Top Signals, and crowded legend/metric blocks are removed on regular board,
        # while Sport buttons and the 4 Quick Sorts (Sharpest: [Sides, MLs, Team Total], Most Stars Aligned, Starting Soon) are present
        self.assertNotIn('🤖 AI Graded Games', html)
        self.assertNotIn('⚡ AI-Actionable Games', html)
        self.assertNotIn('🔥 Top Signals', html)
        self.assertNotIn('betsy-composite-legend', html)
        self.assertIn('#board-legend', html)
        self.assertIn('sport-card-btn', html)
        self.assertIn('Sharpest:', html)
        self.assertIn('Totals', html)
        self.assertIn('Team Total', html)
        self.assertIn('Most Stars Aligned', html)
        self.assertIn('Single Model', html)
        self.assertIn('Avg Top-3 R', html)
        self.assertIn('Best Fades', html)
        self.assertIn('Starting Soon', html)
        self.assertIn('board-autocomplete-dropdown', html)
        self.assertIn('Pre-AI &gt;60% Floors', html)
        self.assertNotIn('data-pick="pass"', html)

    def test_non_admin_redirected_from_props_and_vsin_to_gpt_plays_fades_and_fade_math(self):
        from sports.views import _derive_fade_action_label
        self.assertEqual(
            _derive_fade_action_label("Isaiah Hartenstein (Oklahoma City Thunder) O10.5 Rebounds -136 [1 Star]", "Pelicans", "Thunder"),
            "Isaiah Hartenstein (Oklahoma City Thunder) UNDER 10.5 Rebounds",
        )
        self.assertEqual(
            _derive_fade_action_label("Oregon -17.5 -113 [1 Star]", "Oregon Ducks", "Michigan ST Spartans"),
            "Michigan ST Spartans +17.5",
        )
        self.assertEqual(
            _derive_fade_action_label("Wyoming (+7.5) (-108) vs New Mexico", "New Mexico Lobos", "Wyoming Cowboys"),
            "New Mexico -7.5",
        )
        self.assertEqual(
            _derive_fade_action_label("Money Line - Idaho (-118) vs CSU-Bakersfield", "CSU-Bakersfield", "Idaho"),
            "CSU-Bakersfield ML",
        )

    def test_stars_aligned_sort_ranks_by_single_composite_then_side_ml_then_side_total(self):
        rows = [
            {
                "id": 1,  # max_single=60, side+ml=60+20=80, side+tot=60+10=70
                "max_composite_score": 60,
                "markets": [
                    {"key": "spread", "composite_score": 60, "combined_gap": 40.0},
                    {"key": "moneyline", "composite_score": 20, "combined_gap": 15.0},
                    {"key": "total", "composite_score": 10, "combined_gap": 10.0},
                ],
            },
            {
                "id": 2,  # max_single=60, side+ml=60+45=105 (beats id=1 on combined side+ml)
                "max_composite_score": 60,
                "markets": [
                    {"key": "spread", "composite_score": 60, "combined_gap": 40.0},
                    {"key": "moneyline", "composite_score": 45, "combined_gap": 30.0},
                    {"key": "total", "composite_score": 10, "combined_gap": 10.0},
                ],
            },
            {
                "id": 3,  # max_single=60, side+ml=60+45=105, side+tot=60+50=110 (beats id=2 on combined side+total)
                "max_composite_score": 60,
                "markets": [
                    {"key": "spread", "composite_score": 60, "combined_gap": 40.0},
                    {"key": "moneyline", "composite_score": 45, "combined_gap": 30.0},
                    {"key": "total", "composite_score": 50, "combined_gap": 35.0},
                ],
            },
            {
                "id": 4,  # max_single=72 (wins outright on highest singular composite score)
                "max_composite_score": 72,
                "markets": [
                    {"key": "spread", "composite_score": 10, "combined_gap": 5.0},
                    {"key": "moneyline", "composite_score": 10, "combined_gap": 5.0},
                    {"key": "total", "composite_score": 72, "combined_gap": 65.0},
                ],
            },
        ]
        sorted_rows = sort_board_rows(rows, "stars_aligned")
        self.assertEqual([r["id"] for r in sorted_rows], [4, 3, 2, 1])

    def test_beta_board_preserves_threshold_dropdowns_and_all_cards(self):
        from django.template.loader import render_to_string
        context = {
            "is_beta": True,
            "is_historical": True,
            "selected_sport": "ALL",
            "selected_sort": "time",
            "selected_days": "today_yesterday",
            "selected_min_sources": 2,
            "selected_top_threshold": "100_175",
            "selected_per_source_thresh": "25",
            "selected_thresh_key": "85",
            "selected_thresh": "85",
            "selected_thresh_label": "≥85",
            "selected_ai_model": "moe",
            "selected_ai_thresh_str": "7.8",
            "selected_ai_model_label": "MoE",
            "selected_ai_thresh": 7.8,
            "selected_combined_side": "100",
            "selected_combined_tt": "175",
            "min_source_choices": [1, 2, 3],
            "top_threshold_choices": [("100_175", "Indiv >=85 / Side >=100 / TT >=175")],
            "per_source_threshold_choices": [("25", "25.0")],
            "top_signal_choices": [("85", ">=85")],
            "ai_model_choices": [("moe", "MoE")],
            "ai_thresh_choices": [("7.8", ">= 7.8")],
            "sport_cards": [{"code": "ALL", "label": "All", "is_active": True, "icon": "all", "icon_color": "#22c55e"}],
            "date_quick_pills": [{"val": "today", "label": "Today", "sublabel": "Sep 20", "is_active": True, "icon": "calendar"}],
            "sort_pills": [{"key": "signal", "label": "Top Signals", "icon": "signal", "is_active": False, "tooltip": "Sort by signal"}],
            "summary": {"game_count": 10, "market_count": 20, "decision_tree_wins": 5, "decision_tree_losses": 2, "decision_tree_pct": "71.4%", "ai_wins": 4, "ai_losses": 1, "ai_pct": "80%", "top_signal_wins": 3, "top_signal_losses": 1, "top_signal_pct": "75%", "combined_wins": 2, "combined_losses": 0, "combined_pct": "100%"},
            "rows": [],
        }
        html = render_to_string("sports/board.html", context)

        # Prominent search feature exists on beta board
        self.assertIn('class="hero-top-bar"', html)
        self.assertIn('id="board-search-input"', html)

        # Threshold and top gap dropdowns remain on beta board
        self.assertIn('<select name="top_threshold"', html)
        self.assertIn('<select name="per_source_thresh"', html)
        self.assertIn('<select name="thresh"', html)
        self.assertIn('<select name="ai_model"', html)
        self.assertIn('<select name="ai_thresh"', html)

        # Summary cards remain on beta board
        self.assertIn('metric-grid-5', html)
        self.assertIn('Games', html)

    def test_golf_and_horse_removed_from_sport_cards(self):
        import inspect
        import re
        from sports.views import board, _render_board
        source = inspect.getsource(board) + "\n" + inspect.getsource(_render_board)
        self.assertNotIn('("GOLF"', source)
        self.assertNotIn('("HORSE"', source)
        self.assertIn('("CBB", "CBB", "cbb"', source)
        # Ensure all SPORT_META icons are distinct
        entries = re.findall(r'\("([A-Z]+)",\s*"([^"]+)",\s*"([^"]+)",\s*"([^"]+)"\)', source)
        icons = [icon for _, _, icon, _ in entries]
        self.assertEqual(len(icons), len(set(icons)), f"Duplicate sport icons found: {icons}")

    def test_sport_card_code_normalization_and_start_state_classification(self):
        from datetime import datetime
        from sports.views import _classify_game_start_state, _normalize_sport_card_code

        self.assertEqual(_normalize_sport_card_code("CFB - Saturday, November 7th"), "CFB")
        self.assertEqual(_normalize_sport_card_code("WNBA"), "WNBA")
        self.assertEqual(_normalize_sport_card_code("WNB"), "WNBA")
        self.assertEqual(_normalize_sport_card_code("SOCCER"), "SOC")
        self.assertEqual(_normalize_sport_card_code("TENNIS"), "TEN")
        self.assertEqual(_normalize_sport_card_code("XFB"), "CFL")
        self.assertEqual(_normalize_sport_card_code("EURO"), "EUR")
        self.assertEqual(_normalize_sport_card_code("NCAAB"), "CBB")
        self.assertEqual(_normalize_sport_card_code("MMA"), "UFC")

        now_est = datetime(2026, 11, 21, 22, 30, 0)
        # Future unstarted game
        self.assertEqual(
            _classify_game_start_state(datetime(2026, 11, 21, 23, 0, 0), "upcoming", False, True, None, None, None, now_est),
            (True, False, False),
        )
        # Unconfirmed midnight placeholder on today -> still unstarted
        self.assertEqual(
            _classify_game_start_state(datetime(2026, 11, 21, 0, 0, 0), "upcoming", False, False, None, None, None, now_est),
            (True, False, False),
        )
        # Unconfirmed midnight placeholder on yesterday -> no longer unstarted
        self.assertEqual(
            _classify_game_start_state(datetime(2026, 11, 20, 0, 0, 0), "upcoming", False, False, None, None, None, now_est),
            (False, False, False),
        )
        # Past-kickoff game without live status -> no longer unstarted
        self.assertEqual(
            _classify_game_start_state(datetime(2026, 11, 21, 21, 0, 0), "upcoming", False, True, None, None, None, now_est),
            (False, False, False),
        )
        # Live in-progress game
        self.assertEqual(
            _classify_game_start_state(datetime(2026, 11, 21, 21, 0, 0), "inprogress", False, True, "Q3 5:12", 72, 68, now_est),
            (False, True, False),
        )
        # Final game
        self.assertEqual(
            _classify_game_start_state(datetime(2026, 11, 21, 19, 0, 0), "finished", True, True, None, 102, 98, now_est),
            (False, False, True),
        )

    def test_board_sport_cards_omit_zero_unstarted_and_render_corner_counts(self):
        from collections import Counter
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.test import RequestFactory
        from sports.views import _render_board

        rf = RequestFactory()
        fake_user = SimpleNamespace(
            is_authenticated=True,
            is_staff=True,
            is_superuser=True,
            username="tester",
        )

        # Case 1: Only CFB, CBB, and SOC have games left to start
        req = rf.get("/betsy/")
        req.user = fake_user
        with (
            patch("sports.views.transaction.atomic", side_effect=lambda *a, **kw: nullcontext()),
            patch("sports.views.is_free_user", return_value=False),
            patch("sports.views.is_public_paid_request", return_value=False),
            patch("sports.views.fetch_board_rows", return_value=[]),
            patch("sports.views.load_consensus", return_value=({}, {}, "")),
            patch("sports.views.attach_consensus", return_value=None),
            patch("sports.views._fetch_sport_card_counts", return_value=Counter({"ALL": 9, "CFB": 3, "CBB": 1, "SOC": 5})),
        ):
            resp = _render_board(req, is_historical=False, is_live_board=False)

        html = resp.content.decode("utf-8")
        self.assertIn('data-sport="ALL"', html)
        self.assertIn('data-sport="CFB"', html)
        self.assertIn('data-sport="CBB"', html)
        self.assertIn('data-sport="SOC"', html)
        self.assertIn('class="sport-card-count"', html)
        self.assertIn('>9<', html)
        self.assertIn('>3<', html)
        self.assertIn('>1<', html)
        self.assertIn('>5<', html)
        for absent in ("NFL", "CFL", "NBA", "EUR", "WNBA", "MLB", "NHL", "TEN", "UFC"):
            self.assertNotIn(f'data-sport="{absent}"', html)

        # Case 2: Zero unstarted games across all sports -> only ALL remains, with no corner badge
        req_zero = rf.get("/betsy/")
        req_zero.user = fake_user
        with (
            patch("sports.views.transaction.atomic", side_effect=lambda *a, **kw: nullcontext()),
            patch("sports.views.is_free_user", return_value=False),
            patch("sports.views.is_public_paid_request", return_value=False),
            patch("sports.views.fetch_board_rows", return_value=[]),
            patch("sports.views.load_consensus", return_value=({}, {}, "")),
            patch("sports.views.attach_consensus", return_value=None),
            patch("sports.views._fetch_sport_card_counts", return_value=Counter()),
        ):
            resp_zero = _render_board(req_zero, is_historical=False, is_live_board=False)

        html_zero = resp_zero.content.decode("utf-8")
        self.assertIn('data-sport="ALL"', html_zero)
        self.assertNotIn('class="sport-card-count"', html_zero)
        for absent in ("NFL", "CFB", "CFL", "NBA", "CBB", "EUR", "WNBA", "MLB", "NHL", "SOC", "TEN", "UFC"):
            self.assertNotIn(f'data-sport="{absent}"', html_zero)


class DjangoSixFeatureUpgradeTests(TestCase):
    def test_csp_middleware_and_settings_configured(self):
        self.assertIn(
            "django.middleware.csp.ContentSecurityPolicyMiddleware",
            settings.MIDDLEWARE,
        )
        self.assertIsInstance(settings.SECURE_CSP, dict)
        self.assertIn("default-src", settings.SECURE_CSP)
        self.assertIn("script-src", settings.SECURE_CSP)
        self.assertIn("connect-src", settings.SECURE_CSP)

    def test_fetch_mode_peers_queryset(self):
        from django.db.models import FETCH_PEERS

        qs = User.objects.all().fetch_mode(FETCH_PEERS)
        # Verify QuerySet evaluates cleanly with fetch mode
        self.assertIsInstance(list(qs), list)

    def test_betsy_picks_template_partials(self):
        from django.template.loader import render_to_string

        context = {
            "rows": [
                {
                    "mid": 999,
                    "sport": "NBA",
                    "event_date": "2026-09-26",
                    "clean_pick_text": "Celtics -3.5",
                    "pick_text": "Celtics -3.5",
                    "result_label": "WON",
                    "result_class": "won",
                    "result_display": "WON",
                    "units": 1.5,
                    "units_label": "+1.5u",
                    "risk_label": "1.0u",
                    "average_score": 8.5,
                    "average_score_label": "8.5",
                    "analysis_button_state": "active",
                    "analysis_url": "#",
                    "button_text": "Analysis",
                }
            ],
            "is_public_paid": True,
            "is_vip": False,
        }
        html = render_to_string("sports/betsy_picks.html", context)
        self.assertIn("vsin-badge-won", html)
        self.assertIn("AI SCORE", html)
        self.assertIn("8.5/10", html)

    def test_django_tasks_framework_enqueue(self):
        from sports.tasks import post_slack_alert_task

        with patch("sports.tasks.WebClient") as mock_client:
            mock_instance = mock_client.return_value
            mock_instance.chat_postMessage.return_value = {"ok": True, "ts": "12345.6789"}
            with patch("sports.tasks.resolve_slack_token", return_value="xoxb-mock-token"):
                result = post_slack_alert_task.enqueue(channel="betsy", message="Test Alert")
                self.assertEqual(result.status.value, "SUCCESSFUL")
                self.assertEqual(result.return_value, {"status": "success", "ts": "12345.6789"})

    def test_check_starting_soon_alerts_task_enqueue(self):
        from sports.tasks import check_starting_soon_alerts_task

        mock_proc = MagicMock(returncode=0, stdout="Mock alerts check complete", stderr="")
        with patch("sports.tasks.subprocess.run", return_value=mock_proc):
            res = check_starting_soon_alerts_task.enqueue(dry_run=True, channel="ai-service-plays")
            self.assertEqual(res.status.value, "SUCCESSFUL")
            self.assertEqual(res.return_value["status"], "success")
            self.assertEqual(res.return_value["exit_code"], 0)

    def test_run_all_monitors_task_enqueue(self):
        from sports.tasks import run_all_monitors_task

        mock_proc = MagicMock(returncode=0, stdout="Mock run_all cycle complete", stderr="")
        with patch("sports.tasks.subprocess.run", return_value=mock_proc):
            res = run_all_monitors_task.enqueue(force_morning=False, dry_run=True)
            self.assertEqual(res.status.value, "SUCCESSFUL")
            self.assertEqual(res.return_value["status"], "success")
            self.assertEqual(res.return_value["exit_code"], 0)

    def test_run_all_includes_monitor_jd(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import run_all

        captured_tasks = []
        def mock_run_tasks(tasks, repo_dir, env):
            captured_tasks.extend(tasks)

        with patch("run_all.run_tasks_in_parallel", side_effect=mock_run_tasks), \
             patch("run_all.is_pikkit_busy", return_value=(True, {"pid": 1234, "caller": "test"})), \
             patch("subprocess.run") as mock_sub:
            mock_sub.return_value = MagicMock(returncode=0)
            run_all.run_cycle(
                str(settings.BASE_DIR.parent),
                os.environ.copy(),
                dry_run=True,
                skip_browser_splits=True,
                skip_jd=False,
            )

        task_names = [t["name"] for t in captured_tasks]
        self.assertTrue(any("VSiN NHL Picks Monitor (J.D.)" in name for name in task_names))
        jd_task = next(t for t in captured_tasks if "VSiN NHL Picks Monitor (J.D.)" in t["name"])
        self.assertTrue(any("monitor_jd.py" in str(arg) for arg in jd_task["cmd"]))
        self.assertEqual(jd_task["log"], "monitor_jd.log")

    def test_run_all_includes_rxforum(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import run_all
        import datetime
        from zoneinfo import ZoneInfo

        bg_tasks = []
        def mock_start_bg(task, repo_dir, env):
            bg_tasks.append(task)
            return {"task": task, "proc": MagicMock(poll=MagicMock(return_value=None), pid=9999), "file": MagicMock()}

        # 1. Active hours (1:00 PM EST): should spawn get_rxforum.py
        active_time = datetime.datetime(2026, 10, 7, 13, 0, tzinfo=ZoneInfo("America/New_York"))
        with patch("run_all.start_background_task", side_effect=mock_start_bg), \
             patch("run_all.run_tasks_in_parallel"), \
             patch("run_all.is_pikkit_busy", return_value=(True, {"pid": 1234, "caller": "test"})), \
             patch("datetime.datetime") as mock_dt, \
             patch("subprocess.run") as mock_sub:
            mock_dt.now.return_value = active_time
            mock_sub.return_value = MagicMock(returncode=0)

            run_all.run_cycle(
                str(settings.BASE_DIR.parent),
                os.environ.copy(),
                dry_run=True,
                skip_browser_splits=True,
                skip_rxforum=False,
            )

        rx_tasks = [t for t in bg_tasks if "TheRx Forum Service Plays Monitor" in t["name"]]
        self.assertEqual(len(rx_tasks), 1)
        self.assertTrue(any("get_rxforum.py" in str(arg) for arg in rx_tasks[0]["cmd"]))
        self.assertEqual(rx_tasks[0]["log"], "get_rxforum.log")

        # 2. Quiet hours (3:00 AM EST): should NOT spawn get_rxforum.py
        bg_tasks.clear()
        quiet_time = datetime.datetime(2026, 10, 7, 3, 0, tzinfo=ZoneInfo("America/New_York"))
        with patch("run_all.start_background_task", side_effect=mock_start_bg), \
             patch("run_all.run_tasks_in_parallel"), \
             patch("run_all.is_pikkit_busy", return_value=(True, {"pid": 1234, "caller": "test"})), \
             patch("datetime.datetime") as mock_dt, \
             patch("subprocess.run") as mock_sub:
            mock_dt.now.return_value = quiet_time
            mock_sub.return_value = MagicMock(returncode=0)

            run_all.run_cycle(
                str(settings.BASE_DIR.parent),
                os.environ.copy(),
                dry_run=True,
                skip_browser_splits=True,
                skip_rxforum=False,
            )
        rx_tasks_quiet = [t for t in bg_tasks if "TheRx Forum Service Plays Monitor" in t["name"]]
        self.assertEqual(len(rx_tasks_quiet), 0)

        # 3. Explicit skip flag: should NOT spawn get_rxforum.py
        bg_tasks.clear()
        with patch("run_all.start_background_task", side_effect=mock_start_bg), \
             patch("run_all.run_tasks_in_parallel"), \
             patch("run_all.is_pikkit_busy", return_value=(True, {"pid": 1234, "caller": "test"})), \
             patch("datetime.datetime") as mock_dt, \
             patch("subprocess.run") as mock_sub:
            mock_dt.now.return_value = active_time
            mock_sub.return_value = MagicMock(returncode=0)

            run_all.run_cycle(
                str(settings.BASE_DIR.parent),
                os.environ.copy(),
                dry_run=True,
                skip_browser_splits=True,
                skip_rxforum=True,
            )
        rx_tasks_skipped = [t for t in bg_tasks if "TheRx Forum Service Plays Monitor" in t["name"]]
        self.assertEqual(len(rx_tasks_skipped), 0)

    def test_rxforum_quiet_hours_helper(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import get_rxforum
        import datetime
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("America/New_York")
        # 1:59 AM -> Active
        self.assertTrue(get_rxforum.is_rxforum_active_hours(datetime.datetime(2026, 10, 7, 1, 59, tzinfo=tz)))
        # 2:00 AM -> Quiet
        self.assertFalse(get_rxforum.is_rxforum_active_hours(datetime.datetime(2026, 10, 7, 2, 0, tzinfo=tz)))
        # 4:30 AM -> Quiet
        self.assertFalse(get_rxforum.is_rxforum_active_hours(datetime.datetime(2026, 10, 7, 4, 30, tzinfo=tz)))
        # 6:59 AM -> Quiet
        self.assertFalse(get_rxforum.is_rxforum_active_hours(datetime.datetime(2026, 10, 7, 6, 59, tzinfo=tz)))
        # 7:00 AM -> Active
        self.assertTrue(get_rxforum.is_rxforum_active_hours(datetime.datetime(2026, 10, 7, 7, 0, tzinfo=tz)))
        # 1:00 PM -> Active
        self.assertTrue(get_rxforum.is_rxforum_active_hours(datetime.datetime(2026, 10, 7, 13, 0, tzinfo=tz)))

    def test_sicscore_picks_parsing_and_filtering(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import sicscore_picks

        mock_html = r'''
        <html>
        <body>
        <script>
        self.__next_f.push([1, "28:[\"$\",\"$L21\",null,{\"children\":[[\"$\",\"$L27\",\"50d9f073-cf6b-43e1-883f-45f79b1f6110\",{\"withBorder\":true}],[\"$\",\"$L27\",\"c1161ce0-b84c-466a-97a4-790257cab789\",{\"withBorder\":true}]]}]"]);
        self.__next_f.push([1, "{\"isoString\":\"2026-10-07T19:24:12.76+00:00\"}],[\"$\",\"$L2d\",null,{\"pickId\":\"50d9f073-cf6b-43e1-883f-45f79b1f6110\"}],{\"isoString\":\"2026-10-07T14:26:44.481+00:00\"}],[\"$\",\"$L2d\",null,{\"pickId\":\"c1161ce0-b84c-466a-97a4-790257cab789\"}]"]);
        </script>
        <div class="mantine-Card-root">
            <span class="mantine-Badge-label">NFL</span>
            <p data-testid="browser-time">Oct 7, 2026, 7:24 PM</p>
            <p data-size="xl">NFL Futures Title</p>
            <div data-size="md"><p>Ravens U11.5 -115</p></div>
        </div>
        <div class="mantine-Card-root">
            <span class="mantine-Badge-label">CFB</span>
            <p data-testid="browser-time">Oct 7, 2026, 2:26 PM</p>
            <p data-size="xl">CFB Week 6 Title</p>
            <div data-size="md"><p>FIU -6.5 -115 1 Star</p></div>
        </div>
        <div class="mantine-Card-root">
            <span class="mantine-Badge-label">NBA</span>
            <p data-testid="browser-time">Oct 7, 2026, 1:30 PM</p>
            <p data-size="xl">NBA 2026-2027 - 10/23</p>
            <div data-size="md"><p>-Atlanta Hawks ML -145 MGM 1 Star</p><p>Props</p><p>-Giannis Antetokounmpo (Miami Heat) O28.5 Points -125 FD 1 Star</p></div>
        </div>
        <div class="mantine-Card-root">
            <span class="mantine-Badge-label">MLB</span>
            <p data-testid="browser-time">Oct 7, 2026, 1:00 PM</p>
            <p data-size="xl">MLB Game</p>
            <div data-size="md"><p>Yankees ML</p></div>
        </div>
        </body>
        </html>
        '''
        posts = sicscore_picks.parse_sicscore_posts(mock_html)
        # MLB is filtered out, NFL, CFB, and NBA kept
        self.assertEqual(len(posts), 3)
        self.assertEqual(posts[0]["sport"], "NFL")
        self.assertEqual(posts[0]["pick_id"], "50d9f073-cf6b-43e1-883f-45f79b1f6110")
        self.assertEqual(posts[0]["title"], "NFL Futures Title")
        self.assertEqual(posts[1]["sport"], "CFB")
        self.assertEqual(posts[1]["pick_id"], "c1161ce0-b84c-466a-97a4-790257cab789")
        self.assertEqual(posts[2]["sport"], "NBA")
        self.assertEqual(posts[2]["title"], "NBA 2026-2027 - 10/23")

        fallback_picks = sicscore_picks.extract_picks_fallback(posts[2])
        self.assertEqual(len(fallback_picks), 2)
        self.assertEqual(fallback_picks[0]["pick_text"], "Atlanta Hawks ML -145 [1 Star]")
        self.assertFalse(fallback_picks[0]["prop"])
        self.assertEqual(fallback_picks[1]["pick_text"], "Giannis Antetokounmpo (Miami Heat) O28.5 Points -125 [1 Star]")
        self.assertTrue(fallback_picks[1]["prop"])

        # Test filter_posts_to_notify:
        # Initial run: default case -> only latest post
        to_notify_initial = sicscore_picks.filter_posts_to_notify(posts, {})
        self.assertEqual(len(to_notify_initial), 1)
        self.assertEqual(to_notify_initial[0]["pick_id"], "50d9f073-cf6b-43e1-883f-45f79b1f6110")

        # Subsequent run: last_seen is the older post -> should notify newer post
        to_notify_new = sicscore_picks.filter_posts_to_notify(posts, {"last_seen_mid": "c1161ce0-b84c-466a-97a4-790257cab789"})
        self.assertEqual(len(to_notify_new), 1)
        self.assertEqual(to_notify_new[0]["pick_id"], "50d9f073-cf6b-43e1-883f-45f79b1f6110")

        # Test pick_mid deterministic 7-digit int
        mid = sicscore_picks.pick_mid("c1161ce0-b84c-466a-97a4-790257cab789", "DrChao", "FIU -6.5 -115 [1 Star]")
        self.assertIsInstance(mid, int)
        self.assertGreater(mid, 0)
        self.assertEqual(mid, sicscore_picks.pick_mid("c1161ce0-b84c-466a-97a4-790257cab789", "DrChao", "FIU -6.5 -115 [1 Star]"))

    def test_run_scheduled_task_command(self):
        from io import StringIO
        from django.core.management import call_command

        out = StringIO()
        mock_proc = MagicMock(returncode=0, stdout="Mock alerts complete", stderr="")
        with patch("sports.tasks.subprocess.run", return_value=mock_proc):
            call_command("run_scheduled_task", "check_alerts", "--dry-run", stdout=out)
            self.assertIn("Task completed successfully", out.getvalue())

    def test_parse_browser_type_detection(self):
        from sports.middleware import parse_browser_type

        self.assertEqual(parse_browser_type("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/153.0.0.0 Safari/537.36"), "Chrome")
        self.assertEqual(parse_browser_type("Mozilla/5.0 (iPhone; CPU iPhone OS 17_4) AppleWebKit/605.1.15 Version/17.4 Mobile/15E148 Safari/604.1"), "Safari")
        self.assertEqual(parse_browser_type("curl/8.5.0"), "curl")
        self.assertEqual(parse_browser_type("betsy-watchdog/1.0"), "betsy-watchdog")

    def test_request_logging_middleware_output(self):
        from sports.middleware import RequestLoggingMiddleware
        from django.test import RequestFactory
        from django.http import HttpResponse
        from io import StringIO
        import sys

        factory = RequestFactory()
        middleware = RequestLoggingMiddleware(lambda req: HttpResponse("OK", status=200))

        # Anonymous request
        req_anon = factory.get("/admin/login/", HTTP_USER_AGENT="Mozilla/5.0 Chrome/153.0 Safari/537.36")
        captured = StringIO()
        with patch("sys.stdout", captured):
            middleware(req_anon)
        self.assertIn('"GET /admin/login/" 200 Chrome', captured.getvalue())

        # Authenticated request
        user = User.objects.create_user(username="testrunner", password="secretpassword")
        req_auth = factory.get("/betsy/board/")
        req_auth.user = user
        captured_auth = StringIO()
        with patch("sys.stdout", captured_auth):
            middleware(req_auth)
        self.assertIn('"GET /betsy/board/" 200 testrunner', captured_auth.getvalue())

    def test_runtime_boundaries_jd_vsin_and_dk_circa(self):
        from zoneinfo import ZoneInfo
        from datetime import datetime
        tz = ZoneInfo("America/New_York")

        # 1. monitor_jd.py: active only 11am to 8pm EST
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import monitor_jd
        self.assertFalse(monitor_jd.is_jd_active_hours(datetime(2026, 10, 1, 10, 59, tzinfo=tz)))
        self.assertTrue(monitor_jd.is_jd_active_hours(datetime(2026, 10, 1, 11, 0, tzinfo=tz)))
        self.assertTrue(monitor_jd.is_jd_active_hours(datetime(2026, 10, 1, 18, 0, tzinfo=tz)))
        self.assertTrue(monitor_jd.is_jd_active_hours(datetime(2026, 10, 1, 20, 0, tzinfo=tz)))
        self.assertFalse(monitor_jd.is_jd_active_hours(datetime(2026, 10, 1, 20, 1, tzinfo=tz)))
        self.assertFalse(monitor_jd.is_jd_active_hours(datetime(2026, 10, 1, 3, 0, tzinfo=tz)))

        # 2. VSiN picks polling: active 7am to 2am EST, break 2am to 7am EST
        from sports.vsin import is_vsin_picks_active_hours, refresh_vsin_picks_with_slack
        self.assertTrue(is_vsin_picks_active_hours(datetime(2026, 10, 1, 1, 59, tzinfo=tz)))
        self.assertFalse(is_vsin_picks_active_hours(datetime(2026, 10, 1, 2, 0, tzinfo=tz)))
        self.assertFalse(is_vsin_picks_active_hours(datetime(2026, 10, 1, 4, 30, tzinfo=tz)))
        self.assertFalse(is_vsin_picks_active_hours(datetime(2026, 10, 1, 6, 59, tzinfo=tz)))
        self.assertTrue(is_vsin_picks_active_hours(datetime(2026, 10, 1, 7, 0, tzinfo=tz)))
        self.assertTrue(is_vsin_picks_active_hours(datetime(2026, 10, 1, 12, 0, tzinfo=tz)))

        with patch("sports.vsin.is_vsin_picks_active_hours", return_value=False):
            res_break = refresh_vsin_picks_with_slack(post_to_slack=False, force=False)
            self.assertEqual(res_break.get("status"), "overnight_break")

        # 3. update_dk_circa_browser.py: active 7am to 2am EST, break 2am to 7am EST
        import update_dk_circa_browser
        self.assertTrue(update_dk_circa_browser.is_dk_circa_active_hours(datetime(2026, 10, 1, 1, 59, tzinfo=tz)))
        self.assertFalse(update_dk_circa_browser.is_dk_circa_active_hours(datetime(2026, 10, 1, 2, 0, tzinfo=tz)))
        self.assertFalse(update_dk_circa_browser.is_dk_circa_active_hours(datetime(2026, 10, 1, 5, 0, tzinfo=tz)))
        self.assertFalse(update_dk_circa_browser.is_dk_circa_active_hours(datetime(2026, 10, 1, 6, 59, tzinfo=tz)))
        self.assertTrue(update_dk_circa_browser.is_dk_circa_active_hours(datetime(2026, 10, 1, 7, 0, tzinfo=tz)))

        with patch("update_dk_circa_browser.is_dk_circa_active_hours", return_value=False):
            self.assertEqual(update_dk_circa_browser.poll_browser_splits(force=False), 0)

    def test_dr_chao_health_grades_alert_defaults(self):
        """Verify Dr. Chao health grades alerts route directly to #sicsports without interactive button."""
        import inspect
        from update_sicscore_gametime import send_chao_health_grades_alert, build_health_grades_slack_blocks

        # 1. Verify function signatures and parameter defaults
        sig_alert = inspect.signature(send_chao_health_grades_alert)
        self.assertEqual(sig_alert.parameters["channel"].default, "sicsports")
        self.assertFalse(sig_alert.parameters["with_button"].default)

        sig_blocks = inspect.signature(build_health_grades_slack_blocks)
        self.assertEqual(sig_blocks.parameters["target_channel"].default, "sicsports")
        self.assertFalse(sig_blocks.parameters["with_button"].default)

        # 2. Verify alert dispatch defaults to #sicsports with no interactive buttons
        sample_games = [{
            'away_team': 'Kansas City Chiefs',
            'home_team': 'Baltimore Ravens',
            'away_score': 85.5,
            'home_score': 80.2,
            'sic_edge': 5.3,
            'game_datetime': '2026-10-04 13:00',
            'spread': '-3.5',
            'over_under': '47.5',
            'season': 2026,
            'week': 5,
            'sport': 'NFL'
        }]

        from post_slack import CHANNEL_ID_MAP
        expected_channel = CHANNEL_ID_MAP.get('sicsports', '#sicsports')

        with patch('post_slack.resolve_slack_token', return_value=('xoxb-fake-token', 'env')), \
             patch('slack_sdk.WebClient') as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.chat_postMessage.return_value = {'ok': True, 'ts': '12345.678'}

            # Run default call
            res = send_chao_health_grades_alert(sample_games)
            self.assertTrue(res)
            mock_client.chat_postMessage.assert_called_once()
            kwargs = mock_client.chat_postMessage.call_args[1]

            # Direct to sicsports channel ID
            self.assertEqual(kwargs['channel'], expected_channel)
            # No interactive button blocks
            self.assertNotIn('blocks', kwargs)
            self.assertIn('Dr. Chao', kwargs['text'])

    def test_pikkit_backfill_search_generate_queries(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from pikkit_backfill_search import generate_search_queries

        queries = generate_search_queries("Tennessee Tech", "W Carolina", sport="CFB")
        self.assertIn("Tennessee Tech", queries)
        self.assertIn("Western Carolina", queries)

        queries_harvard = generate_search_queries("Colgate", "Harvard", sport="CFB")
        self.assertIn("Colgate", queries_harvard)
        self.assertIn("Harvard", queries_harvard)

    def test_pikkit_backfill_search_candidate_matching(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from pikkit_backfill_search import is_candidate_event_match

        mock_event = {
            "_id": "6a2fcd5ee5287fb776f69fa1",
            "event_info": {
                "away": {"full": "Colgate Raiders"},
                "home": {"full": "Harvard Crimson"},
            },
        }
        row = {
            "away_team": "Colgate",
            "home_team": "Harvard",
            "sport": "CFB",
        }
        self.assertTrue(is_candidate_event_match(mock_event, row))

        # Mismatch
        mismatch_row = {
            "away_team": "Alabama",
            "home_team": "Georgia",
            "sport": "CFB",
        }
        self.assertFalse(is_candidate_event_match(mock_event, mismatch_row))

    def test_run_all_check_unlinked_upcoming_games(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import run_all

        with patch("psycopg2.connect") as mock_conn:
            mock_cur = MagicMock()
            mock_cur.fetchone.return_value = [3]
            mock_conn.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value = mock_cur

            count = run_all.check_unlinked_upcoming_games(upcoming_hours=4.0)
            self.assertEqual(count, 3)

    def test_run_all_targeted_backfill_triggers(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import run_all

        captured_commands = []
        def mock_sub_run(cmd, *args, **kwargs):
            captured_commands.append(cmd)
            return MagicMock(returncode=0)

        with patch("run_all.check_unlinked_upcoming_games", return_value=2), \
             patch("run_all.run_tasks_in_parallel"), \
             patch("run_all.is_pikkit_busy", return_value=(True, {"pid": 1234, "caller": "test"})), \
             patch("subprocess.run", side_effect=mock_sub_run):

            run_all.run_cycle(
                str(settings.BASE_DIR.parent),
                os.environ.copy(),
                dry_run=True,
                skip_browser_splits=True,
                skip_jd=True,
                skip_backfill=False,
            )

        backfill_cmd = next((cmd for cmd in captured_commands if any("pikkit_backfill_search.py" in str(c) for c in cmd)), None)
        self.assertIsNotNone(backfill_cmd)
        self.assertIn("--upcoming-hours", backfill_cmd)
        self.assertIn("4", backfill_cmd)
        self.assertIn("--delay", backfill_cmd)
        self.assertIn("10.0", backfill_cmd)
        self.assertIn("--dry-run", backfill_cmd)

    def test_pikkit_backfill_search_misses_marking(self):
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from pikkit_backfill_search import mark_game_searched_miss, unmark_game_searched_miss, ensure_misses_table

        mock_cur = MagicMock()
        ensure_misses_table(mock_cur)
        self.assertTrue(mock_cur.execute.called)
        ddl = mock_cur.execute.call_args[0][0]
        self.assertIn("sports.pikkit_search_misses", ddl)

        mock_cur.reset_mock()
        row = {"id": 12345, "sport": "CFB", "away_team": "Team A", "home_team": "Team B"}
        mark_game_searched_miss(mock_cur, row)
        self.assertTrue(mock_cur.execute.called)
        insert_sql = mock_cur.execute.call_args[0][0]
        self.assertIn("sports.pikkit_search_misses", insert_sql)
        self.assertIn("ON CONFLICT", insert_sql)

        mock_cur.reset_mock()
        unmark_game_searched_miss(mock_cur, 12345)
        self.assertTrue(mock_cur.execute.called)
        delete_sql = mock_cur.execute.call_args[0][0]
        self.assertIn("DELETE FROM sports.pikkit_search_misses", delete_sql)

    def test_euroleague_decision_tree_and_sport_button(self):
        from sports.board import SPORT_CHOICES, evaluate_decision_tree_game, normalize_board_row
        from check_starting_soon_alerts import sport_channel_for
        from post_slack import CHANNEL_ID_MAP

        self.assertIn("EUR", SPORT_CHOICES)
        self.assertEqual(sport_channel_for("EUR"), "euro")
        self.assertEqual(CHANNEL_ID_MAP.get("euro"), "C0CBNUS854N")

        # 1. Road Dog Sharp ML Cash (Fenerbahce @ Olympiacos: sp=-1.5, ml_tix=21, ml_cash=83 -> ml_gap_h = -62)
        raw_road_dog = {
            "id": 2523223,
            "sport": "EUR",
            "away_team": "Fenerbahce",
            "home_team": "Olympiacos",
            "line_spread_dk": -1.5,
            "tickets_dk": 0,
            "cash_dk": 0,
            "line_moneyline_dk": -130.0,
            "tickets_dk_ml": 25,
            "cash_dk_ml": 92,
            "tickets_pp_ml": 21,
            "cash_pp_ml": 83,
            "is_final": False,
        }
        norm_road = normalize_board_row(raw_road_dog)
        dt_road = evaluate_decision_tree_game(norm_road, min_sources=1)
        self.assertTrue(dt_road["qualifies"])
        self.assertEqual(dt_road["leaf_id"], "EUR_RoadDog_MLCash")
        self.assertEqual(dt_road["recommended_pick"], "away")

        # 2. Home Dog Sharp Spread Cash (sp=+3.5, sp_tix=65, sp_cash=35 -> sp_gap_h = +30)
        raw_home_dog = {
            "id": 2523999,
            "sport": "EUR",
            "away_team": "Real Madrid",
            "home_team": "Virtus Bologna",
            "line_spread_dk": 3.5,
            "tickets_pp": 65,
            "cash_pp": 35,
            "line_moneyline_dk": 140.0,
            "tickets_pp_ml": 60,
            "cash_pp_ml": 55,
            "is_final": False,
        }
        norm_home = normalize_board_row(raw_home_dog)
        dt_home = evaluate_decision_tree_game(norm_home, min_sources=1)
        self.assertTrue(dt_home["qualifies"])
        self.assertEqual(dt_home["leaf_id"], "EUR_HomeDog_SpCash")
        self.assertEqual(dt_home["recommended_pick"], "home")

        # 3. Home Dog Public Fade ML (Valencia @ Paris: sp=+4.5, ml_tix=80, ml_cash=77 -> ml_gap_h = +3)
        raw_paris = {
            "id": 2523158,
            "sport": "EUR",
            "away_team": "Valencia Basket Club",
            "home_team": "Paris",
            "line_spread_dk": 4.5,
            "tickets_pp": 100,
            "cash_pp": 100,
            "line_moneyline_dk": 160.0,
            "tickets_pp_ml": 80,
            "cash_pp_ml": 77,
            "is_final": False,
        }
        norm_paris = normalize_board_row(raw_paris)
        dt_paris = evaluate_decision_tree_game(norm_paris, min_sources=1)
        self.assertTrue(dt_paris["qualifies"])
        self.assertEqual(dt_paris["leaf_id"], "EUR_HomeDog_PublicFadeML")
        self.assertEqual(dt_paris["recommended_pick"], "home")

    def test_alert_accuracy_rules_and_lm_rlm_display(self):
        import sys
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from check_starting_soon_alerts import (
            compute_oriented_lm_pct,
            format_alert_lm_rlm_label,
            evaluate_sport_channel_qualification,
        )
        from post_slack import parse_alert_line, format_alert_card_text

        # 1. Oriented LM% / RLM% calculation & Slack card rendering
        raw_game = {
            "lm_spread_change_pk": -4.5,  # moved toward AWAY
            "lm_ml_change_pk": 3.2,       # moved toward HOME
            "lm_total_change_pk": -2.8,   # moved toward UNDER
        }
        # Spread AWAY -> aligned with -4.5 -> +4.5% LM (Steam)
        lm_away, has_lm = compute_oriented_lm_pct(raw_game, "spread", "away")
        self.assertTrue(has_lm)
        self.assertEqual(lm_away, 4.5)
        self.assertEqual(format_alert_lm_rlm_label(raw_game, "spread", "away"), "+4.5% LM (Steam)")

        # Spread HOME -> against -4.5 -> -4.5% RLM (Against Move)
        lm_home, _ = compute_oriented_lm_pct(raw_game, "spread", "home")
        self.assertEqual(lm_home, -4.5)
        self.assertEqual(format_alert_lm_rlm_label(raw_game, "spread", "home"), "-4.5% RLM (Against Move)")

        # Total OVER -> against -2.8 -> -2.8% RLM (Against Move)
        self.assertEqual(format_alert_lm_rlm_label(raw_game, "total", "over"), "-2.8% RLM (Against Move)")
        # Total UNDER -> aligned with -2.8 -> +2.8% LM (Steam)
        self.assertEqual(format_alert_lm_rlm_label(raw_game, "total", "under"), "+2.8% LM (Steam)")

        # Verify post_slack parses pk_move and renders *PK Line Movement:* directly on alert card
        sample_msg = (
            "30 MIN WARNING: 7:00 PM EDT CFB Take Texas (-3.5 Points) against rotation number: 102 "
            "threshold: >25.0 Gap/Source matchup: Oklahoma @ Texas volume: $85,000 "
            "pk_move: -4.5% RLM (Against Move) avg_cash: 68% avg_tickets: 42% ai_score: 7.5/10"
        )
        parsed = parse_alert_line(sample_msg)
        self.assertEqual(parsed.get("pk_move"), "-4.5% RLM (Against Move)")
        card_text = format_alert_card_text(parsed)
        self.assertIn("*PK Line Movement:* -4.5% RLM (Against Move)", card_text)

        # 2. Global Rule A1: Block GPT-OSS solo-carry when Avg(OpenAI, Gemini) < 7.0
        solo_carry_results = [
            {"provider": "openai", "score": 6.8, "status": "complete"},
            {"provider": "gemini", "score": 6.8, "status": "complete"},
            {"provider": "gpt_oss", "score": 8.5, "status": "complete"},
        ]
        ok_solo, reason_solo = evaluate_sport_channel_qualification(
            "MLB", "moneyline", "home", 7.37, results=solo_carry_results
        )
        self.assertFalse(ok_solo)
        self.assertIn("solo-carry", reason_solo)

        # Solid consensus where OpenAI+Gemini >= 7.0 passes
        consensus_results = [
            {"provider": "openai", "score": 7.4, "status": "complete"},
            {"provider": "gemini", "score": 7.6, "status": "complete"},
            {"provider": "gpt_oss", "score": 7.8, "status": "complete"},
        ]
        ok_cons, _ = evaluate_sport_channel_qualification(
            "MLB", "moneyline", "home", 7.6, results=consensus_results
        )
        self.assertTrue(ok_cons)

        # 3. Global Rule A2: Restrict Team Totals to NFL only
        ok_tt_nhl, _ = evaluate_sport_channel_qualification(
            "NHL", "team_total", "home_over", 7.6, results=consensus_results
        )
        self.assertFalse(ok_tt_nhl)
        ok_tt_nfl, _ = evaluate_sport_channel_qualification(
            "NFL", "team_total", "home_over", 7.6, results=consensus_results
        )
        self.assertTrue(ok_tt_nfl)

        # 4. B1 Soccer: 25 <= gap < 35 and LM < +2.0% passes; gap >= 35 or LM >= +2.0% fails
        ok_soc_good, _ = evaluate_sport_channel_qualification(
            "SOC",
            "moneyline",
            "home",
            7.4,
            results=consensus_results,
            markets={"moneyline": {"combined_gap": 29.0, "source_count": 1}},
            raw_game={"lm_ml_change_pk": 0.5},
        )
        self.assertTrue(ok_soc_good)

        ok_soc_big_gap, _ = evaluate_sport_channel_qualification(
            "SOC",
            "moneyline",
            "home",
            7.4,
            results=consensus_results,
            markets={"moneyline": {"combined_gap": 42.0, "source_count": 1}},
            raw_game={"lm_ml_change_pk": 0.5},
        )
        self.assertFalse(ok_soc_big_gap)

        ok_soc_steam, _ = evaluate_sport_channel_qualification(
            "SOC",
            "total",
            "over",
            7.4,
            results=consensus_results,
            markets={"total": {"combined_gap": 28.0, "source_count": 1}},
            raw_game={"lm_total_change_pk": 3.5},
        )
        self.assertFalse(ok_soc_steam)

        # 5. B2 NHL: Moneyline & Total allowed; puckline spread gated
        ok_nhl_ml, _ = evaluate_sport_channel_qualification(
            "NHL", "moneyline", "away", 7.4, results=consensus_results
        )
        self.assertTrue(ok_nhl_ml)
        ok_nhl_sp, _ = evaluate_sport_channel_qualification(
            "NHL", "spread", "away", 7.4, results=consensus_results
        )
        self.assertFalse(ok_nhl_sp)

        # 6. B3 NFL: Spread allowed (including OAI+Gem >= 7.0 + AvgGap/Src >= 20); ML gated
        ok_nfl_ml, _ = evaluate_sport_channel_qualification(
            "NFL", "moneyline", "home", 7.5, results=consensus_results
        )
        self.assertFalse(ok_nfl_ml)
        nfl_og_results = [
            {"provider": "openai", "score": 7.2, "status": "complete"},
            {"provider": "gemini", "score": 7.0, "status": "complete"},
            {"provider": "gpt_oss", "score": 6.8, "status": "complete"},
        ]
        ok_nfl_gap20, _ = evaluate_sport_channel_qualification(
            "NFL",
            "spread",
            "home",
            7.0,
            results=nfl_og_results,
            markets={"spread": {"combined_gap": 48.0, "source_count": 2}},
        )
        self.assertTrue(ok_nfl_gap20)

        # 7. B4 CFB: Negative RLM (< 0%) gated; LM >= 0% allowed
        ok_cfb_rlm, _ = evaluate_sport_channel_qualification(
            "CFB",
            "spread",
            "home",
            7.5,
            results=consensus_results,
            raw_game={"lm_spread_change_pk": -2.5},
        )
        self.assertFalse(ok_cfb_rlm)
        ok_cfb_ok, _ = evaluate_sport_channel_qualification(
            "CFB",
            "spread",
            "home",
            7.5,
            results=consensus_results,
            raw_game={"lm_spread_change_pk": 1.5},
        )
        self.assertTrue(ok_cfb_ok)

        # 8. B4 NBA: Low-gap (<20/src) with Gemini < 7.5 gated; Gemini >= 7.5 or AvgGap/Src >= 20 allowed
        nba_low_gem = [
            {"provider": "openai", "score": 7.4, "status": "complete"},
            {"provider": "gemini", "score": 6.8, "status": "complete"},
            {"provider": "gpt_oss", "score": 7.8, "status": "complete"},
        ]
        ok_nba_low, _ = evaluate_sport_channel_qualification(
            "NBA",
            "spread",
            "away",
            7.33,
            results=nba_low_gem,
            markets={"spread": {"combined_gap": 24.0, "source_count": 2}},
        )
        self.assertFalse(ok_nba_low)
        ok_nba_high_gap, _ = evaluate_sport_channel_qualification(
            "NBA",
            "spread",
            "away",
            7.33,
            results=nba_low_gem,
            markets={"spread": {"combined_gap": 46.0, "source_count": 2}},
        )
        self.assertTrue(ok_nba_high_gap)

    def test_morning_alert_summary_rule_verification_and_overfitting_guard(self):
        import sys
        from datetime import date, timedelta
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import morning_alert_summary as mas

        target_dt = date(2026, 10, 25)
        rows = []
        # Create 20 Kept wins/losses and 10 Filtered-out losses across 30 days
        for i in range(20):
            rows.append({
                "gid": 1000 + i,
                "sport": "CFB",
                "date": target_dt if i == 0 else (target_dt - timedelta(days=(i % 10) + 1)),
                "away": "AwayTeam",
                "home": "HomeTeam",
                "market": "spread",
                "pick": "home",
                "selection_text": "Home -3.5",
                "outcome": "WIN" if i < 14 else "LOSS",
                "result_score": "28-17",
                "units": 1.0 if i < 14 else -1.1,
                "risk": 1.1,
                "avg_score": 7.5,
                "openai": 7.4,
                "gemini": 7.5,
                "gpt_oss": 7.6,
                "claude": 7.3,
                "grok": None,
                "super_score": 7.4,
                "m_gap": 44.0,
                "side_comb_gap": 44.0,
                "avg_gap_per_src": 22.0,
                "vol": 120000.0,
                "oriented_lm": 2.5,
                "oriented_rlm": 0.0,
                "is_dt": True,
                "is_health_dt": False,
                "trigs": [],
                "in_sport_channel": True,
            })
        for j in range(10):
            rows.append({
                "gid": 2000 + j,
                "sport": "CFB",
                "date": target_dt if j == 0 else (target_dt - timedelta(days=(j % 10) + 1)),
                "away": "TrapAway",
                "home": "TrapHome",
                "market": "spread",
                "pick": "home",
                "selection_text": "TrapHome -6.5",
                "outcome": "LOSS" if j < 8 else "WIN",
                "result_score": "14-24",
                "units": -1.1 if j < 8 else 1.0,
                "risk": 1.1,
                "avg_score": 7.37,
                "openai": 6.8,
                "gemini": 6.8,
                "gpt_oss": 8.5,
                "claude": 6.5,
                "grok": None,
                "super_score": 6.6,
                "m_gap": 24.0,
                "side_comb_gap": 24.0,
                "avg_gap_per_src": 12.0,
                "vol": 45000.0,
                "oriented_lm": -3.5,  # Negative RLM
                "oriented_rlm": -1.0,
                "is_dt": False,
                "is_health_dt": False,
                "trigs": [],
                "in_sport_channel": False,
            })

        verif_text, verif_stats = mas.build_active_rule_verification_summary("CFB", rows, target_dt)
        self.assertIn("Active CFB Rule", verif_text)
        self.assertIn("Holding Edge", verif_text)
        self.assertEqual(verif_stats["kept_90d"]["wins"], 14)
        self.assertEqual(verif_stats["cut_90d"]["losses"], 8)

        # Verify orthogonal subsets enforce N >= 10 when total pool >= 25
        _, _, ortho = mas.compute_orthogonal_subsets(rows, target_dt, lookback_days=90)
        self.assertTrue(all(item["n"] >= 10 for item in ortho))

        # Verify Slack payload is concise, table-free, channel-only, and tracks 45d window
        ch_name, full_text, blocks = mas.build_sport_slack_payload("CFB", target_dt, rows, dry_run=True)
        self.assertEqual(ch_name, "cfb")
        self.assertIn("Record Summary", full_text)
        self.assertIn("45d:", full_text)
        self.assertNotIn("```", full_text)
        self.assertNotIn("All Triggered", full_text)

    def test_soccer_recap_category_breakdown_and_3way_ml_draw_grading(self):
        import sys
        from datetime import date
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import morning_alert_summary as mas
        from sports.board import grade_market_outcome

        # 3-way soccer ML draw must return "draw" (not "push")
        draw_game = {
            "sport": "SOC",
            "is_final": True,
            "home_score": 1,
            "away_score": 1,
            "cover_ml": 0,
        }
        self.assertEqual(grade_market_outcome(draw_game, "moneyline", None, pick="home"), "draw")
        self.assertEqual(grade_market_outcome(draw_game, "moneyline", None, pick="away"), "draw")

        # Classification: MLS vs EURO vs WORLD
        self.assertEqual(mas.classify_soccer_category("Columbus Crew", "CHI Fire", "SOC"), "MLS")
        self.assertEqual(mas.classify_soccer_category("Tottenham", "Leeds", "SOC"), "EURO")
        self.assertEqual(mas.classify_soccer_category("Argentina", "France", "SOC"), "WORLD")
        self.assertEqual(mas.classify_soccer_category("Mexico", "USA", "SOC"), "WORLD")

    def test_gpt_plays_fades_units_roi_magic_stick_and_admin_gating(self):
        from django.contrib.auth.models import User
        from django.urls import reverse
        from .models import UserProfile
        from .views import (
            _extract_bet_type_and_exact_spread,
            _extract_specialist_stake_info,
            _evaluate_row_derivative_pivot,
            _net_units_for_outcome,
            _parse_american_odds,
            _should_show_today_yesterday_option,
        )

        # 0. Verify "Today + Yesterday" time-gating rule (after 5pm Sat/Sun, after 9pm weekdays)
        from datetime import datetime as _dt
        self.assertFalse(_should_show_today_yesterday_option(_dt(2026, 11, 25, 20, 30)))  # Wed 8:30 PM -> hidden
        self.assertTrue(_should_show_today_yesterday_option(_dt(2026, 11, 25, 21, 0)))    # Wed 9:00 PM -> shown
        self.assertFalse(_should_show_today_yesterday_option(_dt(2026, 11, 28, 16, 59)))  # Sat 4:59 PM -> hidden
        self.assertTrue(_should_show_today_yesterday_option(_dt(2026, 11, 28, 17, 0)))    # Sat 5:00 PM -> shown
        self.assertTrue(_should_show_today_yesterday_option(_dt(2026, 11, 29, 18, 15)))   # Sun 6:15 PM -> shown

        # 1. American odds, exact spread, bet type & stake-weighted unit math (Chao 1*-3* & JD 1u-4u+)
        self.assertEqual(_parse_american_odds("Minnesota Vikings +3 -118 [2 Stars]"), -118)
        self.assertEqual(_parse_american_odds("Money Line - Wizards (+217) at Raptors"), 217)
        self.assertEqual(_parse_american_odds("Ryan Leonard 2+ shots on goal/Over 6 (+145) [4u SOG Parlay]"), 145)
        self.assertAlmostEqual(_net_units_for_outcome(True, -110), 0.91, places=2)
        self.assertAlmostEqual(_net_units_for_outcome(True, 217), 2.17, places=2)
        self.assertAlmostEqual(_net_units_for_outcome(False, -118), -1.00, places=2)
        self.assertAlmostEqual(_net_units_for_outcome(True, -110, stake_units=3.0), 2.73, places=2)
        self.assertAlmostEqual(_net_units_for_outcome(False, -110, stake_units=2.0), -2.00, places=2)
        self.assertAlmostEqual(_net_units_for_outcome(True, -130, stake_units=2.0), 1.54, places=2)
        self.assertAlmostEqual(_net_units_for_outcome(True, -125, stake_units=3.0), 2.40, places=2)
        self.assertAlmostEqual(_net_units_for_outcome(True, 145, stake_units=4.0), 5.80, places=2)

        self.assertEqual(_extract_specialist_stake_info("Princeton +3.5 -110 [1 Star]", "DrChao")["units"], 1.0)
        self.assertEqual(_extract_specialist_stake_info("Cincinnati Bengals -4.5 -110 [2 Stars]", "DrChao")["units"], 2.0)
        self.assertEqual(_extract_specialist_stake_info("Tulane +2 -110 [3 Stars]", "DrChao")["units"], 3.0)
        self.assertEqual(_extract_specialist_stake_info("Chiefs -3 -110 3*", "DrChao")["units"], 3.0)
        self.assertEqual(_extract_specialist_stake_info("Brock Boeser 1+ assist (+150) [1u]", "Jonathan Davis")["units"], 1.0)
        self.assertEqual(_extract_specialist_stake_info("Caps/Flyers Over 6 (-130) [2u Play]", "Jonathan Davis")["units"], 2.0)
        self.assertEqual(_extract_specialist_stake_info("Horvat and Leonard (Wash) 2+ shots on goal each (-125) [3u Play]", "Jonathan Davis")["units"], 3.0)
        self.assertEqual(_extract_specialist_stake_info("Ryan Leonard 2+ shots on goal/Over 6 (+145) [4u SOG Parlay]", "Jonathan Davis")["units"], 4.0)

        bt_sp, sp_line, _ = _extract_bet_type_and_exact_spread(
            "Oregon -17.5 -113 [1 Star]", False, False, "Oregon Ducks", "Michigan ST Spartans"
        )
        self.assertEqual(bt_sp, "Spread")
        self.assertIn("Michigan ST Spartans +17.5", sp_line)

        # 2. Derivative Pivot + "Loss Turned Into a Win" Magic Stick evaluation
        # Example: Spurs -9.5 Recommended Play LOST (Pistons 105 @ Spurs 93),
        # while OpenAI & Gemini shared Pistons Team Total Under 106.0 -> WON (105 < 106.0)!
        provs = [
            {
                "key": "openai",
                "score": 6.1,
                "text": "1. Pistons Team Total Under 106.0: Superior derivative angle to isolate San Antonio's half-court pace.",
            },
            {
                "key": "gemini",
                "score": 6.0,
                "text": "Preferred Derivative — Pistons Team Total Under 106.0 (7.1/10): Better value than laying -9.5 full game.",
            },
            {"key": "claude", "score": 5.9, "text": ""},
        ]
        deriv = _evaluate_row_derivative_pivot(
            pick_text="San Antonio Spurs -9.5 -110 [1 Star]",
            is_prop=False,
            providers=provs,
            eff_score=6.0,
            is_rec=True,
            away_team="Pistons",
            home_team="Spurs",
            db_matches=True,
            away_sc=105.0,
            home_sc=93.0,
            away_reg_sc=105.0,
            home_reg_sc=93.0,
            is_final=True,
        )
        self.assertIsNotNone(deriv)
        self.assertEqual(deriv["shared_models"], ["OpenAI", "Gemini"])
        self.assertTrue(deriv["deriv_won"])
        self.assertIn("Pistons Team Total UNDER 106", deriv["label"])
        self.assertIn("Pistons: 105 pts", deriv["deriv_score_display"])
        self.assertGreater(deriv["deriv_ai_score"], 6.5)

        # Analog cross-talk guard: unrelated team ("Magic Team Total Under 102.5") on Kings @ Lakers is ignored
        bad_analog_provs = [
            {"key": "openai", "score": 5.2, "text": "Superior Alternative: Magic Team Total Under 102.5 is cleaner."},
            {"key": "gemini", "score": 5.4, "text": "Preferred Derivative: Nets Team Total Under 102.5 looks better."},
        ]
        self.assertIsNone(
            _evaluate_row_derivative_pivot(
                "Kings +3.5 -110", False, bad_analog_provs, 5.3, False,
                "Kings", "Lakers", True, 104.0, 106.0, 104.0, 106.0, True,
            )
        )

        # 3. Role Gating + End-to-End HTML Rendering (ROI, Units, Derivative Score, Magic Stick, VIP Analysis Link)
        from django.db import connection
        from .models import VsinPick
        with connection.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS sports;")
            cur.execute("CREATE SCHEMA IF NOT EXISTS temp;")
            cur.execute("DROP TABLE IF EXISTS temp.picks;")
            cur.execute("DROP TABLE IF EXISTS sports.data;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sports.data (
                    id integer PRIMARY KEY,
                    sport text,
                    away_team text,
                    home_team text,
                    date timestamp without time zone,
                    away_score numeric(6,2),
                    home_score numeric(6,2),
                    away_reg_score integer,
                    home_reg_score integer,
                    status text,
                    is_final boolean DEFAULT false,
                    is_overtime boolean DEFAULT false,
                    live_clock text,
                    close double precision,
                    close_t double precision,
                    close_ml double precision,
                    total double precision,
                    line_spread_dk double precision,
                    line_total_dk double precision,
                    line_moneyline_dk double precision,
                    tickets_sbd numeric,
                    cash_sbd numeric,
                    tickets_sbd_t numeric,
                    cash_sbd_t numeric,
                    tickets_sbd_ml numeric,
                    cash_sbd_ml numeric,
                    trending_total double precision,
                    trending_to text,
                    covers_cover_by text,
                    live_spread double precision,
                    live_spread_juice integer,
                    live_total double precision,
                    live_total_juice integer,
                    live_moneyline double precision,
                    live_odds_book text
                );
                """
            )
        with connection.schema_editor() as se:
            se.create_model(VsinPick)
        with connection.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sports.data (id, sport, away_team, home_team, date, away_score, home_score, away_reg_score, home_reg_score, status, is_final)
                VALUES (990001, 'NBA', 'Pistons', 'Spurs', NOW() - INTERVAL '1 day', 105, 93, 105, 93, 'finished', true)
                ON CONFLICT (id) DO NOTHING;
                """
            )
            cur.execute(
                """
                INSERT INTO temp.picks (
                    mid, sports_data_id, sport, expert_name, pick_text, prop, result,
                    average_score, score_openai, score_gemini,
                    prediction_openai_text, prediction_gemini_text, created_at
                ) VALUES (
                    880001, 990001, 'NBA', 'DrChao', 'San Antonio Spurs -9.5 -110 [1 Star]', false, false,
                    6.05, 6.1, 6.0,
                    'Preferred Derivative: Pistons Team Total Under 106.0 is cleaner and avoids blowout variance.',
                    'Superior Angle: Pistons Team Total Under 106.0 (7.0/10) isolates the pace edge.',
                    NOW()
                )
                ON CONFLICT (mid) DO NOTHING;
                """
            )
            # Create health_grades_gametime + derivative_pivot_decisions tables for new feature checks
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sports.health_grades_gametime (
                    id serial PRIMARY KEY,
                    sports_data_id integer,
                    sport text,
                    team text,
                    team_overall numeric,
                    sic_edge numeric
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sports.derivative_pivot_decisions (
                    mid bigint NOT NULL,
                    candidate_key text NOT NULL,
                    should_pivot boolean NOT NULL,
                    confidence numeric(4,2),
                    canonical_line text,
                    rationale text,
                    model_used text DEFAULT 'gemini-4-neon-xhigh',
                    decided_at timestamptz DEFAULT NOW(),
                    PRIMARY KEY (mid, candidate_key)
                );
                """
            )
            # Game 990002: 10+ SIC Grade Diff (Bengals 88.0 vs Commanders 74.5 -> Δ 13.5)
            cur.execute(
                """
                INSERT INTO sports.data (id, sport, away_team, home_team, date, away_score, home_score, away_reg_score, home_reg_score, status, is_final, is_overtime)
                VALUES
                    (990002, 'NFL', 'Commanders', 'Bengals', NOW() - INTERVAL '1 day', 17, 27, 17, 27, 'finished', true, false),
                    (990003, 'NFL', 'Browns', 'Saints', NOW() - INTERVAL '1 day', 22, 23, 16, 16, 'finished', true, true),
                    (990004, 'NBA', 'Wizards', 'Raptors', NOW() - INTERVAL '1 day', 108, 120, 108, 120, 'finished', true, false),
                    (990005, 'NBA', 'Heat', '76ers', NOW() - INTERVAL '1 day', 104, 111, 104, 111, 'finished', true, false),
                    (990006, 'NHL', 'Philadelphia', 'Washington', NOW() - INTERVAL '2 hours', 3, 7, 3, 7, 'finished', true, false)
                ON CONFLICT (id) DO NOTHING;
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sports.pikkit_prop_markets (
                    id serial PRIMARY KEY,
                    linked_mid bigint,
                    sports_data_id integer,
                    player_name text,
                    stat_type text,
                    line_value double precision,
                    actual_stat double precision
                );
                INSERT INTO sports.pikkit_prop_markets (linked_mid, sports_data_id, player_name, stat_type, line_value, actual_stat)
                VALUES (880007, 990005, 'Bam Adebayo', 'points', 18.5, 14.0);
                """
            )
            cur.execute(
                """
                INSERT INTO sports.health_grades_gametime (sports_data_id, sport, team, team_overall, sic_edge)
                VALUES
                    (990002, 'NFL', 'WAS', 74.5, 13.5),
                    (990002, 'NFL', 'CIN', 88.0, 13.5);
                """
            )
            # 880002: DrChao Sub-4.0 AI score (3.20) on 13.5 Grade Diff -> MUST NEVER REVERSE into Fade!
            # 880003: DrChao Under 41.5 on OT game (16-16 reg = 32 < 41.5, 22-23 OT = 45) -> Reg Under = WIN!
            # 880004: Matt Youmans (>= 6.5 VSiN Specialist) Win->Loss pivot -> shows 🤦 Win Turned Into a Loss!
            # 880005 & 880006 & 880012: Jensen Lewis, Dustin Swedelson, Zachary Cohen -> MUST be excluded!
            # 880013: Matt Youmans at 6.20 (between 6.0 and 6.49) -> Neutral/Pass under VSiN 6.5/3.5 stringency!
            cur.execute(
                """
                INSERT INTO temp.picks (
                    mid, sports_data_id, sport, expert_name, pick_text, prop, result,
                    average_score, score_openai, score_gemini,
                    prediction_openai_text, prediction_gemini_text, created_at
                ) VALUES
                (
                    880002, 990002, 'NFL', 'DrChao', 'Cincinnati Bengals -4.5 -110 [2 Stars]', false, true,
                    3.20, 3.2, 3.2, '', '', NOW()
                ),
                (
                    880003, 990003, 'NFL', 'DrChao', 'CLE-NO UNDER 41.5 -110 [1 Star]', false, false,
                    6.50, 6.5, 6.5, '', '', NOW()
                ),
                (
                    880004, 990004, 'NBA', 'Matt Youmans', 'Raptors -8.5 (-110) vs Wizards', false, true,
                    6.60, 6.6, 6.6,
                    'Best Derivative Play: Raptors Team Total Over 123.5 (7.1/10) is a stronger bet than laying the spread.',
                    'Preferred Derivative: Raptors Team Total Over 123.5 (7.0/10) provides superior value over full-game.',
                    NOW()
                ),
                (
                    880005, 990004, 'NBA', 'Jensen Lewis', 'Wizards +8.5 (-110) at Raptors', false, false,
                    3.10, 3.1, 3.1, '', '', NOW()
                ),
                (
                    880006, 990004, 'NBA', 'Dustin Swedelson', 'Raptors -8.5 (-110) vs Wizards', false, true,
                    6.80, 6.8, 6.8, '', '', NOW()
                ),
                (
                    880007, 990005, 'NBA', 'DrChao', 'Bam Adebayo (Miami Heat) O18.5 Points -120 [1 Star]', true, false,
                    3.20, 3.2, 3.2, '', '', NOW()
                ),
                (
                    880008, 990005, 'NBA', 'Matt Youmans', 'Heat at 76ers - UNDER (228.5) (-110)', false, true,
                    3.10, 3.1, 3.1, '', '', NOW()
                ),
                (
                    880009, 990006, 'JD', 'Jonathan Davis', 'Caps/Flyers Over 6 (-130) [2u Play]', false, true,
                    7.00, 5.0, 7.6, '', '', NOW()
                ),
                (
                    880010, 990006, 'JD', 'Jonathan Davis', 'Horvat and Leonard (Wash) 2+ shots on goal each (-125) [3u Play]', true, true,
                    5.40, 4.0, 6.8, '', '', NOW()
                ),
                (
                    880011, 990006, 'JD', 'Jonathan Davis', 'Ryan Leonard 2+ shots on goal/Over 6 (+145) [4u SOG Parlay]', true, true,
                    6.40, 6.0, 6.8, '', '', NOW()
                ),
                (
                    880012, 990004, 'NBA', 'Zachary Cohen', 'Raptors -8.5 (-110) vs Wizards', false, false,
                    7.20, 7.2, 7.2, '', '', NOW()
                ),
                (
                    880013, 990005, 'NBA', 'Matt Youmans', '76ers -4.5 (-110) vs Heat', false, false,
                    6.20, 6.2, 6.2, '', '', NOW()
                )
                ON CONFLICT (mid) DO NOTHING;
                """
            )

        from .views import _classify_specialist_cohort, _is_selective_specialist_capper, _specialist_ai_thresholds
        self.assertEqual(_classify_specialist_cohort("Drew Dinsick"), "VSiN Specialists")
        self.assertEqual(_classify_specialist_cohort("DrChao"), "Dr. Chao")
        self.assertEqual(_specialist_ai_thresholds("Dr. Chao"), (6.0, 4.0))
        self.assertEqual(_specialist_ai_thresholds("Jonathan Davis (JD)"), (6.0, 4.0))
        self.assertEqual(_specialist_ai_thresholds("VSiN Specialists"), (6.5, 3.5))
        self.assertFalse(_is_selective_specialist_capper("Jensen Lewis"))
        self.assertFalse(_is_selective_specialist_capper("Dustin Swedelson"))
        self.assertFalse(_is_selective_specialist_capper("Zachary Cohen"))
        self.assertFalse(_is_selective_specialist_capper("Will Hill"))
        self.assertTrue(_is_selective_specialist_capper("Matt Youmans", sport="CFB", is_prop=False))
        self.assertFalse(_is_selective_specialist_capper("Matt Youmans", sport="NBA", is_prop=True))
        self.assertTrue(_is_selective_specialist_capper("Ryan Kramer", sport="NFL", is_prop=False))
        self.assertFalse(_is_selective_specialist_capper("Ryan Kramer", sport="NFL", is_prop=True))
        self.assertFalse(_is_selective_specialist_capper("Ryan Kramer", sport="NBA", is_prop=False))
        self.assertTrue(_is_selective_specialist_capper("Lou Finocchiaro", sport="UFC", is_prop=False))
        self.assertFalse(_is_selective_specialist_capper("Lou Finocchiaro", sport="NFL", is_prop=False))
        self.assertTrue(_is_selective_specialist_capper("Eric Cohen", sport="CFB", is_prop=False))
        self.assertFalse(_is_selective_specialist_capper("Eric Cohen", sport="CFB", is_prop=True))
        self.assertTrue(_is_selective_specialist_capper("Joe Lisi", sport="CFB", is_prop=False))
        self.assertTrue(_is_selective_specialist_capper("Al McMordie", sport="NFL", is_prop=False))
        self.assertTrue(_is_selective_specialist_capper("Brad Taylor", sport="CBB", is_prop=False))
        self.assertTrue(_is_selective_specialist_capper("Kelley Bydlon", sport="NBA", is_prop=False))
        self.assertFalse(_is_selective_specialist_capper("Kelley Bydlon", sport="GOLF", is_prop=False))

        vip_user = User.objects.create_user(username="vip_tester", password="pw")
        UserProfile.objects.update_or_create(user=vip_user, defaults={"role": "VIP"})
        admin_user = User.objects.create_user(username="admin_tester", password="pw", is_staff=True)
        UserProfile.objects.update_or_create(user=admin_user, defaults={"role": "ADMIN"})

        self.client.force_login(vip_user)
        resp_props_vip = self.client.get(reverse("props_board"))
        self.assertEqual(resp_props_vip.status_code, 302)
        self.assertTrue(resp_props_vip.url.endswith(reverse("gpt_plays_fades")))

        resp_vsin_vip = self.client.get(reverse("vsin_picks"))
        self.assertEqual(resp_vsin_vip.status_code, 302)
        self.assertTrue(resp_vsin_vip.url.endswith(reverse("gpt_plays_fades")))

        resp_gpf_vip = self.client.get(reverse("gpt_plays_fades"))
        self.assertEqual(resp_gpf_vip.status_code, 200)
        html_vip = resp_gpf_vip.content.decode("utf-8")
        self.assertIn("Betsy GPT Plays &amp; Fades", html_vip)
        self.assertIn("🩺 Dr. Chao", html_vip)
        self.assertIn("Loss Turned Into a Win!", html_vip)
        self.assertIn("🤦 Win Turned Into a Loss!", html_vip)
        self.assertIn("Reg Under WIN", html_vip)
        self.assertIn("Kept Un-Reversed", html_vip)
        self.assertIn("Cincinnati Bengals -4.5 (-110)", html_vip)
        self.assertNotIn("FADE → Commanders", html_vip)
        self.assertNotIn("Jensen Lewis", html_vip)
        self.assertNotIn("Dustin Swedelson", html_vip)
        self.assertNotIn("Zachary Cohen", html_vip)
        self.assertNotIn("76ers -4.5", html_vip)
        self.assertIn("Matt Youmans", html_vip)
        self.assertIn("Pistons Team Total UNDER 106", html_vip)
        self.assertIn("ROI", html_vip)
        self.assertIn("Final Score &amp; Closeness", html_vip)
        self.assertIn("AI Score &amp; Flip Verdict", html_vip)
        self.assertIn("AI FLIPPED LOSER → WINNER!", html_vip)
        self.assertIn("AI FLIPPED WINNER → LOSER", html_vip)
        self.assertIn("Bam Adebayo: 14 PTS (Line 18.5)", html_vip)
        self.assertIn("Covered by +4.5 PTS", html_vip)
        self.assertIn("Missed by -13.5 pts", html_vip)
        self.assertIn("betsygpt_robot_dance.gif", html_vip)
        self.assertIn("betsygpt_robot_torch.gif", html_vip)
        self.assertIn("$500 Bill (1u)", html_vip)
        self.assertIn("gpf-closeness-bar-shell is-flip-featured", html_vip)
        self.assertIn("Last 3 Days", html_vip)
        self.assertIn(">Today<", html_vip)
        self.assertIn("🎯 Composite [B] ↓", html_vip)
        self.assertIn("🤖 AI / Fade Edge ↓", html_vip)
        # Verify Chao 2-Star (+1.82u) and JD 2u (+1.54u), 3u (+2.40u), 4u (+5.80u) stake-weighted units & badges
        self.assertIn("+1.82u", html_vip)
        self.assertIn("⭐⭐ 2★ (2x)", html_vip)
        self.assertIn("+1.54u", html_vip)
        self.assertIn("+2.40u", html_vip)
        self.assertIn("+5.80u", html_vip)
        self.assertIn("🔥 4u (4x)", html_vip)
        self.assertIn("🔥 3u (3x)", html_vip)
        self.assertIn("🔥 2u (2x)", html_vip)
        jd_card = next(c for c in resp_gpf_vip.context["cohort_cards"] if c["name"] == "Jonathan Davis (JD)")
        self.assertEqual(jd_card["record"], "3-0")
        self.assertEqual(jd_card["units"], "+9.74u")
        self.assertEqual(jd_card["risk_units"], "9u")
        self.assertEqual(jd_card["roi"], "+108.2%")

        # Verify 7/14/21/30d lookback windows & ?days=3/7/14/21/30/21d, ?days=today, ?sort=composite_desc, and ?sort=ai_desc
        lb_windows = resp_gpf_vip.context["lookback_windows"]
        self.assertEqual([w["days"] for w in lb_windows], ["7", "14", "21", "30"])
        self.assertTrue(lb_windows[0]["is_active"])
        self.assertIn("21-Day Lookback (21d)", html_vip)
        self.assertIn("Last 21 Days", html_vip)
        for qs_check in ("?days=3", "?days=14", "?days=21", "?days=21d", "?days=30", "?days=today", "?days=7&sort=composite_desc", "?days=7&sort=ai_desc"):
            r_sub = self.client.get(reverse("gpt_plays_fades") + qs_check)
            self.assertEqual(r_sub.status_code, 200)
        r_21 = self.client.get(reverse("gpt_plays_fades") + "?days=21d")
        self.assertEqual(r_21.context["selected_days"], "21")
        self.assertIn("21-Day Graded Plays &amp; Fades Ledger", r_21.content.decode("utf-8"))

        self.assertNotIn("P &amp; A (Props &amp; Alts)", html_vip)
        self.assertNotIn("⚡ VSiN Raw Picks", html_vip)

        # Verify Dr. Chao special button filter (`?cohort=Dr.+Chao`) excludes non-Chao rows
        resp_chao_only = self.client.get(reverse("gpt_plays_fades") + "?cohort=Dr.+Chao")
        self.assertEqual(resp_chao_only.status_code, 200)
        html_chao = resp_chao_only.content.decode("utf-8")
        self.assertIn("Cincinnati Bengals -4.5", html_chao)
        self.assertNotIn("Zachary Cohen", html_chao)
        self.assertNotIn("Matt Youmans", html_chao)

        # VIP clicking the AI Score link CAN view the full AI analysis page!
        resp_detail_vip = self.client.get(reverse("vsin_prop_analysis_detail", args=[880001]))
        self.assertEqual(resp_detail_vip.status_code, 200)

        # Admin sees P & A and VSiN Picks unless previewing as VIP (?preview=vip)
        self.client.force_login(admin_user)
        resp_gpf_admin = self.client.get(reverse("gpt_plays_fades"))
        self.assertEqual(resp_gpf_admin.status_code, 200)
        html_admin = resp_gpf_admin.content.decode("utf-8")
        self.assertIn("P &amp; A (Props &amp; Alts)", html_admin)
        self.assertIn("⚡ VSiN Raw Picks", html_admin)

        resp_vsin_preview_vip = self.client.get(reverse("vsin_picks") + "?preview=vip")
        self.assertEqual(resp_vsin_preview_vip.status_code, 302)

        # 4. Verify Most Stars Aligned W-L record on Historical Board
        from .board import summarize_rows
        hist_rows = [
            {
                "id": 990010,
                "sport": "NBA",
                "away_team": "Celtics",
                "home_team": "Knicks",
                "is_final": True,
                "markets": [
                    {
                        "key": "spread",
                        "combined_gap": 125.0,
                        "source_count": 4,
                        "sharp_pick": "home",
                        "betsy_ai_score": 7.4,
                        "betsy_eval_pick": "home",
                        "winning_side": "home",
                        "sources": [
                            {"key": "dk", "tickets": 35, "cash": 65, "gap": 30.0},
                            {"key": "circa", "tickets": 30, "cash": 70, "gap": 40.0},
                            {"key": "pk", "tickets": 40, "cash": 65, "gap": 25.0},
                            {"key": "sbd", "tickets": 35, "cash": 65, "gap": 30.0},
                        ],
                    }
                ],
            }
        ]
        summary_hist = summarize_rows(hist_rows, min_sources=2)
        self.assertEqual(summary_hist["stars_aligned_wins"], 1)
        self.assertEqual(summary_hist["stars_aligned_losses"], 0)
        self.assertEqual(summary_hist["stars_aligned_pct"], "100.0%")

        resp_hist = self.client.get(reverse("board_historical") + "?sort=stars_aligned")
        self.assertEqual(resp_hist.status_code, 200)
        html_hist = resp_hist.content.decode("utf-8")
        self.assertIn("Most Stars Aligned", html_hist)
        self.assertRegex(html_hist, r"\d+W-\d+L")

    def test_board_equal_squares_pattern_notes_watchdog_and_search_matching(self):
        from django.contrib.auth.models import User
        from django.db import connection
        from django.urls import reverse
        from .models import UserProfile
        from .board import (
            _build_market_pattern_note,
            diagnose_missing_book_feeds,
            normalize_board_row,
            sanitize_board_row_for_public,
        )

        # 1. Circa Sharp Wall empirical % note (NBA aligned total -> 60.6%)
        nba_note = _build_market_pattern_note(
            raw={"sport": "NBA"},
            market_key="total",
            sources=[
                {"key": "circa", "label": "Circa", "gap": -30.0, "cas_short_pct": "28/58% -30%"},
                {"key": "dk", "label": "DK", "gap": -25.0, "cas_short_pct": "35/60% -25%"},
            ],
            combined_gap=-55.0,
            avg_gap=-27.5,
            lm_pct=-2.5,
            is_public_rlm=True,
            retail_pub_pct=65,
            retail_pub_side="right",
            left_side_short="Under",
            right_side_short="Over",
            line_value=228.5,
            display_line_label="228.5",
        )
        self.assertIn("Circa Sharp Wall", nba_note)
        self.assertIn("60.6%", nba_note)

        # 2. NHL Totals 1P Over + Full-Game Under pattern note
        nhl_note = _build_market_pattern_note(
            raw={"sport": "NHL"},
            market_key="total",
            sources=[
                {"key": "circa", "label": "Circa", "gap": -22.0, "cas_short_pct": "30/52% -22%"},
                {"key": "pikkit", "label": "Pikkit", "gap": -8.0, "cas_short_pct": "38/46% -8%"},
            ],
            combined_gap=-30.0,
            avg_gap=-15.0,
            lm_pct=-1.5,
            is_public_rlm=False,
            retail_pub_pct=68,
            retail_pub_side="right",
            left_side_short="Under",
            right_side_short="Over",
            line_value=6.0,
            display_line_label="6",
        )
        self.assertIn("1P Over + Full-Game Under", nhl_note)

        # 3. Undecided market with 💎 diamond in the rough
        diamond_note = _build_market_pattern_note(
            raw={"sport": "NFL"},
            market_key="spread",
            sources=[
                {"key": "pikkit", "label": "Pikkit", "gap": 23.0, "cas_short_pct": "42/65% +23%"},
                {"key": "dk", "label": "DK", "gap": -10.0, "cas_short_pct": "55/45% -10%"},
                {"key": "sbd", "label": "SBD", "gap": -4.0, "cas_short_pct": "52/48% -4%"},
            ],
            combined_gap=9.0,
            avg_gap=3.0,
            lm_pct=0.0,
            is_public_rlm=False,
            retail_pub_pct=53,
            retail_pub_side="left",
            left_side_short="Jets",
            right_side_short="Bills",
            line_value=-3.5,
            display_line_label="-3.5",
        )
        self.assertIn("💎", diamond_note)
        self.assertIn("diamond in the rough", diamond_note)

        # 4. Watchdog missing-feed diagnosis (SWAC, Challenger Tennis, vs Complete 6-book game)
        swac_reasons, swac_btn = diagnose_missing_book_feeds(
            {"sport": "CBB", "away_team": "Grambling", "home_team": "Prairie View A&M", "tickets_pk": 44, "cash_pk": 52},
            ["Pikkit"],
        )
        self.assertTrue(any("SWAC" in r for r in swac_reasons))
        self.assertTrue(swac_btn)

        ten_reasons, ten_btn = diagnose_missing_book_feeds(
            {"sport": "TEN", "away_team": "Player A", "home_team": "Player B"},
            [],
        )
        self.assertTrue(any("Covers" in r and "Tennis" in r for r in ten_reasons))
        self.assertTrue(any("Challenger" in r for r in ten_reasons))
        self.assertTrue(ten_btn)

        full_reasons, full_btn = diagnose_missing_book_feeds(
            {
                "sport": "CBB", "away_team": "Marshall", "home_team": "North Carolina",
                "tickets_dk": 30, "tickets_circa": 20, "tickets_pk": 50,
                "tickets_covers": 40, "tickets_sbd": 35, "tickets_pp": 25,
            },
            ["DK", "Circa", "Pikkit", "Covers", "SBD", "PlayerProps"],
        )
        self.assertEqual(full_reasons, [])
        self.assertFalse(full_btn)

        # 5. Public sanitization cleans pattern_note and hides missing_feed_reasons
        sample_row = normalize_board_row({
            "id": 991001, "sport": "NBA", "away_team": "Celtics", "home_team": "Knicks",
            "date": "2026-11-21 19:30:00", "tickets_circa": 25, "cash_circa": 65,
            "tickets_dk": 35, "cash_dk": 55,
        })
        san = sanitize_board_row_for_public(sample_row)
        self.assertEqual(san["missing_feed_reasons"], [])
        self.assertFalse(san["show_search_matching_btn"])
        for m in san["markets"]:
            self.assertNotIn("Circa", m.get("pattern_note", ""))
            self.assertNotIn("DK", m.get("pattern_note", ""))

        # 6. End-to-End POST /betsy/api/games/<id>/search-matching-data/ neutral-site flip merge
        with connection.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS sports;")
            cur.execute("DROP TABLE IF EXISTS sports.data;")
            cur.execute(
                """
                CREATE TABLE sports.data (
                    id integer PRIMARY KEY,
                    sport text,
                    date timestamp without time zone,
                    away_team text,
                    home_team text,
                    is_final boolean DEFAULT false,
                    is_neutral_site boolean DEFAULT false,
                    modified_at timestamptz DEFAULT NOW(),
                    dk_id text, pk_id text, sbd_id text, covers_id text, covers_matchup_url text,
                    tickets_dk integer, cash_dk integer, tickets_dk_ml integer, cash_dk_ml integer, tickets_dk_t integer, cash_dk_t integer,
                    tickets_circa numeric, cash_circa numeric, tickets_circa_ml numeric, cash_circa_ml numeric, tickets_circa_t numeric, cash_circa_t numeric,
                    tickets_pk integer, cash_pk integer, tickets_pk_ml integer, cash_pk_ml integer, tickets_pk_t integer, cash_pk_t integer,
                    tickets_sbd numeric, cash_sbd numeric, tickets_sbd_ml numeric, cash_sbd_ml numeric, tickets_sbd_t numeric, cash_sbd_t numeric,
                    tickets_pp integer, cash_pp integer, tickets_pp_ml integer, cash_pp_ml integer, tickets_pp_t integer, cash_pp_t integer,
                    tickets_covers integer, top10_covers integer, tickets_covers_ml integer, top10_covers_ml integer, tickets_covers_t integer, top10_covers_t integer,
                    picks_covers integer, picks_covers_ml integer, picks_covers_t integer, top10_picks_covers integer, top10_picks_covers_ml integer, top10_picks_covers_t integer,
                    total_wagered_pk double precision, num_bets_pk integer,
                    line_spread_dk double precision, line_total_dk double precision, line_moneyline_dk double precision,
                    close_spread_pk double precision, close_total_pk double precision, close_ml_pk double precision,
                    lm_spread_change_pk double precision, lm_total_change_pk double precision, lm_ml_change_pk double precision
                );
                """
            )
            cur.execute(
                """
                INSERT INTO sports.data (id, sport, date, away_team, home_team, dk_id, tickets_dk, cash_dk)
                VALUES (992001, 'CBB', '2026-11-21 19:00:00', 'N. Iowa', 'Saint Josephs', 'DK1', 40, 60);
                INSERT INTO sports.data (id, sport, date, away_team, home_team, pk_id, tickets_pk, cash_pk, tickets_pk_t, cash_pk_t, close_spread_pk)
                VALUES (992002, 'CBB', '2026-11-21 19:00:00', 'St. Josephs Hawks', 'Northern Iowa Panthers', 'PK99', 30, 70, 62, 74, -4.5);
                """
            )
        vip_u = User.objects.create_user(username="vip_search_btn", password="pw")
        UserProfile.objects.update_or_create(user=vip_u, defaults={"role": "VIP"})
        self.client.force_login(vip_u)
        resp_m = self.client.post(reverse("search_matching_game_data_api", args=[992001]))
        self.assertEqual(resp_m.status_code, 200)
        payload = resp_m.json()
        self.assertTrue(payload["ok"])
        self.assertIn("Pikkit", payload["merged_sources"])
        self.assertTrue(payload["neutral_flipped"])
        with connection.cursor() as cur:
            cur.execute("SELECT pk_id, tickets_pk, cash_pk, tickets_pk_t, close_spread_pk, is_neutral_site FROM sports.data WHERE id = 992001")
            pk_id, t_pk, c_pk, t_pk_t, sp_pk, is_neut = cur.fetchone()
        self.assertEqual(pk_id, "PK99")
        self.assertEqual(t_pk, 70)   # inverted 100 - 30 for neutral-site flip!
        self.assertEqual(c_pk, 30)   # inverted 100 - 70 for neutral-site flip!
        self.assertEqual(t_pk_t, 62) # Over % preserved unchanged!
        self.assertEqual(sp_pk, 4.5) # negated spread!
        self.assertTrue(is_neut)

    def test_selective_pattern_note_balancing_and_pattern_compare_view(self):
        from django.contrib.auth.models import User
        from django.db import connection
        from sports.models import UserProfile
        from .board import normalize_board_row, balance_row_market_notes

        # 1. Exact Utah ST Aggies @ Oregon ST Beavers row height balancing:
        #    Spread (DT badge + wrapped RLM + 7 bars) -> tallest -> show_pattern_note = False
        #    Moneyline (DT badge + wrapped LM + 6 bars) -> only 26px slack -> show_pattern_note = False
        #    Total (no DT badge + 1-line Retail Avg + 7 bars) -> 54px slack -> show_pattern_note = True!
        utah_row = normalize_board_row({
            "id": 993001, "sport": "CFB", "date": "2026-11-21 22:30:00",
            "away_team": "Utah ST Aggies", "home_team": "Oregon ST Beavers",
            "line_spread_dk": -6.5, "line_moneyline_dk": -239, "line_total_dk": 51.0,
            "lm_spread_change_pk": -1.8, "lm_ml_change_pk": -1.1,
            "tickets_circa": 50, "cash_circa": 92,
            "tickets_dk": 50, "cash_dk": 92,
            "tickets_covers": 31, "top10_covers": 45,
            "tickets_pp": 26, "cash_pp": 32,
            "tickets_pk": 59, "cash_pk": 56,
            "tickets_sbd": 21, "cash_sbd": 21,
            "tickets_a": 21, "cash_a": 21,
            "tickets_pp_ml": 11, "cash_pp_ml": 63,
            "tickets_pk_ml": 90, "cash_pk_ml": 92,
            "tickets_a_ml": 96, "cash_a_ml": 94,
            "tickets_sbd_ml": 96, "cash_sbd_ml": 94,
            "tickets_dk_ml": 50, "cash_dk_ml": 50,
            "tickets_circa_ml": 0, "cash_circa_ml": 0,
            "tickets_circa_t": 24, "cash_circa_t": 12,
            "tickets_dk_t": 24, "cash_dk_t": 12,
            "tickets_pp_t": 82, "cash_pp_t": 91,
            "tickets_pk_t": 69, "cash_pk_t": 77,
            "tickets_covers_t": 35, "top10_covers_t": 27,
            "tickets_a_t": 59, "cash_a_t": 61,
            "tickets_sbd_t": 59, "cash_sbd_t": 61,
        })
        utah_mkts = {m["key"]: m for m in utah_row["markets"]}
        utah_mkts["spread"]["dt_leaf_badge"] = "🌳 🏈 Public Fade"
        utah_mkts["moneyline"]["dt_leaf_badge"] = "🌳 🏈 Public Fade"
        balance_row_market_notes([utah_row])

        self.assertFalse(utah_mkts["spread"]["show_pattern_note"])
        self.assertFalse(utah_mkts["moneyline"]["show_pattern_note"])
        self.assertTrue(utah_mkts["total"]["show_pattern_note"])
        self.assertEqual(utah_mkts["spread"]["pattern_key"], "circa_sharp_wall")
        self.assertEqual(utah_mkts["total"]["pattern_key"], "undecided_flat")

        # 2. End-to-End GET /betsy/games/<id>/<market>/pattern-compare/
        with connection.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS sports;")
            cur.execute("DROP TABLE IF EXISTS sports.data;")
            cur.execute(
                """
                CREATE TABLE sports.data (
                    id integer PRIMARY KEY,
                    sport text,
                    date timestamp without time zone,
                    away_team text,
                    home_team text,
                    is_final boolean DEFAULT false,
                    is_overtime boolean DEFAULT false,
                    away_score numeric(6,2),
                    home_score numeric(6,2),
                    away_reg_score integer,
                    home_reg_score integer,
                    line_spread_dk double precision,
                    line_total_dk double precision,
                    line_moneyline_dk double precision,
                    close_spread_pk double precision,
                    close_total_pk double precision,
                    close_ml_pk double precision,
                    lm_spread_change_pk double precision,
                    lm_total_change_pk double precision,
                    lm_ml_change_pk double precision,
                    total_wagered_pk double precision,
                    num_bets_pk integer,
                    tickets_circa numeric, cash_circa numeric,
                    tickets_circa_ml numeric, cash_circa_ml numeric,
                    tickets_circa_t numeric, cash_circa_t numeric,
                    tickets_dk integer, cash_dk integer,
                    tickets_dk_ml integer, cash_dk_ml integer,
                    tickets_dk_t integer, cash_dk_t integer,
                    tickets_pk integer, cash_pk integer,
                    tickets_pk_ml integer, cash_pk_ml integer,
                    tickets_pk_t integer, cash_pk_t integer
                );
                """
            )
            cur.execute(
                """
                INSERT INTO sports.data (
                    id, sport, date, away_team, home_team, is_final,
                    line_spread_dk, tickets_circa, cash_circa, tickets_dk, cash_dk, tickets_pk, cash_pk, total_wagered_pk
                ) VALUES (
                    993100, 'CFB', '2026-11-21 22:30:00', 'Utah ST Aggies', 'Oregon ST Beavers', FALSE,
                    -6.5, 50, 92, 50, 92, 59, 56, 138771
                );
                INSERT INTO sports.data (
                    id, sport, date, away_team, home_team, is_final, away_score, home_score,
                    line_spread_dk, tickets_circa, cash_circa, tickets_dk, cash_dk, tickets_pk, cash_pk, total_wagered_pk
                ) VALUES
                (993101, 'CFB', '2026-11-14 20:00:00', 'Boise ST', 'San Jose ST', TRUE, 34, 21, -7.0, 48, 90, 45, 86, 55, 50, 95000),
                (993102, 'CFB', '2026-11-07 19:30:00', 'Fresno ST', 'Air Force', TRUE, 17, 28, -5.5, 44, 88, 42, 80, 60, 52, 82000);
                """
            )

        vip_user = User.objects.create_user(username="vip_pattern_cmp", password="pw")
        UserProfile.objects.update_or_create(user=vip_user, defaults={"role": "VIP"})
        self.client.force_login(vip_user)

        cmp_url = reverse("market_pattern_compare", args=[993100, "spread"])
        resp = self.client.get(cmp_url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Original Card")
        self.assertContains(resp, "Circa Sharp Wall")
        self.assertContains(resp, "Boise ST")
        self.assertContains(resp, "Fresno ST")
        self.assertContains(resp, "1-1")
        self.assertContains(resp, "Match")

        # 3. Public-Paid user (below VIP) gets sanitized book labels on Pattern Compare
        pub_user = User.objects.create_user(username="pub_pattern_cmp", password="pw")
        UserProfile.objects.update_or_create(user=pub_user, defaults={"role": "PUBLIC_PAID"})
        self.client.force_login(pub_user)
        resp_pub = self.client.get(cmp_url)
        self.assertEqual(resp_pub.status_code, 200)
        self.assertContains(resp_pub, "Sharp Book 1")
        self.assertNotContains(resp_pub, "Circa Sharp Wall")

        # 4. Admin-only /betsy/beta-record/ view renders 2026 Beta stock chart & blocks non-Admin
        resp_forbidden = self.client.get(reverse("beta_record"))
        self.assertEqual(resp_forbidden.status_code, 403)

        admin_u = User.objects.create_user(username="admin_beta_rec", password="pw", is_staff=True)
        UserProfile.objects.update_or_create(user=admin_u, defaults={"role": "ADMIN"})
        self.client.force_login(admin_u)
        resp_beta = self.client.get(reverse("beta_record"))
        self.assertEqual(resp_beta.status_code, 200)
        self.assertContains(resp_beta, "2027 Live Launch Reset: 0–0")
        self.assertContains(resp_beta, "Dr. Chao Injury Edge")
        self.assertContains(resp_beta, "Decision Trees")
        self.assertContains(resp_beta, "Stopped Aug 2026")
        self.assertContains(resp_beta, "Betsy</span><span class=\"gpt-word-gold\">GPT</span>")

    def test_mobile_layout_a_unified_header_and_role_book_scrub(self):
        from django.contrib.auth import get_user_model
        from sports.models import UserProfile
        from sports.views import should_scrub_book_names

        User = get_user_model()
        admin_u = User.objects.create_user(username="admin_mob_a", password="pw", is_staff=True)
        UserProfile.objects.update_or_create(user=admin_u, defaults={"role": "ADMIN"})
        vip_u = User.objects.create_user(username="vip_mob_a", password="pw")
        UserProfile.objects.update_or_create(user=vip_u, defaults={"role": "VIP"})
        pub_u = User.objects.create_user(username="pub_mob_a", password="pw")
        UserProfile.objects.update_or_create(user=pub_u, defaults={"role": "PUBLIC_PAID"})

        # 1. Mobile front page renders Layout A (Board · Plays · In-Play · Props · ☰ More ▴) with NO top ☰
        self.client.force_login(vip_u)
        resp_mob = self.client.get(reverse("mobile_prototype"))
        self.assertEqual(resp_mob.status_code, 200)
        self.assertContains(resp_mob, 'data-nav-tab="betsy_gpt"')
        self.assertContains(resp_mob, 'data-nav-tab="plays"')
        self.assertContains(resp_mob, 'data-nav-tab="in_play"')
        self.assertContains(resp_mob, 'data-nav-tab="golden_props"')
        self.assertContains(resp_mob, 'id="m-more-btn"')
        self.assertContains(resp_mob, 'id="m-more-drawer"')
        self.assertContains(resp_mob, "More ▴")
        self.assertNotContains(resp_mob, 'id="m-top-drawer"')
        self.assertNotContains(resp_mob, 'class="m-menu-btn"')
        # VIP sees real bookmaker names on mobile (Pikkit, not Public Syndicate Data)
        self.assertContains(resp_mob, "Pikkit")
        self.assertNotContains(resp_mob, "Public Syndicate Data")

        # 2. Sub-page (base.html) has unified Logo + Search + Tabs header & Layout A bottom bar
        resp_gloss = self.client.get(reverse("decision_tree_glossary"))
        self.assertEqual(resp_gloss.status_code, 200)
        self.assertContains(resp_gloss, 'data-header-search="1"')
        self.assertContains(resp_gloss, 'id="board-search-input"')
        self.assertContains(resp_gloss, 'id="mobile-more-btn"')
        self.assertContains(resp_gloss, 'id="mobile-more-drawer"')
        self.assertNotContains(resp_gloss, 'class="mobile-hamburger-btn"')

        # 3. Public-Paid (below VIP) gets scrubbed book names on mobile and public glossary
        self.client.force_login(pub_u)
        resp_pub_mob = self.client.get(reverse("mobile_prototype"))
        self.assertEqual(resp_pub_mob.status_code, 200)
        self.assertContains(resp_pub_mob, "Public Syndicate Data")
        self.assertNotContains(resp_pub_mob, "Pikkit")

        # 4. Admin normal & Admin ?preview=vip keep real names; Admin ?preview=public scrubs
        self.client.force_login(admin_u)
        resp_adm = self.client.get(reverse("mobile_prototype"))
        self.assertContains(resp_adm, "Pikkit")
        self.assertNotContains(resp_adm, "Public Syndicate Data")
        resp_adm_vip = self.client.get(reverse("mobile_prototype") + "?preview=vip")
        self.assertContains(resp_adm_vip, "Pikkit")
        self.assertNotContains(resp_adm_vip, "Public Syndicate Data")
        resp_adm_pub = self.client.get(reverse("mobile_prototype") + "?preview=public")
        self.assertContains(resp_adm_pub, "Public Syndicate Data")
        self.assertNotContains(resp_adm_pub, "Pikkit")


class SimilarHistoricalGamesCoverageTests(TestCase):
    def test_missing_pikkit_penalized_and_covers_na_for_cbb_ml(self):
        import json
        from unittest.mock import patch
        from django.contrib.auth.models import User
        from django.db import connection
        from sports.models import UserProfile

        with connection.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS sports;")
            cur.execute("DROP TABLE IF EXISTS sports.data;")
            cur.execute(
                """
                CREATE TABLE sports.data (
                    id integer PRIMARY KEY,
                    sport text,
                    date timestamp without time zone,
                    away_team text,
                    home_team text,
                    is_final boolean DEFAULT false,
                    is_overtime boolean DEFAULT false,
                    away_score numeric(6,2),
                    home_score numeric(6,2),
                    away_reg_score integer,
                    home_reg_score integer,
                    line_spread_dk double precision,
                    line_moneyline_dk double precision,
                    line_total_dk double precision,
                    close_spread_pk double precision,
                    close_ml_pk double precision,
                    close_total_pk double precision,
                    close double precision,
                    close_ml double precision,
                    close_t double precision,
                    total double precision,
                    total_wagered_pk double precision,
                    num_bets_pk integer,
                    lm_spread_change_pk double precision,
                    lm_ml_change_pk double precision,
                    lm_total_change_pk double precision,
                    tickets_circa numeric, cash_circa numeric,
                    tickets_dk integer, cash_dk integer,
                    tickets_covers integer, top10_covers integer,
                    tickets_pk integer, cash_pk integer,
                    tickets_mgm integer, cash_mgm integer,
                    tickets_sbd numeric, cash_sbd numeric,
                    tickets_pp integer, cash_pp integer,
                    tickets_a integer, cash_a integer,
                    tickets_circa_ml numeric, cash_circa_ml numeric,
                    tickets_dk_ml integer, cash_dk_ml integer,
                    tickets_covers_ml integer, top10_covers_ml integer,
                    tickets_pk_ml integer, cash_pk_ml integer,
                    tickets_mgm_ml integer, cash_mgm_ml integer,
                    tickets_sbd_ml numeric, cash_sbd_ml numeric,
                    tickets_pp_ml integer, cash_pp_ml integer,
                    tickets_a_ml integer, cash_a_ml integer,
                    tickets_circa_t numeric, cash_circa_t numeric,
                    tickets_dk_t integer, cash_dk_t integer,
                    tickets_covers_t integer, top10_covers_t integer,
                    tickets_pk_t integer, cash_pk_t integer,
                    tickets_mgm_t integer, cash_mgm_t integer,
                    tickets_sbd_t numeric, cash_sbd_t numeric,
                    tickets_pp_t integer, cash_pp_t integer,
                    tickets_a_t integer, cash_a_t integer
                );
                """
            )
            cur.execute(
                """
                INSERT INTO sports.data (
                    id, sport, date, away_team, home_team, is_final, away_score, home_score,
                    line_spread_dk, line_moneyline_dk, line_total_dk,
                    tickets_dk_ml, cash_dk_ml, tickets_circa_ml, cash_circa_ml,
                    tickets_sbd_ml, cash_sbd_ml, tickets_pp_ml, cash_pp_ml,
                    tickets_pk_ml, cash_pk_ml, total_wagered_pk, lm_ml_change_pk,
                    tickets_covers, top10_covers
                ) VALUES
                (994001, 'CBB', '2026-11-21 23:00:00', 'Washington State', 'Duke', FALSE, NULL, NULL,
                 -25.0, -8000, 155.5, 50, 50, 50, 50, 10, 8, 10, 87, 85, 100, 124473, 14.4, 50, 69),
                (994002, 'CBB', '2026-11-17 19:00:00', 'Lafayette', 'Syracuse', TRUE, 55, 88,
                 -25.0, -8000, 155.5, 50, 50, 50, 50, 10, 8, 9, 96, 88, 99, 60000, 111.7, 46, 60),
                (994003, 'CBB', '2026-11-03 18:00:00', 'Wofford', 'Tennessee', TRUE, 59, 90,
                 -25.5, -9000, 155.5, 11, 4, 50, 50, 22, 34, 20, 86, NULL, NULL, NULL, NULL, 46, 60);
                """
            )

        target_ctx = {
            "id": 994001, "sport": "CBB", "away_team": "Washington State", "home_team": "Duke",
            "line_spread_dk": -25.0, "line_moneyline_dk": -8000.0, "line_total_dk": 155.5,
            "tickets_dk_ml": 50, "cash_dk_ml": 50, "tickets_circa_ml": 50, "cash_circa_ml": 50,
            "tickets_sbd_ml": 10, "cash_sbd_ml": 8, "tickets_pp_ml": 10, "cash_pp_ml": 87,
            "tickets_pk_ml": 85, "cash_pk_ml": 100, "total_wagered_pk": 124473.0, "lm_ml_change_pk": 14.4,
            "tickets_covers": 50, "top10_covers": 69,
        }
        user = User.objects.create_user(username="sim_cov_user", password="pw")
        UserProfile.objects.update_or_create(user=user, defaults={"role": "VIP"})
        self.client.force_login(user)

        url = reverse("find_similar_historical_games_api", args=[994001])
        with patch("sports.analysis.fetch_game_context", return_value=target_ctx):
            resp = self.client.post(
                url,
                data=json.dumps({"n": 5, "years": "1", "market": "moneyline", "pick": "away"}),
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["covers_market_supported"])
        self.assertEqual(data["current_profile"]["covers_gap_label"], "N/A")
        self.assertEqual(len(data["games"]), 2)
        # Complete Pikkit analog (994002) must rank #1 ahead of missing-Pikkit row (994003)
        self.assertEqual(data["games"][0]["id"], 994002)
        self.assertEqual(data["games"][0]["covers_gap_label"], "N/A")
        self.assertNotEqual(data["games"][0]["pk_gap_label"], "—")

    def test_prop_analysis_breadcrumb_specialists_and_source_article_link(self):
        from django.contrib.auth.models import User
        from django.db import connection
        from sports.models import UserProfile, VsinPick

        with connection.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS temp;")
            cur.execute("DROP TABLE IF EXISTS temp.picks;")
        with connection.schema_editor() as se:
            se.create_model(VsinPick)
        with connection.cursor() as cur:
            cur.execute("ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS source_url text;")
            cur.execute(
                """
                INSERT INTO temp.picks (
                    mid, vsingameid, sport, expert_name, pick_text, prop, source_url, created_at
                ) VALUES (
                    6180974, 'NIGEL_EPL_20261119_906676714', 'NIG', 'Nigel Seeley',
                    'Tottenham vs Ipswich – Tottenham -1 Asian Handicap (-114)', FALSE,
                    'https://vsin.com/soccer/epl-best-bets-and-predictions-november-21-22/',
                    NOW()
                );
                """
            )

        admin_u = User.objects.create_superuser(username="admin_bc_test", email="a@b.c", password="pw")
        UserProfile.objects.update_or_create(user=admin_u, defaults={"role": "ADMIN"})
        self.client.force_login(admin_u)

        resp = self.client.get(reverse("vsin_prop_analysis_detail", args=[6180974]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("🎯 Player Props Hub", html)
        self.assertIn("VSiN Specialists", html)
        self.assertNotIn("Pick #6180974", html)
        self.assertIn('from: <a href="https://vsin.com/soccer/epl-best-bets-and-predictions-november-21-22/"', html)
        self.assertIn("EPL Best Bets and Predictions November 21–22", html)

    def test_10plus_health_never_reverse_exempts_player_props(self):
        from django.contrib.auth.models import User
        from django.db import connection
        from sports.models import UserProfile, VsinPick

        with connection.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS sports;")
            cur.execute("CREATE SCHEMA IF NOT EXISTS temp;")
            cur.execute("DROP TABLE IF EXISTS sports.data;")
            cur.execute("DROP TABLE IF EXISTS sports.health_grades_gametime;")
            cur.execute("DROP TABLE IF EXISTS temp.picks;")
            cur.execute(
                """
                CREATE TABLE sports.data (
                    id integer PRIMARY KEY,
                    sport text,
                    away_team text,
                    home_team text,
                    date timestamp without time zone,
                    away_score numeric(6,2),
                    home_score numeric(6,2),
                    away_reg_score integer,
                    home_reg_score integer,
                    status text,
                    is_final boolean DEFAULT false,
                    is_overtime boolean DEFAULT false,
                    live_clock text
                );
                CREATE TABLE sports.health_grades_gametime (
                    id serial PRIMARY KEY,
                    sports_data_id integer,
                    sport text,
                    team text,
                    team_overall numeric,
                    sic_edge numeric
                );
                """
            )
        with connection.schema_editor() as se:
            se.create_model(VsinPick)
        with connection.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sports.data (id, sport, away_team, home_team, date, status, is_final)
                VALUES (995001, 'NFL', 'Cardinals', 'Chiefs', NOW() + INTERVAL '2 hours', 'upcoming', false);
                INSERT INTO sports.health_grades_gametime (sports_data_id, sport, team, team_overall, sic_edge)
                VALUES
                    (995001, 'NFL', 'ARI', 69.6, 12.6),
                    (995001, 'NFL', 'KC', 82.2, 12.6);
                INSERT INTO temp.picks (
                    mid, sports_data_id, sport, expert_name, pick_text, prop, result,
                    average_score, score_openai, score_gemini, created_at
                ) VALUES
                (
                    895001, 995001, 'NFL', 'DrChao',
                    'Trey Mcbride (Cardinals) OVER 5.5 [ Receiving Receptions ] (-139)', true, NULL,
                    NULL, NULL, NULL, NOW()
                ),
                (
                    895002, 995001, 'NFL', 'DrChao',
                    'Josh Downs (Chiefs) OVER 35.5 [ Receiving Yards ] (-115)', true, NULL,
                    3.20, 3.2, 3.2, NOW()
                ),
                (
                    895003, 995001, 'NFL', 'DrChao',
                    'Chiefs -6.5 (-110)', false, NULL,
                    NULL, NULL, NULL, NOW()
                );
                """
            )

        vip_u = User.objects.create_user(username="vip_prop_exempt", password="pw")
        UserProfile.objects.update_or_create(user=vip_u, defaults={"role": "VIP"})
        self.client.force_login(vip_u)

        resp = self.client.get(reverse("gpt_plays_fades"))
        self.assertEqual(resp.status_code, 200)
        ctx = resp.context
        # 1. Queued player prop (895001) must show its opposite fade (UNDER 5.5), NOT Never Reverse!
        q_by_mid = {q["mid"]: q for q in ctx["upcoming_queue"]}
        self.assertIn(895001, q_by_mid)
        self.assertFalse(q_by_mid[895001]["no_reverse_10plus"])
        self.assertIn("UNDER 5.5", q_by_mid[895001]["potential_fade"])
        self.assertNotIn("Never Reverse", q_by_mid[895001]["potential_fade"])
        # 2. Queued team play (895003) on the SAME 12.6 grade-diff game MUST still be Never Reverse!
        self.assertIn(895003, q_by_mid)
        self.assertTrue(q_by_mid[895003]["no_reverse_10plus"])
        self.assertIn("Never Reverse", q_by_mid[895003]["potential_fade"])
        # 3. Sub-4.0 player prop (895002) on the SAME 12.6 grade-diff game MUST still be a FADE (not locked)!
        act_by_mid = {a["mid"]: a for a in ctx["active_qualified"]}
        self.assertIn(895002, act_by_mid)
        self.assertEqual(act_by_mid[895002]["play_type"], "fade")
        self.assertFalse(act_by_mid[895002]["no_reverse_10plus"])
        self.assertIn("UNDER 35.5", act_by_mid[895002]["action_text"])


class BoardSourceFeedFreshnessTests(TestCase):
    def setUp(self):
        from zoneinfo import ZoneInfo
        from django.db import connection

        self.et_tz = ZoneInfo("America/New_York")
        now_et = datetime.now(self.et_tz)
        with connection.cursor() as cur:
            cur.execute(
                """
                CREATE SCHEMA IF NOT EXISTS sports;
                CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                    source_key TEXT PRIMARY KEY,
                    last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    note TEXT
                );
                """
            )
            cur.execute("DELETE FROM sports.source_feed_status;")
            rows = [
                ("dk", now_et - timedelta(minutes=5)),
                ("circa", now_et - timedelta(minutes=50)),
                ("pk", now_et - timedelta(hours=3)),
                ("covers", now_et - timedelta(minutes=8)),
                ("sbd", now_et - timedelta(minutes=10)),
                ("pp", now_et - timedelta(minutes=12)),
                ("action", now_et - timedelta(minutes=15)),
            ]
            for key, ts in rows:
                cur.execute(
                    "INSERT INTO sports.source_feed_status (source_key, last_updated_at) VALUES (%s, %s)",
                    [key, ts],
                )

    def test_load_source_feed_freshness_scrubbed_vs_unscrubbed(self):
        from .views import _load_source_feed_freshness

        scrubbed = _load_source_feed_freshness(is_public_paid=True)
        by_key_s = {item["key"]: item for item in scrubbed}
        self.assertEqual(by_key_s["dk"]["label"], "Public Book 1")
        self.assertEqual(by_key_s["circa"]["label"], "Sharp Book 1")
        self.assertEqual(by_key_s["pk"]["label"], "Public Syndicate Data")
        self.assertEqual(by_key_s["covers"]["label"], "Contest Consensus")
        self.assertEqual(by_key_s["sbd"]["label"], "Small Stakes Book 1")
        self.assertEqual(by_key_s["pp"]["label"], "Recreational Public Book 2")
        self.assertEqual(by_key_s["action"]["label"], "Public Consensus 1")
        self.assertEqual(by_key_s["dk"]["status_class"], "fresh")
        self.assertEqual(by_key_s["circa"]["status_class"], "aging")
        self.assertEqual(by_key_s["pk"]["status_class"], "stale")

        real = _load_source_feed_freshness(is_public_paid=False)
        by_key_r = {item["key"]: item for item in real}
        self.assertEqual(by_key_r["dk"]["label"], "DraftKings")
        self.assertEqual(by_key_r["circa"]["label"], "Circa")
        self.assertEqual(by_key_r["pk"]["label"], "Pikkit")
        self.assertEqual(by_key_r["covers"]["label"], "Covers")
        self.assertEqual(by_key_r["sbd"]["label"], "SBD")
        self.assertEqual(by_key_r["pp"]["label"], "PlayerProps")
        self.assertEqual(by_key_r["action"]["label"], "Action Network")

    def _extract_freshness_box_html(self, html: str) -> str:
        start = html.find('class="source-freshness-box"')
        self.assertNotEqual(start, -1, "source-freshness-box not rendered on board")
        end = html.find("</div>\n            </div>", start)
        if end == -1:
            end = start + 2500
        return html[start:end]

    @patch("sports.views.fetch_board_rows", return_value=[])
    @patch("sports.views._fetch_sport_card_counts", return_value={"ALL": 0})
    def test_board_renders_role_based_book_names_in_freshness_box(self, _mock_counts, _mock_rows):
        from .models import UserProfile
        # 1. PUBLIC_PAID (regular view): scrubbed names only
        pub_u = User.objects.create_user(username="pub_feed_user", password="pw")
        UserProfile.objects.update_or_create(user=pub_u, defaults={"role": "PUBLIC_PAID"})
        self.client.force_login(pub_u)
        resp_pub = self.client.get(reverse("board"))
        self.assertEqual(resp_pub.status_code, 200)
        pub_box = self._extract_freshness_box_html(resp_pub.content.decode("utf-8"))
        for expected in ("Public Book 1", "Sharp Book 1", "Public Syndicate Data", "Contest Consensus", "Small Stakes Book 1", "Recreational Public Book 2", "Public Consensus 1"):
            self.assertIn(expected, pub_box)
        for forbidden in ("DraftKings", "Circa", "Pikkit", "PlayerProps", "Action Network"):
            self.assertNotIn(forbidden, pub_box)

        # 2. VIP view: unscrubbed real names
        vip_u = User.objects.create_user(username="vip_feed_user", password="pw")
        UserProfile.objects.update_or_create(user=vip_u, defaults={"role": "VIP"})
        self.client.force_login(vip_u)
        resp_vip = self.client.get(reverse("board"))
        self.assertEqual(resp_vip.status_code, 200)
        vip_box = self._extract_freshness_box_html(resp_vip.content.decode("utf-8"))
        for expected in ("DraftKings", "Circa", "Pikkit", "Covers", "SBD", "PlayerProps", "Action Network"):
            self.assertIn(expected, vip_box)

        # 3. ADMIN view: unscrubbed real names; ?preview=public_paid scrubs; ?preview=vip unscrubs
        adm_u = User.objects.create_superuser(username="adm_feed_user", email="a@example.com", password="pw")
        UserProfile.objects.update_or_create(user=adm_u, defaults={"role": "ADMIN"})
        self.client.force_login(adm_u)

        resp_adm = self.client.get(reverse("board"))
        self.assertEqual(resp_adm.status_code, 200)
        adm_box = self._extract_freshness_box_html(resp_adm.content.decode("utf-8"))
        self.assertIn("DraftKings", adm_box)
        self.assertIn("Circa", adm_box)

        resp_adm_pub = self.client.get(reverse("board") + "?preview=public_paid")
        self.assertEqual(resp_adm_pub.status_code, 200)
        adm_pub_box = self._extract_freshness_box_html(resp_adm_pub.content.decode("utf-8"))
        self.assertIn("Public Book 1", adm_pub_box)
        self.assertNotIn("DraftKings", adm_pub_box)

        resp_adm_vip = self.client.get(reverse("board") + "?preview=vip")
        self.assertEqual(resp_adm_vip.status_code, 200)
        adm_vip_box = self._extract_freshness_box_html(resp_adm_vip.content.decode("utf-8"))
        self.assertIn("DraftKings", adm_vip_box)
        self.assertIn("Circa", adm_vip_box)


class VsinPauseControlTests(TestCase):
    def test_live_dotenv_read_and_force_unpause_overrides_stale_os_environ(self):
        import tempfile
        from pathlib import Path
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from vsin_captcha_guard import read_vsin_paused_flag, set_vsin_paused_flag

        orig_env = os.environ.get("VSIN_PAUSED")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_p = Path(tmp)
                (tmp_p / ".env").write_text("FOO=bar\nVSIN_PAUSED=1\n", encoding="utf-8")
                (tmp_p / ".env.local").write_text("VSIN_PAUSED=1\n", encoding="utf-8")
                os.environ["VSIN_PAUSED"] = "1"
                self.assertTrue(read_vsin_paused_flag(repo_dir=tmp_p))

                # Flip back to 0 — even if a worker had stale VSIN_PAUSED=1 in os.environ, live read returns False
                res = set_vsin_paused_flag(paused=False, repo_dir=tmp_p)
                self.assertFalse(res["vsin_paused"])
                self.assertEqual(res["env_value"], "0")
                self.assertIn("VSIN_PAUSED=0", (tmp_p / ".env").read_text(encoding="utf-8"))
                self.assertIn("VSIN_PAUSED=0", (tmp_p / ".env.local").read_text(encoding="utf-8"))
                os.environ["VSIN_PAUSED"] = "1"
                self.assertFalse(read_vsin_paused_flag(repo_dir=tmp_p))
        finally:
            if orig_env is None:
                os.environ.pop("VSIN_PAUSED", None)
            else:
                os.environ["VSIN_PAUSED"] = orig_env

    @patch("sports.ops_console._is_mac_studio", return_value=True)
    @patch("sports.ops_console._apply_local_vsin_control", return_value={"ok": True, "vsin_paused": False, "env_value": "0", "refresh_started": True, "refresh_pid": 4242})
    def test_ops_dashboard_force_vsin_unpause_post(self, mock_apply, _mock_mac):
        from .models import UserProfile
        adm_u = User.objects.create_superuser(username="ops_vsin_admin", email="ops@example.com", password="pw")
        UserProfile.objects.update_or_create(user=adm_u, defaults={"role": "ADMIN"})
        self.client.force_login(adm_u)

        resp = self.client.post(reverse("ops_dashboard"), {"action": "force_vsin_unpause"})
        self.assertEqual(resp.status_code, 302)
        mock_apply.assert_called_once_with(paused=False, trigger_refresh=True)


class CompositeScorePickPipelineTests(TestCase):
    def _make_row(self, gid, sport, market_key, sources, combined_gap, away="AwayTeam", home="HomeTeam"):
        return {
            "id": gid,
            "sport": sport,
            "sport_prefix": sport,
            "away_team": away,
            "home_team": home,
            "is_final": False,
            "time_label": "7:30 PM",
            "markets": [
                {
                    "key": market_key,
                    "combined_gap": combined_gap,
                    "source_count": len(sources),
                    "sharp_pick": ("over" if combined_gap > 0 else "under") if market_key == "total" else ("home" if combined_gap > 0 else "away"),
                    "sources": sources,
                }
            ],
        }

    def test_evaluate_composite_threshold_plays_across_sports(self):
        from .board import evaluate_composite_threshold_plays

        # NHL ML floor is B >= 36 (balanced multi-book agreement with low gap/src < 25)
        nhl_row = self._make_row(
            991001,
            "NHL",
            "moneyline",
            [
                {"key": "dk", "gap": 18.0, "tickets": 40, "cash": 58},
                {"key": "circa", "gap": 16.0, "tickets": 42, "cash": 58},
                {"key": "pikkit", "gap": 15.0, "tickets": 44, "cash": 59},
                {"key": "sbd", "gap": 14.0, "tickets": 45, "cash": 59},
            ],
            combined_gap=63.0,
        )
        nhl_plays = evaluate_composite_threshold_plays(nhl_row, min_sources=2)
        self.assertEqual(len(nhl_plays), 1)
        self.assertEqual(nhl_plays[0]["market_key"], "moneyline")
        self.assertEqual(nhl_plays[0]["recommended_pick"], "home")
        self.assertEqual(nhl_plays[0]["threshold"], 36)
        self.assertGreaterEqual(nhl_plays[0]["pre_ai_score"], 36)

        # CBB Total floor is B >= 50 (e.g. 6 books agreeing at ~18% each -> gap/src=18, side_pre >= 50)
        cbb_tot_row = self._make_row(
            991002,
            "CBB",
            "total",
            [
                {"key": "dk", "gap": -24.0, "tickets": 70, "cash": 46},
                {"key": "circa", "gap": -22.0, "tickets": 65, "cash": 43},
                {"key": "pikkit", "gap": -20.0, "tickets": 64, "cash": 44},
                {"key": "sbd", "gap": -20.0, "tickets": 66, "cash": 46},
                {"key": "pp", "gap": -18.0, "tickets": 62, "cash": 44},
                {"key": "action", "gap": -16.0, "tickets": 60, "cash": 44},
            ],
            combined_gap=-120.0,
        )
        cbb_plays = evaluate_composite_threshold_plays(cbb_tot_row, min_sources=2)
        self.assertEqual(len(cbb_plays), 1)
        self.assertEqual(cbb_plays[0]["market_key"], "total")
        self.assertEqual(cbb_plays[0]["recommended_pick"], "under")
        self.assertEqual(cbb_plays[0]["threshold"], 50)
        self.assertGreaterEqual(cbb_plays[0]["pre_ai_score"], 50)

        # Weak row below threshold must not qualify
        weak_row = self._make_row(
            991003,
            "CBB",
            "spread",
            [
                {"key": "dk", "gap": 5.0, "tickets": 50, "cash": 55},
                {"key": "pikkit", "gap": 4.0, "tickets": 50, "cash": 54},
            ],
            combined_gap=9.0,
        )
        self.assertEqual(evaluate_composite_threshold_plays(weak_row, min_sources=2), [])

        # Single-source market must not qualify when min_sources=2
        single_src_row = self._make_row(
            991004,
            "NHL",
            "moneyline",
            [{"key": "dk", "gap": 32.0, "tickets": 30, "cash": 62}],
            combined_gap=32.0,
        )
        self.assertEqual(evaluate_composite_threshold_plays(single_src_row, min_sources=2), [])

    def test_find_good_ai_candidates_includes_composite_threshold_plays(self):
        from .board import find_good_ai_candidates

        # NHL ML play: combined_gap=55 (<70 Top Signal), 1 opposing book (not unanimous Best Value),
        # yet clears NHL ML composite threshold B >= 36.
        nhl_row = self._make_row(
            991010,
            "NHL",
            "moneyline",
            [
                {"key": "dk", "gap": 24.0, "tickets": 35, "cash": 59},
                {"key": "circa", "gap": 22.0, "tickets": 38, "cash": 60},
                {"key": "pikkit", "gap": 18.0, "tickets": 42, "cash": 60},
                {"key": "sbd", "gap": -2.0, "tickets": 52, "cash": 50},
            ],
            combined_gap=62.0,
            away="Rangers",
            home="Bruins",
        )
        cands = find_good_ai_candidates([nhl_row], min_sources=2)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["sports_data_id"], 991010)
        self.assertEqual(cands[0]["market"], "moneyline")
        self.assertEqual(cands[0]["pick"], "home")
        self.assertIn("Composite [B", cands[0]["reason"])

    def test_check_starting_soon_composite_trigger_grouping_dedup_and_slack_parsing(self):
        import sys
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        from check_starting_soon_alerts import (
            group_triggers_by_pick_type,
            is_pick_type_already_sent,
        )
        from post_slack import (
            build_alert_blocks,
            parse_alert_line,
            split_alert_message,
        )

        # Dedup recognizes composite trigger prefixes
        self.assertTrue(is_pick_type_already_sent({"2530127_comp_spread_away": "2026-11-24T19:15:00"}, 2530127, "side"))
        self.assertTrue(is_pick_type_already_sent({"2530084_comp_total_under": "2026-11-24T19:15:00"}, 2530084, "total"))

        # Grouping prioritizes DT > Composite > Standard Gap
        grouped = group_triggers_by_pick_type([
            {"type": "side", "key": "1_side_25", "market_key": "spread", "pick_key": "away"},
            {"type": "composite_spread", "is_composite": True, "composite_score": 57, "key": "1_comp_spread_away", "market_key": "spread", "pick_key": "away"},
        ])
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0][3]["type"], "composite_spread")

        # Slack block parsing renders ⭐ Composite Score Alert header cleanly
        msg = (
            "⭐ COMPOSITE SCORE ALERT!: 8:00 PM CBB Take Louisville (-1.5 Points) against rotation number: 601 "
            "threshold: <https://gpt-bet.com/betsy/decision-tree/glossary#board-legend|Composite [B 57] ≥ 50 CBB Floor (60.6%)> (7 sources) "
            "matchup: Louisville @ Texas Tech volume: $133,708 avg_cash: 62% avg_tickets: 44% ai_score: 7.4/10"
        )
        title, lines = split_alert_message(msg)
        self.assertIn("Composite Score Alert", title)
        self.assertEqual(len(lines), 1)
        parsed = parse_alert_line(lines[0])
        self.assertIn("Louisville", parsed.get("instruction", ""))
        blocks = build_alert_blocks(msg, channel_name="cbb")
        self.assertEqual(blocks[0]["type"], "header")
        self.assertEqual(blocks[0]["text"]["text"], "⭐ Composite Score Alert")

    def test_check_and_send_alerts_queues_composite_threshold_play_into_ai_pipeline(self):
        import sys
        from unittest.mock import MagicMock
        from datetime import datetime, timedelta
        sys.path.insert(0, str(settings.BASE_DIR.parent))
        import check_starting_soon_alerts as csa

        # Upcoming CBB game in 25 minutes with volume < $30K ($22K) and gap/src < 25 (112/6 = 18.7),
        # so ONLY the Composite Score [B] threshold qualifies it for the AI pipeline!
        future_dt = datetime.now() + timedelta(minutes=25)
        fake_raw = {
            "id": 999888,
            "sport": "CBB",
            "away_team": "Louisville",
            "home_team": "Texas Tech",
            "date": future_dt,
            "start_time_confirmed": True,
            "status": "notstarted",
            "is_final": False,
            "away_score": None,
            "home_score": None,
            "rot": 601,
            "pk_id": "pk_test_1",
            "total_wagered_pk": 22000.0,
            "wager_sum": 22000.0,
            "line_spread_dk": 2.5,
            "tickets_dk": 30, "cash_dk": 56,
            "tickets_circa": 35, "cash_circa": 58,
            "tickets_pk": 66, "cash_pk": 44,
            "tickets_sbd": 36, "cash_sbd": 56,
            "tickets_pp": 38, "cash_pp": 58,
            "tickets_a": 40, "cash_a": 56,
        }

        fake_cols = list(fake_raw.keys())
        fake_vals = [fake_raw[k] for k in fake_cols]

        mock_cursor = MagicMock()
        mock_cursor.__enter__.return_value = mock_cursor
        mock_cursor.description = [(c,) for c in fake_cols]
        mock_cursor.fetchall.return_value = [tuple(fake_vals)]

        fake_snap = MagicMock()
        fake_snap.pk = "11111111-1111-1111-1111-111111111111"
        fake_snap.ai_summary = "• Strong road composite alignment."
        fake_snap.super_grok_fable_avg_score = None

        fake_attempt = MagicMock()
        fake_attempt.pk = 42
        fake_attempt.status = csa.ModelAnalysisAttempt.STATUS_PENDING

        with patch.object(csa.connection, "cursor", return_value=mock_cursor), \
             patch.object(csa, "load_sent_state", return_value={}), \
             patch.object(csa, "attach_vsin_picks", lambda rows: None), \
             patch.object(csa, "attach_health_grades", lambda rows: None), \
             patch.object(csa, "evaluate_decision_tree_game", return_value={"qualifies": False, "plays": []}), \
             patch("sports.models.GameAnalysisSnapshot.objects.filter", return_value=MagicMock(order_by=MagicMock(return_value=[]))), \
             patch.object(csa, "create_snapshot", return_value=fake_snap) as mock_create_snap, \
             patch.object(csa, "latest_attempts", side_effect=[{}, {"openai": fake_attempt}]), \
             patch.object(csa, "create_attempt") as mock_create_att, \
             patch.object(csa, "launch_attempts") as mock_launch, \
             patch.object(csa, "provider_results", return_value=[
                 {"provider": "openai", "score": 7.5, "status": "complete"},
                 {"provider": "gemini", "score": 7.6, "status": "complete"},
                 {"provider": "gpt_oss", "score": 7.4, "status": "complete"},
             ]), \
             patch.object(csa, "is_three_models_summary_complete", return_value=True), \
             patch.object(csa.ModelAnalysisAttempt.objects, "filter") as mock_att_filter, \
             patch("update_live_scores.resolve_bovada_matchup", return_value={}), \
             patch.object(csa.subprocess, "run", return_value=MagicMock(returncode=0, stdout="ok", stderr="")) as mock_sub:
            mock_att_filter.return_value.count.return_value = 0
            csa.check_and_send_alerts(dry_run=True, channel="ai-service-plays")

        mock_create_snap.assert_called_once_with(
            sports_data_id=999888,
            market="spread",
            pick="away",
            requested_by=None,
        )
        self.assertGreaterEqual(mock_create_att.call_count, 1)
        # In dry_run=True launch_attempts is intentionally skipped, while Slack dry-run cmd is invoked
        mock_launch.assert_not_called()
        mock_sub.assert_called_once()
        slack_args = mock_sub.call_args[0][0]
        self.assertIn("--alert", slack_args)
        alert_msg = slack_args[slack_args.index("--alert") + 1]
        self.assertIn("⭐ COMPOSITE SCORE ALERT!:", alert_msg)
        self.assertIn("Composite [B", alert_msg)
        self.assertIn("Louisville", alert_msg)

    @patch("sports.views.queue_all_providers", return_value=[101, 102, 103])
    @patch("sports.views.get_or_create_shared_snapshot")
    @patch("sports.views.attach_consensus", lambda *a, **kw: None)
    @patch("sports.views.attach_vsin_picks", lambda *a, **kw: None)
    @patch("sports.views.fetch_board_rows")
    def test_ai_grade_good_candidates_view_queues_composite_play(self, mock_fetch, mock_get_snap, mock_queue):
        from .models import UserProfile
        vip_u = User.objects.create_superuser(username="comp_vip_test", email="compvip@example.com", password="pw")
        UserProfile.objects.update_or_create(user=vip_u, defaults={"role": "ADMIN"})
        self.client.force_login(vip_u)

        mock_fetch.return_value = [
            self._make_row(
                991020,
                "NBA",
                "spread",
                [
                    {"key": "dk", "gap": 24.0, "tickets": 32, "cash": 56},
                    {"key": "circa", "gap": 22.0, "tickets": 34, "cash": 56},
                    {"key": "pikkit", "gap": 20.0, "tickets": 36, "cash": 56},
                    {"key": "sbd", "gap": 18.0, "tickets": 38, "cash": 56},
                ],
                combined_gap=84.0,
                away="Bulls",
                home="Celtics",
            )
        ]
        snap_mock = MagicMock()
        snap_mock.pk = "22222222-2222-2222-2222-222222222222"
        mock_get_snap.return_value = (snap_mock, True)

        resp = self.client.post(
            reverse("ai_grade_good_candidates"),
            data=json.dumps({"sport": "NBA"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["queued_games"], 1)
        self.assertEqual(data["queued_attempts"], 3)
        mock_queue.assert_called_once_with(snap_mock, vip_u)


class NonAdminThreeStrikeLockoutTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from . import middleware
        middleware._GUARD_TABLE_READY = False
        middleware._ensure_login_guard_table()

    def setUp(self):
        from django.db import connection
        from axes.models import AccessAttempt
        from .models import UserProfile

        AccessAttempt.objects.all().delete()
        with connection.cursor() as cur:
            cur.execute("DELETE FROM sports_login_guard")

        self.non_admin = User.objects.create_user(
            username="member_regular", email="member@example.com", password="CorrectUserPass1!"
        )
        UserProfile.objects.update_or_create(user=self.non_admin, defaults={"role": "VIP"})

        self.admin_user = User.objects.create_superuser(
            username="jadm_test_sec", email="adm@example.com", password="CorrectAdminHighEntropy!2026"
        )
        UserProfile.objects.update_or_create(user=self.admin_user, defaults={"role": "ADMIN"})

    def test_non_admin_locks_out_on_third_wrong_password_across_clients(self):
        client_a = Client(HTTP_USER_AGENT="TestBrowserA/1.0")
        client_b = Client(HTTP_USER_AGENT="TestBrowserB/2.0")

        # Attempts 1 and 2 fail normally (HTTP 200 login form with error)
        r1 = client_a.post("/accounts/login/", {"username": "member_regular", "password": "wrong1"})
        self.assertEqual(r1.status_code, 200)
        r2 = client_b.post("/accounts/login/", {"username": "member_regular", "password": "wrong2"})
        self.assertEqual(r2.status_code, 200)

        # 3rd wrong password immediately triggers HTTP 429 lockout
        r3 = client_a.post("/accounts/login/", {"username": "member_regular", "password": "wrong3"})
        self.assertEqual(r3.status_code, 429)

        # Even a brand-new client with the CORRECT password is blocked while locked out
        client_c = Client(HTTP_USER_AGENT="TestBrowserC/3.0")
        r4 = client_c.post("/accounts/login/", {"username": "member_regular", "password": "CorrectUserPass1!"})
        self.assertEqual(r4.status_code, 429)

    def test_admin_retains_five_attempt_threshold(self):
        client = Client(HTTP_USER_AGENT="AdminTestBrowser/1.0")
        for i in range(1, 5):
            resp = client.post("/accounts/login/", {"username": "jadm_test_sec", "password": f"wrong_{i}"})
            self.assertEqual(resp.status_code, 200, f"Admin locked prematurely on attempt {i}")

        r5 = client.post("/accounts/login/", {"username": "jadm_test_sec", "password": "wrong_5"})
        self.assertEqual(r5.status_code, 429)


class CanonicalGptBetHyperlinkTests(SimpleTestCase):
    def test_resolve_canonical_base_url_defaults_to_gpt_bet_unless_public_or_beta_prefix(self):
        from django.test import RequestFactory
        from .middleware import resolve_canonical_base_url

        factory = RequestFactory()
        self.assertEqual(resolve_canonical_base_url(None), "https://gpt-bet.com")
        self.assertEqual(
            resolve_canonical_base_url(factory.get("/", HTTP_HOST="betsy.gpt-bet.com")),
            "https://gpt-bet.com",
        )
        self.assertEqual(
            resolve_canonical_base_url(factory.get("/", HTTP_HOST="127.0.0.1:8001")),
            "https://gpt-bet.com",
        )
        self.assertEqual(
            resolve_canonical_base_url(factory.get("/", HTTP_HOST="public.gpt-bet.com")),
            "https://public.gpt-bet.com",
        )
        self.assertEqual(
            resolve_canonical_base_url(factory.get("/", HTTP_HOST="beta.gpt-bet.com")),
            "https://beta.gpt-bet.com",
        )
        self.assertEqual(
            resolve_canonical_base_url(
                factory.get("/", HTTP_HOST="127.0.0.1:8001", HTTP_X_FORWARDED_HOST="beta1.gpt-bet.com")
            ),
            "https://beta1.gpt-bet.com",
        )
        self.assertEqual(
            resolve_canonical_base_url(
                factory.get("/", HTTP_HOST="127.0.0.1:8001", HTTP_X_FORWARDED_HOST="public-vip.gpt-bet.com")
            ),
            "https://public-vip.gpt-bet.com",
        )

    def test_https_redirect_middleware_canonicalizes_betsy_host_and_preserves_public_beta(self):
        from django.http import HttpResponse
        from django.test import RequestFactory
        from .middleware import HttpsRedirectMiddleware

        factory = RequestFactory()
        mw = HttpsRedirectMiddleware(lambda req: HttpResponse("OK"))

        res_betsy = mw(factory.get("/betsy/games/123/?q=1", HTTP_HOST="betsy.gpt-bet.com", HTTP_X_FORWARDED_PROTO="https"))
        self.assertEqual(res_betsy.status_code, 302)
        self.assertEqual(res_betsy["Location"], "https://gpt-bet.com/betsy/games/123/?q=1")

        res_pub = mw(factory.get("/betsy/", HTTP_HOST="public.gpt-bet.com", HTTP_X_FORWARDED_PROTO="https"))
        self.assertEqual(res_pub.status_code, 200)

        res_beta_http = mw(
            factory.get("/betsy/", HTTP_HOST="127.0.0.1:8001", HTTP_X_FORWARDED_HOST="beta2.gpt-bet.com", HTTP_X_FORWARDED_PROTO="http")
        )
        self.assertEqual(res_beta_http.status_code, 302)
        self.assertEqual(res_beta_http["Location"], "https://beta2.gpt-bet.com/betsy/")

    def test_post_slack_normalizes_betsy_links_while_preserving_public_and_beta(self):
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from post_slack import normalize_gpt_bet_links

        self.assertEqual(
            normalize_gpt_bet_links("See <https://betsy.gpt-bet.com/betsy/analysis/abc|Analysis>"),
            "See <https://gpt-bet.com/betsy/analysis/abc|Analysis>",
        )
        self.assertEqual(
            normalize_gpt_bet_links("https://public.gpt-bet.com/betsy/picks/"),
            "https://public.gpt-bet.com/betsy/picks/",
        )
        self.assertEqual(
            normalize_gpt_bet_links("https://beta1.gpt-bet.com/betsy/"),
            "https://beta1.gpt-bet.com/betsy/",
        )

    def test_sicsports_rerank_reminder_missed_5u_and_45d_streak_incorporation(self):
        import os
        import sys
        import tempfile
        from datetime import date, datetime, timedelta
        from pathlib import Path
        from zoneinfo import ZoneInfo

        repo_root = str(Path(__file__).resolve().parents[2])
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)

        import monitor_chao as mc
        import morning_alert_summary as mas
        import sport_auto_rules as sar

        # 1. SIC Sports channel routing & locked-order neat 1-line formatting
        self.assertEqual(mc.SICSCORE_CHANNEL, "sicsports")
        self.assertEqual(mc.BETSY_CHANNEL, "sicsports")

        now_ny = datetime(2026, 12, 2, 16, 0, tzinfo=ZoneInfo("America/New_York"))
        locked_picks = [
            {
                "mid": 101,
                "sport": "NFL",
                "pick_text": "Chargers -3 -110 [1 Star]",
                "prop": False,
                "score_gemini": 6.2,
                "average_score": 6.2,
                "result": True,
                "alignment": {"matches_most": False, "has_positive_lm_rlm": False},
                "game": {"sport": "NFL", "date": datetime(2026, 12, 2, 13, 0, tzinfo=ZoneInfo("America/New_York"))},
            },
            {
                "mid": 102,
                "sport": "NBA",
                "pick_text": "Celtics -4.5 -110 [2 Stars]",
                "prop": False,
                "score_gemini": 7.9,
                "average_score": 7.8,
                "result": None,
                "alignment": {"matches_most": True, "has_positive_lm_rlm": True},
                "game": {"sport": "NBA", "date": datetime(2026, 12, 2, 19, 30, tzinfo=ZoneInfo("America/New_York"))},
            },
        ]
        # With preserve_order=True, #1 stays mid=101 (Chargers ✅) even though #2 (Celtics) has higher AI rank_key
        msg_locked = mc.format_ranked_summary_message(
            locked_picks,
            date_label="2026-12-02",
            preserve_order=True,
            now_ny=now_ny,
        )
        lines_locked = msg_locked.splitlines()
        self.assertEqual(len(lines_locked), 3)  # Header + 2 single-line plays
        self.assertTrue(lines_locked[1].startswith("1. ✅ *[NFL] Chargers -3 -110*"))
        self.assertTrue(lines_locked[2].startswith("2. ⏳ *[NBA] Celtics -4.5 -110*"))

        # 2. #sicsports daily morning reminder: "5-2 +3u yesterday, plays already booked for today as a reminder:"
        yest_dt = date(2026, 12, 1)
        chao_hist = []
        for idx in range(5):
            chao_hist.append({"date": yest_dt, "outcome": "WIN", "units": 1.0, "risk": 1.1})
        for idx in range(2):
            chao_hist.append({"date": yest_dt, "outcome": "LOSS", "units": -1.0, "risk": 1.0})
        booked_today = [locked_picks[1]]
        chao_txt, _ = mas.build_chao_slack_payload(yest_dt, chao_hist, today_unstarted=booked_today)
        self.assertIn("*5-2 +3u yesterday*, plays already booked for today as a reminder:", chao_txt)
        self.assertIn("1. ⏳ *[NBA] Celtics -4.5 -110* [★★]", chao_txt)
        self.assertNotIn("```", chao_txt)

        # Empty yesterday + empty today -> silent
        empty_txt, _ = mas.build_chao_slack_payload(yest_dt, [], today_unstarted=[])
        self.assertEqual(empty_txt, "")

        # 3. Silent on 0 channel alerts UNLESS >= +5.0u night missed by ignoring criteria X again
        silent_rows = [
            {
                "gid": 5001,
                "sport": "NBA",
                "date": yest_dt - timedelta(days=2),
                "away": "A",
                "home": "B",
                "market": "spread",
                "pick": "home",
                "outcome": "WIN",
                "units": 0.91,
                "risk": 1.0,
                "avg_score": 7.5,
                "openai": 7.5,
                "gemini": 7.5,
                "m_gap": 30.0,
                "avg_gap_per_src": 22.0,
                "vol": 80000.0,
                "oriented_lm": 1.0,
                "passes_active_rules": True,
                "active_rule_reason": "Kept",
            }
        ]
        _, txt_zero, _ = mas.build_sport_slack_payload("NBA", yest_dt, silent_rows, dry_run=True)
        self.assertEqual(txt_zero, "")

        # Add blocked plays on NBA low-gap Gemini < 7.5: positive on a prior day AND +5.46u (6-0) last night
        missed_rows = list(silent_rows)
        missed_rows.append({
            "gid": 5099,
            "sport": "NBA",
            "date": yest_dt - timedelta(days=4),
            "away": "P1",
            "home": "P2",
            "market": "spread",
            "pick": "home",
            "outcome": "WIN",
            "units": 1.0,
            "risk": 1.0,
            "avg_score": 7.3,
            "openai": 7.4,
            "gemini": 7.2,
            "m_gap": 24.0,
            "avg_gap_per_src": 12.0,
            "vol": 80000.0,
            "oriented_lm": 1.0,
            "passes_active_rules": False,
            "active_rule_reason": "NBA low-gap (12.0) & Gem 7.2 < 7.5 (Rule B4)",
        })
        for k in range(6):
            missed_rows.append({
                "gid": 5100 + k,
                "sport": "NBA",
                "date": yest_dt,
                "away": f"Aw{k}",
                "home": f"Hm{k}",
                "market": "spread",
                "pick": "home",
                "outcome": "WIN",
                "units": 0.91,
                "risk": 1.0,
                "avg_score": 7.3,
                "openai": 7.4,
                "gemini": 7.2,
                "m_gap": 24.0,
                "avg_gap_per_src": 12.0,
                "vol": 80000.0,
                "oriented_lm": 1.0,
                "passes_active_rules": False,
                "active_rule_reason": "NBA low-gap (12.0) & Gem 7.2 < 7.5 (Rule B4)",
            })
        _, txt_missed, _ = mas.build_sport_slack_payload("NBA", yest_dt, missed_rows, dry_run=True)
        self.assertIn("No alerts posted yesterday", txt_missed)
        self.assertIn("NBA Gemini < 7.5 on low-gap (<20/src)", txt_missed)
        self.assertIn("6-0 (+5.46u)", txt_missed)

        # 4. 45d sliding window + 3x in a row advice -> auto-incorporates into sport_rule_overrides.json
        with tempfile.TemporaryDirectory() as tmpdir:
            ov_path = os.path.join(tmpdir, "overrides.json")
            st_path = os.path.join(tmpdir, "streaks.json")
            trend_rows = []
            base_day = date(2026, 11, 28)
            # 12 high-AI (>= 7.40) winners and 6 low-AI (7.15) losers inside 45d window
            for idx in range(12):
                trend_rows.append({
                    "gid": 7000 + idx,
                    "sport": "CBB",
                    "date": base_day - timedelta(days=idx + 1),
                    "market": "spread",
                    "pick": "home",
                    "outcome": "WIN",
                    "units": 0.91,
                    "risk": 1.0,
                    "avg_score": 7.55,
                    "openai": 7.5,
                    "gemini": 7.6,
                    "m_gap": 35.0,
                    "avg_gap_per_src": 22.0,
                    "vol": 120000.0,
                    "oriented_lm": 1.0,
                    "passes_active_rules": True,
                })
            for idx in range(6):
                trend_rows.append({
                    "gid": 7100 + idx,
                    "sport": "CBB",
                    "date": base_day - timedelta(days=idx + 1),
                    "market": "spread",
                    "pick": "home",
                    "outcome": "LOSS",
                    "units": -1.0,
                    "risk": 1.0,
                    "avg_score": 7.15,
                    "openai": 7.5,
                    "gemini": 7.5,
                    "m_gap": 35.0,
                    "avg_gap_per_src": 22.0,
                    "vol": 120000.0,
                    "oriented_lm": 1.0,
                    "passes_active_rules": True,
                })

            r1 = sar.evaluate_45d_suggestions_and_streak(
                "CBB", trend_rows, base_day, lambda r: bool(r.get("passes_active_rules")),
                overrides_path=ov_path, streak_path=st_path,
            )
            self.assertEqual(r1["status"], "suggested")
            self.assertEqual(r1["streak"], 1)

            r2 = sar.evaluate_45d_suggestions_and_streak(
                "CBB", trend_rows, base_day + timedelta(days=1), lambda r: bool(r.get("passes_active_rules")),
                overrides_path=ov_path, streak_path=st_path,
            )
            self.assertEqual(r2["status"], "suggested")
            self.assertEqual(r2["streak"], 2)

            r3 = sar.evaluate_45d_suggestions_and_streak(
                "CBB", trend_rows, base_day + timedelta(days=2), lambda r: bool(r.get("passes_active_rules")),
                overrides_path=ov_path, streak_path=st_path,
            )
            self.assertEqual(r3["status"], "incorporated")
            self.assertEqual(r3["streak"], 3)
            self.assertIn("Auto-incorporated rule change (3x in a row, 45d)", r3["text"])

            saved_ov = sar.load_sport_overrides(ov_path)
            self.assertIn("CBB", saved_ov)
            ov_dec, ov_reason, _ = sar.check_sport_override_gates(
                sport="CBB",
                market="spread",
                avg_score=7.15,
                openai_sc=7.5,
                gemini_sc=7.5,
                m_gap=35.0,
                avg_gap_per_src=22.0,
                oriented_lm=1.0,
                vol=120000.0,
                overrides_map=saved_ov,
            )
            self.assertIs(ov_dec, False)
            self.assertIn("45d auto-rule", ov_reason)

            from unittest.mock import patch as _patch
            import check_starting_soon_alerts as csa
            import slack_alert_reactions as slrx
            with _patch.object(sar, "DEFAULT_OVERRIDES_FILE", ov_path):
                qual_ok, qual_reason = csa.evaluate_sport_channel_qualification(
                    "CBB",
                    "spread",
                    "home",
                    7.15,
                    results={"openai": {"score": 7.5}, "gemini": {"score": 7.5}},
                    markets={"spread": {"combined_gap": 44.0, "source_count": 2}},
                    raw_game={"lm_spread_change_pk": 1.0, "total_wagered_pk": 120000},
                )
            self.assertFalse(qual_ok)
            self.assertIn("45d auto-rule", qual_reason)

            self.assertEqual(slrx._emoji_for_outcome("WIN"), "white_check_mark")
            self.assertEqual(slrx._emoji_for_outcome("LOSS"), "x")
            self.assertEqual(slrx._emoji_for_outcome("PUSH"), "heavy_minus_sign")


class AutoBettingAndExchangeSettingsTests(TestCase):
    """Verifies User Settings, Auto-Betting preferences, Fernet vault encryption, and Kalshi V2 signing."""

    @classmethod
    def setUpClass(cls):
        from sports.autobetting import ensure_autobet_tables
        ensure_autobet_tables(force=True)
        super().setUpClass()

    def setUp(self):
        from django.contrib.auth.models import User
        from sports.models import UserProfile

        self.user = User.objects.create_user(
            username="autobet_tester",
            email="tester@gpt-bet.com",
            password="StrongTestPassword!2026",
        )
        prof, _ = UserProfile.objects.get_or_create(user=self.user)
        prof.role = "VIP"
        prof.phone_number = "555-867-5309"
        prof.save()
        self.client.force_login(self.user)

    def test_user_settings_and_autobetting_pages_render_csp_clean(self):
        resp_acct = self.client.get("/betsy/settings/")
        self.assertEqual(resp_acct.status_code, 200)
        html_acct = resp_acct.content.decode("utf-8")
        self.assertIn("User Settings", html_acct)
        self.assertIn("/betsy/settings/autobetting/", html_acct)
        self.assertNotIn("cdn.tailwindcss.com", html_acct)
        self.assertNotIn("unpkg.com/lucide", html_acct)

        resp_ab = self.client.get("/betsy/settings/autobetting/")
        self.assertEqual(resp_ab.status_code, 200)
        html_ab = resp_ab.content.decode("utf-8")
        self.assertIn("Auto-Bet Preferences, Exchange Keys &amp; Slip Guardrails", html_ab)
        self.assertIn("Prediction &amp; Sports Exchanges", html_ab)

        resp_root = self.client.get("/settings/autobetting/")
        self.assertEqual(resp_root.status_code, 200)

    def test_save_autobet_preferences_persists_and_syncs_phone(self):
        import json
        from sports.models import UserProfile

        payload = {
            "sports": ["NFL", "NBA", "NHL"],
            "books": ["Circa", "DraftKings"],
            "exchanges": ["Kalshi", "ProphetX"],
            "betTypes": {
                "side": True,
                "total": False,
                "tt": True,
                "mlMode": "range",
                "mlMin": "-180",
                "mlMax": "+150",
            },
            "unitSize": 250,
            "boxPref": "To Win",
            "testAmount": 250,
            "notifications": {
                "push": True,
                "sms": True,
                "phone": "212-555-0199",
                "winLoss": True,
                "daily": True,
                "weekly": True,
            },
            "isArmed": True,
        }
        resp = self.client.post(
            "/betsy/api/settings/autobetting/save/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["preferences"]["unitSize"], 250)
        self.assertEqual(body["preferences"]["boxPref"], "To Win")
        self.assertEqual(body["preferences"]["exchanges"], ["Kalshi", "ProphetX"])
        self.assertTrue(body["preferences"]["isArmed"])

        prof = UserProfile.objects.get(user=self.user)
        self.assertEqual(prof.phone_number, "212-555-0199")

    def test_kalshi_ed25519_and_rsa_encryption_and_signing(self):
        import base64
        import json
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa
        from django.db import connection
        from sports.autobetting import (
            build_kalshi_limit_order_url,
            build_kalshi_v2_market_order_payload,
            get_decrypted_exchange_credentials,
            sign_kalshi_v2_request,
        )

        ed_priv = ed25519.Ed25519PrivateKey.generate()
        ed_pem = ed_priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")

        save_resp = self.client.post(
            "/betsy/api/settings/exchange/save/",
            data=json.dumps({
                "exchange_slug": "kalshi",
                "is_enabled": True,
                "execution_mode": "market_only",
                "public_key_id": "a9b1c2d3-4e5f-6789-abcd-ef0123456789",
                "raw_secret": ed_pem,
                "max_order_usd": 300,
                "use_demo": True,
            }),
            content_type="application/json",
        )
        self.assertEqual(save_resp.status_code, 200)
        save_json = save_resp.json()
        self.assertTrue(save_json["ok"])
        self.assertTrue(save_json["exchange"]["has_secret"])
        ed_key_body = ed_pem.strip().splitlines()[1]
        self.assertNotIn(ed_key_body, json.dumps(save_json))
        self.assertNotIn("encrypted_secret", save_json["exchange"])

        with connection.cursor() as cur:
            cur.execute(
                "SELECT encrypted_secret FROM sports_user_exchange_credentials WHERE user_id = %s AND exchange_slug = 'kalshi'",
                [self.user.id],
            )
            stored_cipher = cur.fetchone()[0]
        self.assertTrue(stored_cipher.startswith("gAAAAA"))
        self.assertNotIn("BEGIN PRIVATE KEY", stored_cipher)

        dec = get_decrypted_exchange_credentials(self.user, "kalshi")
        self.assertEqual(dec["private_secret"].strip(), ed_pem.strip())

        ts = "1733120000123"
        sig_b64 = sign_kalshi_v2_request(ed_pem, ts, "GET", "/trade-api/v2/portfolio/balance?limit=5")
        ed_priv.public_key().verify(
            base64.b64decode(sig_b64),
            f"{ts}GET/trade-api/v2/portfolio/balance".encode("utf-8"),
        )

        rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        rsa_pem = rsa_priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        rsa_sig_b64 = sign_kalshi_v2_request(rsa_pem, ts, "POST", "/trade-api/v2/portfolio/events/orders")
        rsa_priv.public_key().verify(
            base64.b64decode(rsa_sig_b64),
            f"{ts}POST/trade-api/v2/portfolio/events/orders".encode("utf-8"),
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256(),
        )

        order = build_kalshi_v2_market_order_payload(
            ticker="KXNBAGAME-26DEC02BOSMIA-BOS",
            yes_or_no="yes",
            stake_usd=100,
            max_price_dollars=0.62,
            max_order_usd=250,
        )
        self.assertEqual(order["side"], "bid")
        self.assertEqual(order["time_in_force"], "immediate_or_cancel")
        self.assertEqual(order["price"], "0.62")
        self.assertEqual(order["count"], "161.00")

        limit_url = build_kalshi_limit_order_url(ticker="KXNBAGAME-26DEC02BOSMIA-BOS")
        self.assertEqual(limit_url, "https://kalshi.com/markets/kxnbagame/kxnbagame-26dec02bosmia")






































