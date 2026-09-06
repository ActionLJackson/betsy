import datetime as dt
import json
import tempfile
import unittest
from unittest.mock import MagicMock

import api_sports as api


def game_row(sport, home="Home Club", away="Away Club", when=None):
    when = when or dt.datetime(2026, 9, 5, 20, 0)
    return (1, sport, home, away, when, False, None, None, None)


def event(product="basketball", status="FT", home="Home Club", away="Away Club",
          when="2026-09-06T00:00:00Z", home_score=101, away_score=99,
          league="NBA", identifier=1):
    result = {
        "id": identifier,
        "date": when,
        "status": {"short": status, "long": "Finished" if status == "FT" else "In Play"},
        "league": {"id": 12, "name": league},
        "teams": {"home": {"name": home}, "away": {"name": away}},
        "scores": {
            "home": {"total": home_score},
            "away": {"total": away_score},
        },
    }
    if product == "football":
        result["game"] = {
            "id": result.pop("id"),
            "date": {"timezone": "UTC", "timestamp": 1788739200},
            "status": result.pop("status"),
        }
        result.pop("date")
    if product == "soccer":
        result.pop("id")
        result.pop("date")
        result.pop("status")
        result.pop("scores")
        result["fixture"] = {"id": identifier, "date": when, "status": {"short": status}}
        result["goals"] = {"home": home_score, "away": away_score}
        result["score"] = {"fulltime": {"home": home_score, "away": away_score}}
    return result


class Response:
    def __init__(self, payload, status=200, headers=None):
        self.payload = payload
        self.status_code = status
        self.headers = headers or {}

    def json(self):
        return self.payload


class ParsingTests(unittest.TestCase):
    def test_supported_repository_sports_and_explicit_unsupported_sports(self):
        for sport in ("NFL", "CFB", "NBA", "WNBA", "CBB", "MLB", "KBO", "NPB", "NHL", "SOC", "MLS"):
            self.assertIsNotNone(api.product_for_sport(sport), sport)
        for sport in ("TEN", "TENNIS", "ATP", "WTA", "UFC", "MMA", "BOX"):
            self.assertIsNone(api.product_for_sport(sport), sport)

    def test_product_payloads_map_live_final_and_halftime(self):
        cases = [
            ("football", "FT", "finished", True),
            ("basketball", "Q3", "inprogress", False),
            ("baseball", "IN7", "inprogress", False),
            ("hockey", "HT", "halftime", False),
        ]
        for product, status, expected_status, final in cases:
            parsed = api._score_result(event(product, status=status), product)
            self.assertEqual(parsed["status_type"], expected_status)
            self.assertIs(parsed["is_final"], final)
            self.assertEqual((parsed["home_score"], parsed["away_score"]), (101, 99))

    def test_overtime_regulation_scores_are_derived_only_from_explicit_overtime(self):
        item = event()
        item["scores"]["home"]["over_time"] = 8
        item["scores"]["away"]["over_time"] = 6
        parsed = api._score_result(item, "basketball")
        self.assertEqual((parsed["home_reg_score"], parsed["away_reg_score"]), (93, 93))
        self.assertTrue(parsed["is_overtime"])

    def test_overtime_status_without_breakdown_does_not_invent_regulation_scores(self):
        parsed = api._score_result(event(status="AOT"), "basketball")
        self.assertTrue(parsed["is_overtime"])
        self.assertIsNone(parsed["home_reg_score"])
        self.assertIsNone(parsed["away_reg_score"])

    def test_null_overtime_field_is_not_overtime(self):
        item = event("football")
        item["scores"]["home"]["overtime"] = None
        item["scores"]["away"]["overtime"] = None
        parsed = api._score_result(item, "football")
        self.assertFalse(parsed["is_overtime"])
        self.assertEqual(parsed["home_reg_score"], parsed["home_score"])

    def test_live_american_football_game_container_is_parsed(self):
        item = event("football", status="Q4", home_score=51, away_score=6)
        parsed = api._score_result(item, "football")
        self.assertEqual(parsed["status_type"], "inprogress")
        self.assertFalse(parsed["is_final"])
        self.assertIsNotNone(parsed["dt_est"])

    def test_soccer_aet_keeps_fulltime_regulation_score(self):
        item = event("soccer", status="AET", home_score=3, away_score=2, league="Premier League")
        item["score"]["fulltime"] = {"home": 2, "away": 2}
        parsed = api._score_result(item, "soccer")
        self.assertEqual((parsed["home_score"], parsed["away_score"]), (3, 2))
        self.assertEqual((parsed["home_reg_score"], parsed["away_reg_score"]), (2, 2))
        self.assertTrue(parsed["is_overtime"])

    def test_postponed_cancelled_and_incomplete_final_never_supply_scores(self):
        for status in ("PST", "CANC"):
            parsed = api._score_result(event("soccer", status=status, home_score=0, away_score=0), "soccer")
            self.assertIsNone(parsed["home_score"])
            self.assertFalse(parsed["is_final"])
        self.assertIsNone(api._score_result(event(home_score=None), "basketball"))


