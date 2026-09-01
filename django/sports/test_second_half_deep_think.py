from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import GameAnalysisSnapshot
from .second_half_deep_think import (
    DEFAULT_PROFILE_SPEC,
    GameCandidate,
    build_prompt,
    fallback_summary,
    is_pending_response,
    merge_summary,
    parse_profile_spec,
    poll_interval_seconds,
    post_ready_slack,
    record_completion,
    slack_deadline_passed,
)
from .slack_alerts import build_second_half_alert_blocks, sport_alert_channel
from pikkit_refresh_event import extract_scores_and_status
from update_live_scores import normalize_espn_status


class HalftimeDeepThinkHelperTests(SimpleTestCase):
    def test_prompt_contains_live_context_and_required_second_half_outputs(self):
        candidate = GameCandidate(
            sports_data_id=42,
            sport="NFL",
            away_team="Buffalo Bills",
            home_team="New York Jets",
            game_start=timezone.now(),
            away_score=17,
            home_score=10,
        )

        prompt = build_prompt(candidate)

        self.assertIn("Buffalo Bills vs New York Jets", prompt)
        self.assertIn("HALFTIME", prompt)
        self.assertIn("Buffalo Bills 17, New York Jets 10", prompt)
        self.assertIn("best 2H bet", prompt)
        self.assertIn("Do not use Deep Research", prompt)

    def test_polling_cadence_matches_requested_windows(self):
        self.assertEqual(poll_interval_seconds(0), 180)
        self.assertEqual(poll_interval_seconds(179), 1)
        self.assertEqual(poll_interval_seconds(180), 60)
        self.assertEqual(poll_interval_seconds(599), 60)
        self.assertEqual(poll_interval_seconds(600), 30)
        self.assertEqual(poll_interval_seconds(899), 30)
        self.assertEqual(poll_interval_seconds(900), 60)

    def test_deep_think_check_back_placeholder_is_not_a_completed_answer(self):
        self.assertTrue(
            is_pending_response(
                "I'm on it. Responses with Deep Think can take some time, so check back "
                "in a bit. Generating your response… Check back later"
            )
        )
        self.assertFalse(
            is_pending_response("Best 2H bet: Houston +1.5. Projected final score: 8-5.")
        )

    def test_profile_defaults_provide_three_profiles_and_four_tabs(self):
        profiles = parse_profile_spec(DEFAULT_PROFILE_SPEC)
        self.assertEqual([profile.label for profile in profiles], ["Joe", "Joey", "Joseph"])
        self.assertEqual([profile.port for profile in profiles], [9225, 9223, 9224])
        self.assertEqual(sum(profile.capacity for profile in profiles), 4)

    def test_summary_fallback_and_merge_preserve_pregame_summary(self):
        text = """
        Best 2H bet: Jets +3.5.
        Projected 2H score: Jets 13, Bills 10.
        Main risk: Buffalo's explosive pass game.
        """
        summary = fallback_summary(text)
        merged = merge_summary("• Pregame lean: Bills ML.", summary)
        self.assertIn("Best 2H bet", summary)
        self.assertIn("Pregame lean", merged)
        self.assertIn("2H Deep Think:", merged)

    def test_slack_deadline_returns_true_after_fifteen_minutes(self):
        now = timezone.now()
        snapshot = SimpleNamespace(
            second_half_deep_think_detected_at=now - timedelta(minutes=16),
            second_half_deep_think_started_at=now - timedelta(minutes=15),
        )
        self.assertTrue(slack_deadline_passed(snapshot, now=now))

    def test_espn_status_keeps_halftime_distinct_from_live(self):
        self.assertEqual(normalize_espn_status("STATUS_HALFTIME", "Halftime"), "halftime")
        self.assertEqual(normalize_espn_status("STATUS_IN_PROGRESS", "3rd Quarter"), "inprogress")
        self.assertEqual(normalize_espn_status("STATUS_FINAL", "Final", completed=True), "finished")

    def test_pikkit_status_keeps_halftime_distinct_from_live(self):
        halftime = extract_scores_and_status({"info": {"status": "half_time"}}, "NFL")
        live = extract_scores_and_status({"info": {"status": "live"}}, "NFL")

        self.assertEqual(halftime["status"], "halftime")
        self.assertFalse(halftime["is_final"])
        self.assertEqual(live["status"], "inprogress")

    def test_second_half_alert_uses_sport_channel_and_analysis_link(self):
        snapshot = SimpleNamespace(pk="00000000-0000-0000-0000-000000000042", ai_summary="• Best 2H bet: Under 24.5")
        blocks, url = build_second_half_alert_blocks(
            snapshot,
            {
                "sport": "CFB",
                "away_team": "Away",
                "home_team": "Home",
                "away_score": 14,
                "home_score": 17,
            },
        )
        self.assertEqual(sport_alert_channel("CFB"), "cfb")
        self.assertIn(str(snapshot.pk), url)
        self.assertIn("Under 24.5", str(blocks))


class HalftimeDeepThinkPersistenceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="halftime-viewer", password="test-password")
        self.user.profile.role = "VIP"
        self.user.profile.save(update_fields=["role"])

    @patch("sports.views.attach_vsin_picks")
    def test_analysis_detail_renders_second_half_deep_think_result(self, _mock_attach):
        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=4242,
            market="spread",
            pick="pass",
            selection_text="Away @ Home - Second-half Deep Think",
            context_hash="halftime-test-hash",
            context_markdown="# Halftime context",
            raw_data={
                "game": {
                    "id": 4242,
                    "sport": "NFL",
                    "sport_prefix": "NFL",
                    "away_team": "Away",
                    "home_team": "Home",
                    "markets": [],
                }
            },
            ai_summary="2H Deep Think:\n• Best 2H bet: Away +3.5",
            second_half_deep_think_status=GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE,
            second_half_deep_think_text="Full Deep Think second-half analysis.",
            second_half_deep_think_profile="Joe",
            second_half_deep_think_chat_url="https://gemini.google.com/app/test-chat",
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("analysis_snapshot_detail", args=[snapshot.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Gemini Deep Think - Second Half")
        self.assertContains(response, "Full Deep Think second-half analysis")
        self.assertContains(response, "via Joe")
        self.assertContains(response, "Open Gemini conversation")

    def test_no_slack_marks_only_the_selected_manual_game_as_skipped(self):
        now = timezone.now()
        selected = GameAnalysisSnapshot.objects.create(
            sports_data_id=5151,
            market="spread",
            pick="pass",
            selection_text="Selected manual test",
            context_hash="selected-manual-test",
            context_markdown="# Context",
            raw_data={},
            second_half_deep_think_status=GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE,
            second_half_deep_think_text="Selected result",
            second_half_deep_think_started_at=now,
            second_half_deep_think_detected_at=now,
        )
        untouched = GameAnalysisSnapshot.objects.create(
            sports_data_id=5252,
            market="spread",
            pick="pass",
            selection_text="Another game",
            context_hash="another-game",
            context_markdown="# Context",
            raw_data={},
            second_half_deep_think_status=GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE,
            second_half_deep_think_text="Another result",
            second_half_deep_think_started_at=now,
            second_half_deep_think_detected_at=now,
        )

        post_ready_slack(no_slack=True, sports_data_id=selected.sports_data_id)

        selected.refresh_from_db()
        untouched.refresh_from_db()
        self.assertIsNotNone(selected.second_half_deep_think_slack_skipped_at)
        self.assertIsNone(untouched.second_half_deep_think_slack_skipped_at)

    @patch(
        "sports.second_half_deep_think.summarize_with_agy",
        return_value="• Best 2H bet: Away +3.5",
    )
    def test_completion_persists_full_text_and_succinct_summary(self, _mock_summary):
        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=5353,
            market="spread",
            pick="pass",
            selection_text="Completion test",
            context_hash="completion-test",
            context_markdown="# Context",
            raw_data={"game": {"away_team": "Away", "home_team": "Home"}},
            second_half_deep_think_status=GameAnalysisSnapshot.SECOND_HALF_STATUS_RUNNING,
        )

        completed = record_completion(
            snapshot.pk,
            "Full Deep Think result. Best 2H bet: Away +3.5.",
            "https://gemini.google.com/app/test-completion",
        )

        self.assertEqual(
            completed.second_half_deep_think_text,
            "Full Deep Think result. Best 2H bet: Away +3.5.",
        )
        self.assertEqual(
            completed.second_half_deep_think_status,
            GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE,
        )
        self.assertIn("Best 2H bet: Away +3.5", completed.ai_summary)
