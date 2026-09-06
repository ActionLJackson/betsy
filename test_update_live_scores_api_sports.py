import contextlib
import datetime
import io
import os
import unittest
from unittest.mock import MagicMock, patch

import update_live_scores as updater


API_RESULT = {
    "source": "API-Sports",
    "status_type": "finished",
    "is_final": True,
    "home_score": 24,
    "away_score": 17,
    "home_reg_score": 24,
    "away_reg_score": 17,
    "is_overtime": False,
    "dt_est": datetime.datetime(2026, 9, 5, 20, tzinfo=datetime.timezone.utc),
}


def connection_for(sport="CFB"):
    conn = MagicMock()
    conn.autocommit = False
    cursor = conn.cursor.return_value
    cursor.fetchall.return_value = [
        (1, sport, "Home", "Away", datetime.datetime(2026, 9, 5, 16), False, None, None, None),
    ]
    return conn, cursor


class ApiSportsUpdaterTests(unittest.TestCase):
    def contexts(self, stack):
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(updater, "load_team_translations", return_value={}))

    def test_api_sports_only_skips_every_other_provider(self):
        conn, cursor = connection_for()
        with contextlib.ExitStack() as stack:
            self.contexts(stack)
            source = stack.enter_context(patch.object(updater, "ApiSportsScoreSource"))
            source.return_value.scores.return_value = API_RESULT
            for name in ("get_sofascore_session", "fetch_mlb_live_scores", "fetch_espn_live_scores", "fetch_sbd_events", "search_sofascore"):
                stack.enter_context(patch.object(updater, name, side_effect=AssertionError("other provider called")))
            summary = updater.update_live_scores(
                target_date=datetime.date(2026, 9, 5), conn=conn, api_sports=True,
            )
        source.return_value.scores.assert_called_once_with("CFB", "Home", "Away", datetime.datetime(2026, 9, 5, 16))
        self.assertEqual(summary["updated"], 1)
        self.assertTrue(any("UPDATE sports.data" in call.args[0] for call in cursor.execute.call_args_list))
        cursor.execute.assert_any_call("SELECT grade_sports_data_game(%s);", (1,))

    def test_api_sports_dry_run_makes_no_writes(self):
        conn, cursor = connection_for()
        with contextlib.ExitStack() as stack:
            self.contexts(stack)
            source = stack.enter_context(patch.object(updater, "ApiSportsScoreSource"))
            source.return_value.scores.return_value = API_RESULT
            summary = updater.update_live_scores(
                target_date=datetime.date(2026, 9, 5), conn=conn,
                api_sports=True, dry_run=True,
            )
        self.assertEqual(summary["matched"], 1)
        self.assertEqual(summary["updated"], 0)
        conn.commit.assert_not_called()
        self.assertFalse(any("UPDATE sports.data" in call.args[0] for call in cursor.execute.call_args_list))

    def test_existing_espn_result_has_precedence(self):
        conn, _ = connection_for("NBA")
        espn_result = dict(API_RESULT, source="ESPN", home_score=110, away_score=100)
        with contextlib.ExitStack() as stack:
            self.contexts(stack)
            stack.enter_context(patch.dict(os.environ, {"API_SPORTS_KEY": "test"}))
            stack.enter_context(patch.object(updater, "get_sofascore_session", return_value=MagicMock()))
            stack.enter_context(patch.object(updater.cffi_requests, "Session", return_value=MagicMock()))
            stack.enter_context(patch.object(updater, "fetch_espn_live_scores", return_value={("HOME", "AWAY"): [espn_result]}))
            source = stack.enter_context(patch.object(updater, "ApiSportsScoreSource"))
            updater.update_live_scores(target_date=datetime.date(2026, 9, 5), conn=conn)
        source.return_value.scores.assert_not_called()

    def test_api_sports_is_fallback_after_sofascore_miss(self):
        conn, _ = connection_for("CBB")
        with contextlib.ExitStack() as stack:
            self.contexts(stack)
            stack.enter_context(patch.dict(os.environ, {"API_SPORTS_KEY": "test"}))
            stack.enter_context(patch.object(updater, "get_sofascore_session", return_value=MagicMock()))
            stack.enter_context(patch.object(updater.cffi_requests, "Session", return_value=MagicMock()))
            stack.enter_context(patch.object(updater, "fetch_espn_live_scores", return_value={}))
            stack.enter_context(patch.object(updater, "search_sofascore", return_value=None))
            source = stack.enter_context(patch.object(updater, "ApiSportsScoreSource"))
            source.return_value.scores.return_value = API_RESULT
            updater.update_live_scores(target_date=datetime.date(2026, 9, 5), conn=conn)
        source.return_value.scores.assert_called_once()

    def test_pikkit_and_api_sports_modes_cannot_be_combined(self):
        conn, _ = connection_for()
        with self.assertRaises(ValueError):
            updater.update_live_scores(conn=conn, pikkit=True, api_sports=True)

    def test_cache_bypass_and_budget_reach_source(self):
        conn, _ = connection_for()
        with contextlib.ExitStack() as stack:
            self.contexts(stack)
            source = stack.enter_context(patch.object(updater, "ApiSportsScoreSource"))
            source.return_value.scores.return_value = None
            updater.update_live_scores(
                target_date=datetime.date(2026, 9, 5), conn=conn,
                api_sports=True, api_sports_no_cache=True, api_sports_budget=4,
            )
        self.assertTrue(source.call_args.kwargs["bypass_cache"])
        self.assertEqual(source.call_args.kwargs["request_budget"], 4)
        conn.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