class MatchingTests(unittest.TestCase):
    def source(self, sport="NBA", **kwargs):
        return api.ApiSportsScoreSource([game_row(sport, **kwargs)], key="test")

    def test_matches_both_teams_league_and_kickoff(self):
        source = self.source()
        source.loaded.add("basketball")
        source.events["basketball"] = [event()]
        result = source.scores("NBA", "Home Club", "Away Club", dt.datetime(2026, 9, 5, 20))
        self.assertEqual((result["home_score"], result["away_score"]), (101, 99))

    def test_reversed_home_away_is_reoriented(self):
        source = self.source()
        source.loaded.add("basketball")
        source.events["basketball"] = [event(home="Away Club", away="Home Club", home_score=88, away_score=91)]
        result = source.scores("NBA", "Home Club", "Away Club", dt.datetime(2026, 9, 5, 20))
        self.assertEqual((result["home_score"], result["away_score"]), (91, 88))

    def test_translations_are_used_for_both_opponents(self):
        translations = {
            ("NBA", "nyk"): "New York Knicks",
            ("NBA", "lal"): "Los Angeles Lakers",
        }
        source = api.ApiSportsScoreSource([game_row("NBA", "NYK", "LAL")], translations=translations, key="test")
        source.loaded.add("basketball")
        source.events["basketball"] = [event(home="New York Knicks", away="Los Angeles Lakers")]
        self.assertIsNotNone(source.scores("NBA", "NYK", "LAL", dt.datetime(2026, 9, 5, 20)))

    def test_repository_aliases_are_used(self):
        aliases = {"NHL": {
            "NSH": ["nashville", "predators"],
            "VGK": ["vegas golden knights", "golden knights"],
        }}
        row = game_row("NHL", "NSH", "VGK")
        source = api.ApiSportsScoreSource([row], aliases=aliases, key="test")
        source.loaded.add("hockey")
        source.events["hockey"] = [event(home="Nashville Predators", away="Vegas Golden Knights", league="NHL")]
        self.assertIsNotNone(source.scores("NHL", "NSH", "VGK", row[4]))

    def test_wrong_league_or_one_team_match_is_rejected(self):
        source = self.source()
        source.loaded.add("basketball")
        source.events["basketball"] = [event(away="Other Club", league="WNBA")]
        self.assertIsNone(source.scores("NBA", "Home Club", "Away Club", dt.datetime(2026, 9, 5, 20)))

    def test_nba_and_wnba_leagues_are_not_interchangeable(self):
        self.assertTrue(api.league_compatible("NBA", event(league="NBA")))
        self.assertFalse(api.league_compatible("NBA", event(league="NBA W")))
        self.assertTrue(api.league_compatible("WNBA", event(league="NBA W")))
        self.assertFalse(api.league_compatible("WNBA", event(league="NBA")))

    def test_ambiguous_doubleheader_without_distinct_kickoff_is_skipped(self):
        source = self.source()
        source.loaded.add("basketball")
        source.events["basketball"] = [event(identifier=1), event(identifier=2)]
        self.assertIsNone(source.scores("NBA", "Home Club", "Away Club", dt.datetime(2026, 9, 5, 20)))

    def test_doubleheader_uses_unique_closest_kickoff(self):
        source = self.source()
        source.loaded.add("basketball")
        source.events["basketball"] = [
            event(identifier=1, when="2026-09-05T17:00:00Z", home_score=80),
            event(identifier=2, when="2026-09-06T00:00:00Z", home_score=101),
        ]
        result = source.scores("NBA", "Home Club", "Away Club", dt.datetime(2026, 9, 5, 20))
        self.assertEqual(result["home_score"], 101)


