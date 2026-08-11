import os
import sys
import subprocess
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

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
from .board import consensus_label, normalize_board_row, sort_board_rows, summarize_rows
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

    def test_analysis_score_parsing(self):
        self.assertEqual(score_from_text("Confidence 7.5/10"), 7.5)
        self.assertEqual(score_from_text("MAD_GOOD_BET"), 8.0)
        self.assertEqual(score_from_text("VERY_BAD_BET"), 2.0)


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


class VsinViewsAndPropMatchingTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="testvsinuser", password="password")
        self.client.force_login(self.user)

    def test_vsin_refresh_picks_endpoint(self):
        url = reverse("vsin_refresh_picks")
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data.get("status"), "ok")

    def test_vsin_run_model_endpoint(self):
        url = reverse("vsin_run_model", kwargs={"mid": 1234567})
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue("success" in data or "error" in data)

    def test_prop_player_team_matching(self):
        from splits_helper import resolve_prop_player_team_game
        candidates = [
            (1, "2026-07-25", "MLB", "New York Yankees", "Boston Red Sox", "20260725MLB00001"),
        ]
        matched = resolve_prop_player_team_game(candidates, "MLB", "Aaron Judge Over 0.5 HRs")
        self.assertIsNotNone(matched)
        self.assertEqual(matched[3], "New York Yankees")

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
        self.assertTrue(User.objects.filter(username="newsignupuser").exists())

    def test_analysis_queue_view_handles_missing_attempts(self):
        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=101,
            market="money_line",
            pick="Yankees ML",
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
        self.client.force_login(user)

        res_active = self.client.get(reverse("board"))
        self.assertEqual(res_active.status_code, 200)
        self.assertFalse(res_active.context["is_historical"])

        res_hist = self.client.get(reverse("board_historical"))
        self.assertEqual(res_hist.status_code, 200)
        self.assertTrue(res_hist.context["is_historical"])
        self.assertEqual(len(res_hist.context["date_choices"]), 11)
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








