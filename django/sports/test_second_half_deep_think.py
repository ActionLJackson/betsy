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
    calculate_game_halftime_window,
    calculate_imputed_second_half_baselines,
    discover_second_half_markets,
    fallback_summary,
    fetch_opticodds_context,
    find_opticodds_fixture,
    has_placeholder_start_times,
    is_pending_response,
    merge_summary,
    opticodds_fixture_status,
    parse_profile_spec,
    poll_interval_seconds,
    post_ready_slack,
    record_completion,
    render_pregame_prompt_context,
    run_halftime_scheduler,
    slack_deadline_passed,
    wait_for_start_times_if_needed,
)
from .slack_alerts import build_second_half_alert_blocks, sport_alert_channel
from pikkit_refresh_event import extract_scores_and_status
from update_live_scores import normalize_espn_status


class HalftimeDeepThinkHelperTests(SimpleTestCase):
    def test_has_placeholder_start_times_detects_midnight_times(self):
        now = timezone.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        regular = now.replace(hour=19, minute=30, second=0, microsecond=0)

        self.assertTrue(has_placeholder_start_times([{"date": midnight}, {"date": regular}]))
        self.assertFalse(has_placeholder_start_times([{"date": regular}]))
        self.assertFalse(has_placeholder_start_times([]))

    def test_calculate_game_halftime_window_starts_one_hour_post_kickoff(self):
        now = timezone.now()
        poll_start, poll_end = calculate_game_halftime_window(now)

        self.assertEqual(poll_start, now + timedelta(hours=1.0))
        self.assertEqual(poll_end, now + timedelta(hours=3.5))

    def test_wait_for_start_times_if_needed_pauses_and_resolves(self):
        now = timezone.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        populated = now.replace(hour=20, minute=0, second=0, microsecond=0)

        calls = []
        def mock_sleeper(seconds):
            calls.append(seconds)

        pass_results = [
            [{"id": 1, "sport": "NFL", "away_team": "Chiefs", "home_team": "Ravens", "date": midnight, "status": "scheduled", "has_deep_think": False}],
            [{"id": 1, "sport": "NFL", "away_team": "Chiefs", "home_team": "Ravens", "date": populated, "status": "scheduled", "has_deep_think": False}],
        ]

        with patch("sports.second_half_deep_think.get_todays_halftime_targets", side_effect=pass_results):
            games = wait_for_start_times_if_needed(pause_seconds=900, sleeper=mock_sleeper)

        self.assertEqual(len(games), 1)
        self.assertEqual(games[0]["date"], populated)
        self.assertEqual(calls, [900])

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

    def test_second_half_markets_are_discovered_from_runtime_payload(self):
        payload = {
            "data": [
                {"id": "runtime_spread_2h", "name": "2nd Half Point Spread"},
                {"id": "runtime_total_2h", "name": "Second Half Total Points"},
                {"id": "full_game_ml", "name": "Moneyline"},
            ]
        }

        self.assertEqual(
            discover_second_half_markets(payload),
            ["runtime_spread_2h", "runtime_total_2h"],
        )

    def test_opticodds_context_fetches_discovered_markets_and_live_lines(self):
        now = timezone.now()
        candidate = GameCandidate(
            sports_data_id=43,
            sport="NFL",
            away_team="Buffalo Bills",
            home_team="New York Jets",
            game_start=now,
        )

        class FakeResponse:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        class FakeSession:
            def __init__(self):
                self.calls = []

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                if url.endswith("/fixtures"):
                    return FakeResponse({"data": [{
                        "id": "fixture-runtime-1",
                        "start_date": now.isoformat(),
                        "away_team_display": "Buffalo Bills",
                        "home_team_display": "New York Jets",
                        "status": "half",
                    }]})
                if url.endswith("/markets/active"):
                    return FakeResponse({"data": [
                        {"id": "runtime_2h_spread", "name": "2nd Half Point Spread"},
                        {"id": "runtime_2h_total", "name": "2nd Half Total Points"},
                    ]})
                return FakeResponse({"data": [{
                    "id": "fixture-runtime-1",
                    "odds": [{
                        "sportsbook": "DraftKings",
                        "market": "2nd Half Point Spread",
                        "market_id": "runtime_2h_spread",
                        "selection": "Buffalo Bills",
                        "points": 1.5,
                        "price": -110,
                    }],
                }]})

        session = FakeSession()
        context = fetch_opticodds_context(candidate, session=session, api_key="test-key")

        self.assertEqual(context["status"], "ready")
        self.assertEqual(context["fixture_id"], "fixture-runtime-1")
        self.assertEqual(context["market_ids"], ["runtime_2h_spread", "runtime_2h_total"])
        odds_params = session.calls[-1][1]["params"]
        self.assertIn(("market", "runtime_2h_spread"), odds_params)

    def test_opticodds_fixture_match_requires_kickoff_within_fifteen_minutes(self):
        now = timezone.now()
        candidate = GameCandidate(44, "NBA", "Celtics", "Knicks", now)
        close = {
            "id": "close",
            "start_date": (now + timedelta(minutes=14)).isoformat(),
            "away_team_display": "Boston Celtics",
            "home_team_display": "New York Knicks",
        }
        stale = {**close, "id": "stale", "start_date": (now - timedelta(minutes=16)).isoformat()}

        self.assertEqual(find_opticodds_fixture(candidate, [stale, close])["id"], "close")
        self.assertIsNone(find_opticodds_fixture(candidate, [stale]))
        self.assertEqual(opticodds_fixture_status("half"), "halftime")

    def test_prompt_labels_pregame_context_and_web_sources_missing_2h_odds(self):
        snapshot = SimpleNamespace(
            raw_data={"database": {
                "tickets_dk": 72,
                "cash_dk": 41,
                "total_wagered_pk": 125000,
                "close_spread_pk": -3.5,
            }},
            ai_summary="Sharp pregame lean: favorite spread; expected slow start.",
        )
        candidate = GameCandidate(45, "CFB", "Away", "Home", timezone.now())
        prompt = build_prompt(
            candidate,
            opticodds_context={
                "status": "markets_not_live",
                "message": "2H odds unavailable",
            },
            pregame_context=render_pregame_prompt_context(snapshot),
        )

        self.assertIn("PREGAME MARKET SNAPSHOT (not current 2H pricing)", prompt)
        self.assertIn("total_wagered_pk: 125000", prompt)
        self.assertIn("expected slow start", prompt)
        self.assertIn("Web-source the current 2H point spread", prompt)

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

    def test_calculate_imputed_second_half_baselines(self):
        candidate = GameCandidate(
            sports_data_id=777,
            sport="NFL",
            away_team="Kansas City Chiefs",
            home_team="Baltimore Ravens",
            game_start=timezone.now(),
            away_score=14,
            home_score=10,
        )
        snapshot = SimpleNamespace(
            raw_data={
                "database": {
                    "close_total_pk": 48.0,
                    "close_spread_pk": -3.5,
                    "close_ml_pk": -180,
                }
            }
        )
        baselines = calculate_imputed_second_half_baselines(candidate, snapshot)
        self.assertIn("1H Total: 24 pts", baselines)
        self.assertIn("1H Margin: Baltimore Ravens -4", baselines)
        self.assertIn("Imputed 2H Total Baseline: ~24 pts", baselines)
        self.assertIn("Imputed 2H Spread Baseline: Baltimore Ravens -1.8", baselines)

    def test_build_prompt_unsupervised_prediction_instructions(self):
        candidate = GameCandidate(
            sports_data_id=778,
            sport="CFB",
            away_team="Georgia",
            home_team="Alabama",
            game_start=timezone.now(),
            away_score=17,
            home_score=7,
        )
        snapshot = SimpleNamespace(
            raw_data={
                "database": {
                    "close_total_pk": 52.5,
                    "close_spread_pk": -2.5,
                }
            }
        )
        prompt = build_prompt(candidate, snapshot=snapshot)
        self.assertIn("unsupervised predictive analysis", prompt)
        self.assertIn("Do NOT search the web for live lines", prompt)
        self.assertIn("Confidence Scale (0 to 10)", prompt)
        self.assertIn("IMPUTED BASELINES & 1H PERFORMANCE", prompt)

    def test_second_half_alert_includes_elapsed_duration(self):
        now = timezone.now()
        snapshot = SimpleNamespace(
            pk="00000000-0000-0000-0000-000000000099",
            ai_summary="• Best 2H Bet: Take 2H Under 21.5 (-110) or higher\n• Confidence: 8/10",
            second_half_deep_think_started_at=now - timedelta(seconds=525),
            second_half_deep_think_completed_at=now,
        )
        blocks, _ = build_second_half_alert_blocks(
            snapshot,
            {
                "sport": "NFL",
                "away_team": "Chiefs",
                "home_team": "Ravens",
                "away_score": 14,
                "home_score": 10,
            },
        )
        blocks_text = str(blocks)
        self.assertIn("*Analysis Time:* 8m 45s", blocks_text)
        self.assertIn("Take 2H Under 21.5", blocks_text)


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

    @patch("sports.second_half_deep_think.post_second_half_alert", return_value="1788500000.000100")
    def test_post_ready_slack_posts_even_if_halftime_detected_more_than_fifteen_minutes_ago(self, mock_post):
        now = timezone.now()
        snapshot = GameAnalysisSnapshot.objects.create(
            sports_data_id=6464,
            market="spread",
            pick="pass",
            selection_text="Halftime delayed analysis",
            context_hash="halftime-delayed",
            context_markdown="# Context",
            raw_data={"game": {"away_team": "Away", "home_team": "Home"}},
            second_half_deep_think_status=GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE,
            second_half_deep_think_text="Detailed analysis",
            second_half_deep_think_detected_at=now - timedelta(minutes=25),
            second_half_deep_think_started_at=now - timedelta(minutes=24),
            second_half_deep_think_completed_at=now - timedelta(minutes=2),
        )

        with patch("sports.second_half_deep_think.fetch_current_game", return_value={"away_team": "Away", "home_team": "Home", "sport": "NFL"}):
            post_ready_slack(no_slack=False, sports_data_id=snapshot.sports_data_id)

        snapshot.refresh_from_db()
        self.assertEqual(snapshot.second_half_deep_think_slack_ts, "1788500000.000100")
        self.assertIsNone(snapshot.second_half_deep_think_slack_skipped_at)
        mock_post.assert_called_once()