class ClientTests(unittest.TestCase):
    def test_correct_product_host_key_header_budget_and_timeout(self):
        session = MagicMock()
        session.get.return_value = Response({"response": []})
        client = api.ApiSportsClient(key="secret", session=session, request_budget=1, timeout=7)
        client.get("soccer", "/fixtures", {"date": "2026-09-05"})
        args, kwargs = session.get.call_args
        self.assertEqual(args[0], "https://v3.football.api-sports.io/fixtures")
        self.assertEqual(kwargs["headers"], {"x-apisports-key": "secret"})
        self.assertEqual(kwargs["timeout"], 7)
        with self.assertRaises(api.ApiSportsStopped):
            client.get("soccer", "/fixtures")

    def test_per_product_budget_stops_only_that_product(self):
        session = MagicMock()
        session.get.return_value = Response({"response": []})
        client = api.ApiSportsClient(key="secret", session=session, request_budget=10, per_product_budget=1)
        client.get("hockey", "/games")
        with self.assertRaises(api.ApiSportsStopped):
            client.get("hockey", "/games")
        client.get("baseball", "/games")
        self.assertEqual(session.get.call_count, 2)

    def test_missing_key_stops_before_http(self):
        session = MagicMock()
        client = api.ApiSportsClient(key="", session=session)
        with self.assertRaisesRegex(api.ApiSportsStopped, "API_SPORTS_KEY"):
            client.get("baseball", "/games")
        session.get.assert_not_called()

    def test_http_auth_and_rate_limits_open_product_circuit(self):
        for code in (401, 403, 429):
            session = MagicMock()
            session.get.return_value = Response({}, code)
            client = api.ApiSportsClient(key="secret", session=session)
            with self.assertRaises(api.ApiSportsStopped):
                client.get("hockey", "/games")
            with self.assertRaises(api.ApiSportsStopped):
                client.get("hockey", "/games")
            self.assertEqual(session.get.call_count, 1)

    def test_http_200_quota_and_subscription_errors_open_circuit(self):
        for errors in ({"rateLimit": "request quota reached"}, ["subscription required"]):
            session = MagicMock()
            session.get.return_value = Response({"errors": errors, "response": []})
            client = api.ApiSportsClient(key="secret", session=session)
            with self.assertRaises(api.ApiSportsStopped):
                client.get("football", "/games")
            with self.assertRaises(api.ApiSportsStopped):
                client.get("football", "/games")
            self.assertEqual(session.get.call_count, 1)

    def test_metadata_cache_and_explicit_bypass(self):
        with tempfile.TemporaryDirectory() as directory:
            first_session = MagicMock()
            first_session.get.return_value = Response({"response": [{"league": {"id": 1}}]})
            first = api.ApiSportsClient(key="secret", session=first_session, cache_dir=directory)
            first.get("basketball", "/leagues", {"search": "NBA"}, metadata=True)

            cached_session = MagicMock()
            cached = api.ApiSportsClient(key="secret", session=cached_session, cache_dir=directory)
            payload = cached.get("basketball", "/leagues", {"search": "NBA"}, metadata=True)
            self.assertEqual(payload["response"][0]["league"]["id"], 1)
            cached_session.get.assert_not_called()

            bypass_session = MagicMock()
            bypass_session.get.return_value = Response({"response": []})
            bypass = api.ApiSportsClient(key="secret", session=bypass_session, cache_dir=directory, bypass_cache=True)
            bypass.get("basketball", "/leagues", {"search": "NBA"}, metadata=True)
            bypass_session.get.assert_called_once()

    def test_league_discovery_is_filtered_cached_and_bounded(self):
        session = MagicMock()
        session.get.return_value = Response({"response": [{"league": {"id": 12, "name": "NBA"}}]})
        with tempfile.TemporaryDirectory() as directory:
            source = api.ApiSportsScoreSource([game_row("NBA")], key="secret", session=session, cache_dir=directory)
            leagues = source.discover_leagues("basketball", "NBA", season=2026)
            self.assertEqual(leagues[0]["league"]["id"], 12)
            self.assertEqual(session.get.call_count, 1)
            self.assertEqual(session.get.call_args.kwargs["params"], {"search": "NBA", "season": 2026})

    def test_required_league_and_season_are_discovered_then_scoped(self):
        schedule = event(league="NBA")
        session = MagicMock()
        session.get.side_effect = [
            Response({"errors": {"league": "league and season parameters required"}, "response": []}),
            Response({"response": [{
                "league": {"id": 12, "name": "NBA"},
                "seasons": [{"season": 2026, "current": True}],
            }]}),
            Response({"response": [schedule]}),
        ]
        with tempfile.TemporaryDirectory() as directory:
            row = game_row("NBA", when=dt.datetime(2026, 9, 5, 12))
            source = api.ApiSportsScoreSource([row], key="secret", session=session, cache_dir=directory)
            result = source.scores("NBA", "Home Club", "Away Club", row[4])
        self.assertIsNotNone(result)
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(session.get.call_args.kwargs["params"], {
            "date": "2026-09-05", "league": 12, "season": 2026,
        })

    def test_football_league_discovery_uses_unfiltered_endpoint_and_year(self):
        session = MagicMock()
        session.get.side_effect = [
            Response({"errors": {"season": "league and season parameters required"}, "response": []}),
            Response({"response": [{
                "league": {"id": 2, "name": "NCAA"},
                "seasons": [{"year": 2026, "current": True}],
            }]}),
            Response({"response": [event("football", league="NCAA")]}),
        ]
        with tempfile.TemporaryDirectory() as directory:
            row = game_row("CFB", when=dt.datetime(2026, 9, 6, 12))
            source = api.ApiSportsScoreSource([row], key="secret", session=session, cache_dir=directory)
            self.assertIsNotNone(source.scores("CFB", "Home Club", "Away Club", row[4]))
        self.assertEqual(session.get.call_args_list[1].kwargs["params"], {})
        self.assertEqual(session.get.call_args_list[2].kwargs["params"]["season"], 2026)

    def test_score_schedules_are_fresh_and_batched_by_date(self):
        session = MagicMock()
        session.get.return_value = Response({"response": []})
        noon = dt.datetime(2026, 9, 5, 12)
        games = [game_row("NBA", when=noon), game_row("NBA", home="Second", away="Third", when=noon)]
        source = api.ApiSportsScoreSource(games, key="secret", session=session)
        source.scores("NBA", "Home Club", "Away Club", games[0][4])
        source.scores("NBA", "Second", "Third", games[1][4])
        # Both games share one local/UTC schedule date; the product loads once.
        self.assertEqual(session.get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
