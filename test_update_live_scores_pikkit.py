import contextlib
import datetime
import io
import unittest
from unittest.mock import MagicMock, patch

import update_live_scores as updater


def event(status='closed', home_score=28, away_score=14):
    return {'info': {
        '_id': 'event-1', 'status': status,
        'start_time': '2026-09-05T20:00:00Z',
        'event_info': {'home': {'full': 'Home'}, 'away': {'full': 'Away'}},
        'event_context': {'home': {'score': home_score}, 'away': {'score': away_score}},
    }}


class PikkitScoresTests(unittest.TestCase):
    def parse(self, payload, home='Home', away='Away', sport='CFB'):
        return updater.pikkit_score_result(payload, 'event-1', sport, home, away, {})

    def test_final_and_reversed_sides(self):
        payload = event()
        payload['info']['event_context']['home']['scoring'] = [7, 7, 7, 7]
        payload['info']['event_context']['away']['scoring'] = [0, 0, 7, 7]
        result = self.parse(payload, home='Away', away='Home')
        self.assertTrue(result['is_final'])
        self.assertEqual((result['home_score'], result['away_score']), (14, 28))
        self.assertEqual((result['home_reg_score'], result['away_reg_score']), (14, 28))

    def test_stale_periods_do_not_become_regulation_score(self):
        payload = event(home_score=38, away_score=14)
        payload['info']['event_context']['home']['scoring'] = [14, 7]
        payload['info']['event_context']['away']['scoring'] = [0, 7]
        result = self.parse(payload)
        self.assertEqual((result['home_score'], result['away_score']), (38, 14))
        self.assertIsNone(result['home_reg_score'])
        self.assertIsNone(result['away_reg_score'])
        self.assertIsNone(result['is_overtime'])

    def test_missing_score_or_wrong_event_is_rejected(self):
        for payload in (event(home_score=None), {'info': {'_id': 'wrong'}}):
            with self.assertRaises(ValueError):
                self.parse(payload)

    def test_unrelated_teams_are_rejected(self):
        with self.assertRaises(ValueError):
            self.parse(event(), home='Illinois', away='Washington')

    def test_tennis_games_and_sets_are_distinct(self):
        payload = event(home_score=2, away_score=0)
        context = payload['info']['event_context']
        context['home']['scoring'] = [6, 6]
        context['away']['scoring'] = [4, 3]
        result = self.parse(payload, sport='TEN')
        self.assertEqual((result['home_score'], result['away_score']), (12, 7))
        self.assertEqual((result['home_reg_score'], result['away_reg_score']), (2, 0))
        del context['away']['scoring']
        with self.assertRaises(ValueError):
            self.parse(payload, sport='TEN')

    def test_live_is_not_final_and_delayed_is_skipped(self):
        self.assertFalse(self.parse(event(status='live'))['is_final'])
        with self.assertRaises(ValueError):
            self.parse(event(status='delayed'))

    def source(self):
        source = updater.PikkitScoreSource.__new__(updater.PikkitScoreSource)
        source.session_id = 'test-session'
        source.translations = {}
        source.cache = {}
        source.disabled = False
        return source

    def test_fresh_request_once_per_id_and_per_run(self):
        with patch('pikkit_lock.pikkit_lock', return_value=contextlib.nullcontext()), \
             patch('pikkit_lock.enforce_pikkit_rate_limit') as rate, \
             patch('pikkit_get_league.get_pikkit_headers', return_value={}), \
             patch('pikkit_get_league.decrypt_pikkit_payload', return_value=event()), \
             patch('requests.get') as get:
            get.return_value.status_code = 200
            get.return_value.text = 'encrypted'
            source = self.source()
            source.scores('event-1', 'CFB', 'Home', 'Away')
            source.scores('event-1', 'CFB', 'Away', 'Home')
            self.assertEqual(get.call_count, 1)
            self.source().scores('event-1', 'CFB', 'Home', 'Away')
            self.assertEqual(get.call_count, 2)
            rate.assert_called_with(min_interval=9.0)

    def test_auth_and_rate_limits_stop_remaining_requests(self):
        for status in (401, 403, 429):
            with patch('pikkit_lock.pikkit_lock', return_value=contextlib.nullcontext()), \
                 patch('pikkit_lock.enforce_pikkit_rate_limit'), \
                 patch('pikkit_get_league.get_pikkit_headers', return_value={}), \
                 patch('requests.get') as get:
                get.return_value.status_code = status
                source = self.source()
                self.assertIsNone(source.scores('event-1', 'CFB', 'Home', 'Away'))
                self.assertIsNone(source.scores('event-2', 'CFB', 'Home', 'Away'))
                self.assertEqual(get.call_count, 1)

    def run_updater(self, dry_run=False, grade_error=False, force=False):
        conn = MagicMock()
        conn.autocommit = False
        cursor = conn.cursor.return_value
        cursor.fetchall.return_value = [
            (1, 'CFB', 'Home', 'Away', datetime.datetime(2026, 9, 5, 16), False, None, None, 'event-1'),
            (2, 'CFB', 'Home', 'Away', datetime.datetime(2026, 9, 5, 16), False, None, None, None),
        ]
        if grade_error:
            def execute(sql, params=None):
                if sql.startswith('SELECT grade_sports_data_game'):
                    raise RuntimeError('grading failed')
            cursor.execute.side_effect = execute
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(patch.object(updater, 'load_team_translations', return_value={}))
            source = stack.enter_context(patch.object(updater, 'PikkitScoreSource'))
            source.return_value.scores.return_value = self.parse(event())
            for name in ('get_sofascore_session', 'fetch_mlb_live_scores', 'fetch_espn_live_scores', 'fetch_sbd_events', 'search_sofascore'):
                stack.enter_context(patch.object(updater, name, side_effect=AssertionError('other provider called')))
            result = updater.update_live_scores(target_date=datetime.date(2026, 9, 5), conn=conn, pikkit=True, dry_run=dry_run, force=force)
            source.return_value.scores.assert_called_once_with('event-1', 'CFB', 'Home', 'Away')
        return conn, cursor, result

    def test_pikkit_only_updates_and_grades_exact_row(self):
        conn, cursor, result = self.run_updater()
        self.assertEqual(result['updated'], 1)
        cursor.execute.assert_any_call('SELECT grade_sports_data_game(%s);', (1,))
        conn.commit.assert_called_once()
        updates = [c for c in cursor.execute.call_args_list if 'UPDATE sports.data' in c.args[0]]
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].args[1][-1], 1)
        self.assertEqual(updates[0].args[0].count('%s'), len(updates[0].args[1]))

    def test_dry_run_does_not_update_or_grade(self):
        conn, cursor, result = self.run_updater(dry_run=True)
        self.assertEqual(result['matched'], 1)
        self.assertEqual(result['updated'], 0)
        conn.commit.assert_not_called()
        self.assertFalse(any('UPDATE sports.data' in c.args[0] or 'grade_sports_data_game' in c.args[0] for c in cursor.execute.call_args_list))

    def test_grading_failure_preserves_score_update(self):
        conn, cursor, result = self.run_updater(grade_error=True)
        cursor.execute.assert_any_call('ROLLBACK TO SAVEPOINT grade_game')
        conn.commit.assert_called_once()
        self.assertEqual(result['updated'], 1)

    def test_force_includes_previously_final_rows(self):
        _, cursor, _ = self.run_updater(force=True)
        query = next(c.args[0] for c in cursor.execute.call_args_list if 'SELECT id, sport' in c.args[0])
        self.assertNotIn('is_final IS NOT TRUE', query)

    def test_has_unconfirmed_start_times(self):
        conn = MagicMock()
        cursor = conn.cursor.return_value
        cursor.fetchone.return_value = [3]
        result = updater.has_unconfirmed_start_times(target_date=datetime.date(2026, 9, 23), conn=conn)
        self.assertTrue(result)
        query = cursor.execute.call_args[0][0]
        self.assertIn("start_time_confirmed IS NOT TRUE", query)

        cursor.fetchone.return_value = [0]
        result_empty = updater.has_unconfirmed_start_times(target_date=datetime.date(2026, 9, 23), conn=conn)
        self.assertFalse(result_empty)


if __name__ == '__main__':
    unittest.main()
