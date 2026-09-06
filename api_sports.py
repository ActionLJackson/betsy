"""Quota-conscious API-Sports score recovery for ``update_live_scores``.

The provider operates separate products with separate hosts and schemas.  This
module deliberately exposes one conservative interface: load date schedules in
batches, then return a result only when one fixture is an unambiguous match for
both opponents, the repository sport/league, and kickoff.

Metadata may be cached on disk.  Score/schedule responses are always fresh.
API-Sports does not offer tennis, and combat results do not provide the score
pair required by sports.data, so neither is scoreable here.
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
from difflib import SequenceMatcher
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unicodedata
from zoneinfo import ZoneInfo

import requests


EASTERN = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Product:
    host: str
    schedule_path: str = "/games"
    league_path: str = "/leagues"
    team_path: str = "/teams"
    league_search: bool = True


# Hosts and major endpoint families from the official documentation for each
# API-Sports product.  Basketball covers NBA/WNBA/college competitions; the
# dedicated NBA API is not needed and would spend a second product quota.
PRODUCTS = {
    # API-NFL's /leagues endpoint rejects the common `search` parameter.
    "football": Product("https://v1.american-football.api-sports.io", league_search=False),
    "basketball": Product("https://v1.basketball.api-sports.io"),
    "baseball": Product("https://v1.baseball.api-sports.io"),
    "hockey": Product("https://v1.hockey.api-sports.io"),
    "soccer": Product("https://v3.football.api-sports.io", "/fixtures"),
}


SPORT_PRODUCTS = {
    "NFL": "football", "CFB": "football", "NCAAF": "football",
    "NCAAFB": "football", "XFB": "football", "UFL": "football",
    "NBA": "basketball", "WNBA": "basketball", "CBB": "basketball",
    "NCAAB": "basketball", "NCAAM": "basketball", "NCAAW": "basketball",
    "BASKETBALL": "basketball",
    "MLB": "baseball", "BASEBALL": "baseball", "KBO": "baseball",
    "NPB": "baseball", "CPB": "baseball", "CBASE": "baseball",
    "NHL": "hockey", "HOCKEY": "hockey",
    "SOC": "soccer", "SOCCER": "soccer", "WSOC": "soccer",
    "FIFA": "soccer", "MLS": "soccer", "EPL": "soccer",
    "UCL": "soccer", "UEL": "soccer", "WORLDCUP": "soccer",
}


# These are filters, not hard-coded provider IDs. IDs and seasons remain
# discoverable from /leagues when an endpoint requires explicit scoping.
LEAGUE_HINTS = {
    "NFL": ("NFL",), "CFB": ("NCAA",), "NCAAF": ("NCAA",),
    "NCAAFB": ("NCAA",), "XFB": ("UFL", "XFL"), "UFL": ("UFL",),
    "NBA": ("NBA",), "WNBA": ("NBA W", "WNBA"), "CBB": ("NCAA",),
    "NCAAB": ("NCAA",), "NCAAM": ("NCAA",), "NCAAW": ("NCAA Women",),
    "MLB": ("MLB", "Major League Baseball"), "KBO": ("KBO",),
    "NPB": ("NPB", "Japan"), "CPB": ("Chinese Professional", "CPBL"),
    "CBASE": ("NCAA",), "NHL": ("NHL",), "MLS": ("Major League Soccer",),
    "EPL": ("Premier League",), "UCL": ("Champions League",),
    "UEL": ("Europa League",), "WORLDCUP": ("World Cup",),
}


FINISHED = {"FT", "AET", "PEN", "AOT", "AP", "FINAL", "FINISHED", "CLOSED", "ENDED"}
HALFTIME = {"HT", "HALFTIME", "HALF TIME"}
LIVE = {
    "LIVE", "IN PLAY", "INPLAY", "IN_PROGRESS", "IN PROGRESS", "1H", "2H",
    "ET", "BT", "P", "Q1", "Q2", "Q3", "Q4", "OT", "P1", "P2", "P3",
    "PT", "IN1", "IN2", "IN3", "IN4", "IN5", "IN6", "IN7", "IN8",
    "IN9", "IN10", "IN11", "IN12",
}
POSTPONED = {"PST", "POST", "POSTPONED", "SUSP", "SUSPENDED", "INT", "INTERRUPTED"}
CANCELLED = {"CANC", "CANCELLED", "CANCELED", "ABD", "ABANDONED", "WO", "AWD"}


class ApiSportsStopped(RuntimeError):
    """Raised when a request budget or provider circuit breaker stops work."""


class ApiSportsQueryError(RuntimeError):
    """Raised for a non-auth API validation error that may allow a scoped retry."""


def product_for_sport(sport):
    value = (sport or "").upper().strip()
    if value.startswith("SOC"):
        return "soccer"
    return SPORT_PRODUCTS.get(value)


def _text(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(c for c in value if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", value))


def _similarity(left, right):
    left, right = _text(left), _text(right)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    lt, rt = set(left.split()), set(right.split())
    token = len(lt & rt) / max(1, len(lt | rt))
    containment = 0.94 if (len(left) >= 4 and len(right) >= 4 and (left in right or right in left)) else 0.0
    left_words, right_words = left.split(), right.split()
    left_compact, right_compact = left.replace(" ", ""), right.replace(" ", "")
    acronyms = {
        "".join(word[0] for word in left_words),
        "".join(word[0] for word in right_words),
        "".join(word[0] for word in left_words[:2]),
        "".join(word[0] for word in right_words[:2]),
    }
    acronym = 1.0 if left_compact in acronyms or right_compact in acronyms else 0.0
    city_prefix = 0.92 if (
        len(left_compact) == 3 and left_words and left_words[0].startswith(left_compact)
        or len(right_compact) == 3 and right_words and right_words[0].startswith(right_compact)
    ) else 0.0
    return max(SequenceMatcher(None, left, right).ratio(), token, containment, acronym, city_prefix)


def _translation_names(name, sport, translations, aliases=None):
    values = {str(name or "")}
    key = ((sport or "").upper(), str(name or "").lower().strip())
    generic = ("", key[1])
    for candidate in (translations or {}).get(key), (translations or {}).get(generic):
        if candidate:
            values.add(str(candidate))
    # load_team_translations is normally bidirectional, but tolerate one-way
    # maps in tests and older deployments.
    for (mapped_sport, raw), translated in (translations or {}).items():
        if mapped_sport in ("", key[0]) and _text(translated) == _text(name):
            values.add(str(raw))
    sport_aliases = (aliases or {}).get(key[0], {})
    for code, names in sport_aliases.items():
        candidates = {str(code), *(str(value) for value in names)}
        if any(_text(name) == _text(candidate) for candidate in candidates):
            values.update(candidates)
    return values


def team_similarity(provider_name, db_name, sport, translations, aliases=None):
    return max(_similarity(provider_name, value) for value in _translation_names(db_name, sport, translations, aliases))


def _parse_datetime(value):
    if not value:
        return None
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value, tz=dt.timezone.utc).astimezone(EASTERN)
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(EASTERN)
    except (TypeError, ValueError, OverflowError):
        return None


def _integer(value):
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number >= 0 and number.is_integer() else None


def _side_total(side):
    if isinstance(side, dict):
        for key in ("total", "points", "score"):
            result = _integer(side.get(key))
            if result is not None:
                return result
        return None
    return _integer(side)


def _status(event, product):
    if product == "soccer":
        container = (event.get("fixture") or {}).get("status")
    elif product == "football":
        container = (event.get("game") or {}).get("status")
    else:
        container = event.get("status")
    if not isinstance(container, dict):
        container = {"short": container}
    short = str(container.get("short") or "").upper().strip()
    long = str(container.get("long") or container.get("type") or "").upper().strip()
    tokens = {short, long}
    if tokens & FINISHED:
        return "finished", True
    if tokens & HALFTIME:
        return "halftime", False
    if tokens & POSTPONED:
        return "postponed", False
    if tokens & CANCELLED:
        return "cancelled", False
    if tokens & LIVE or any(re.fullmatch(r"IN\d+", token) for token in tokens):
        return "inprogress", False
    return "notstarted", False


def _teams(event, product):
    teams = event.get("teams") or {}
    home, away = teams.get("home") or {}, teams.get("away") or {}
    return str(home.get("name") or ""), str(away.get("name") or "")


def _kickoff(event, product):
    if product == "soccer":
        fixture = event.get("fixture") or {}
        return _parse_datetime(fixture.get("date") or fixture.get("timestamp"))
    if product == "football":
        value = (event.get("game") or {}).get("date") or {}
        if isinstance(value, dict):
            value = value.get("timestamp") or value.get("date")
        return _parse_datetime(value)
    return _parse_datetime(event.get("date") or event.get("timestamp"))


def _league(event):
    league = event.get("league") or {}
    if not isinstance(league, dict):
        return None, str(league)
    return league.get("id"), str(league.get("name") or "").strip()


def league_compatible(sport, event):
    sport = (sport or "").upper().strip()
    hints = LEAGUE_HINTS.get(sport)
    if not hints or product_for_sport(sport) == "soccer" and sport in ("SOC", "SOCCER", "WSOC", "FIFA"):
        return True
    _, name = _league(event)
    normalized = _text(name)
    # Strict league names prevent NBA rows from matching NBA W/G League and
    # MLS rows from matching MLS All-Star or MLS Next Pro.
    return any(normalized == _text(hint) for hint in hints if normalized)


def _score_result(event, product, reversed_sides=False):
    status_type, is_final = _status(event, product)
    kickoff = _kickoff(event, product)
    home_score = away_score = home_reg = away_reg = None
    is_overtime = None

    if product == "soccer":
        goals = event.get("goals") or {}
        home_score, away_score = _integer(goals.get("home")), _integer(goals.get("away"))
        detail = event.get("score") or {}
        fulltime = detail.get("fulltime") or {}
        home_reg, away_reg = _integer(fulltime.get("home")), _integer(fulltime.get("away"))
        short = str(((event.get("fixture") or {}).get("status") or {}).get("short") or "").upper()
        is_overtime = short in {"AET", "PEN"}
        if not is_overtime:
            home_reg, away_reg = home_score, away_score
    else:
        scores = event.get("scores") or {}
        home_side, away_side = scores.get("home"), scores.get("away")
        home_score, away_score = _side_total(home_side), _side_total(away_side)
        if isinstance(home_side, dict) and isinstance(away_side, dict):
            overtime_keys = {"over_time", "overtime", "extra_time", "extra_innings", "penalties"}
            h_ot = sum(_integer(home_side.get(k)) or 0 for k in overtime_keys)
            a_ot = sum(_integer(away_side.get(k)) or 0 for k in overtime_keys)
            status_container = ((event.get("game") or {}).get("status")
                                if product == "football" else event.get("status")) or {}
            short = str(status_container.get("short") if isinstance(status_container, dict) else status_container).upper()
            overtime_status = short in {"OT", "AOT", "AP", "AET", "PEN"}
            if home_score is not None and away_score is not None and (h_ot or a_ot):
                home_reg, away_reg = home_score - h_ot, away_score - a_ot
                if home_reg >= 0 and away_reg >= 0:
                    is_overtime = True
                else:
                    home_reg = away_reg = None
            elif home_score is not None and away_score is not None and overtime_status:
                # The status proves overtime, but without an explicit component
                # the regulation score cannot safely be reconstructed.
                is_overtime = True
            elif home_score is not None and away_score is not None:
                is_overtime = False
                home_reg, away_reg = home_score, away_score

    # A scheduled/postponed/cancelled event must never leak placeholder scores.
    if status_type in {"notstarted", "postponed", "cancelled"}:
        home_score = away_score = home_reg = away_reg = None
        is_overtime = None
    if status_type != "notstarted" and status_type not in {"postponed", "cancelled"}:
        if home_score is None or away_score is None:
            return None
    if is_final and (home_score is None or away_score is None):
        return None

    if reversed_sides:
        home_score, away_score = away_score, home_score
        home_reg, away_reg = away_reg, home_reg
    return {
        "source": "API-Sports",
        "status_type": status_type,
        "is_final": is_final,
        "home_score": home_score,
        "away_score": away_score,
        "home_reg_score": home_reg,
        "away_reg_score": away_reg,
        "is_overtime": is_overtime,
        "dt_est": kickoff,
    }


class ApiSportsClient:
    def __init__(self, key=None, session=None, request_budget=30, timeout=10,
                 cache_dir=None, bypass_cache=False, metadata_ttl=7 * 86400,
                 per_product_budget=8):
        self.key = key if key is not None else os.environ.get("API_SPORTS_KEY")
        self.session = session or requests.Session()
        self.remaining = max(0, int(request_budget))
        self.product_remaining = {
            name: max(0, int(per_product_budget)) for name in PRODUCTS
        }
        self.timeout = min(30, max(1, float(timeout)))
        self.cache_dir = Path(cache_dir or os.path.join(
            os.environ.get("XDG_CACHE_HOME", tempfile.gettempdir()), "betsy", "api_sports"
        ))
        self.bypass_cache = bool(bypass_cache)
        self.metadata_ttl = metadata_ttl
        self.disabled = set()
        self.stop_reason = None

    def _cache_path(self, product, path, params):
        raw = json.dumps([product, path, sorted((params or {}).items())], separators=(",", ":"))
        return self.cache_dir / (hashlib.sha256(raw.encode()).hexdigest() + ".json")

    def _cached(self, cache_path):
        if self.bypass_cache:
            return None
        try:
            if time.time() - cache_path.stat().st_mtime <= self.metadata_ttl:
                return json.loads(cache_path.read_text())
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        return None

    @staticmethod
    def _errors(payload):
        errors = payload.get("errors") if isinstance(payload, dict) else None
        if not errors:
            return ""
        if isinstance(errors, dict):
            errors = " ".join(f"{k} {v}" for k, v in errors.items())
        elif isinstance(errors, list):
            errors = " ".join(map(str, errors))
        return str(errors)

    def get(self, product, path, params=None, metadata=False):
        if not self.key:
            self.stop_reason = "API_SPORTS_KEY is missing"
            raise ApiSportsStopped(self.stop_reason)
        if product in self.disabled:
            raise ApiSportsStopped(f"{product} requests stopped for this run")
        if self.remaining <= 0:
            self.stop_reason = "API-Sports request budget exhausted"
            raise ApiSportsStopped(self.stop_reason)
        if self.product_remaining[product] <= 0:
            self.disabled.add(product)
            raise ApiSportsStopped(f"{product} request budget exhausted")
        config = PRODUCTS[product]
        cache_path = self._cache_path(product, path, params)
        if metadata:
            cached = self._cached(cache_path)
            if cached is not None:
                return cached

        self.remaining -= 1
        self.product_remaining[product] -= 1
        try:
            response = self.session.get(
                config.host + path,
                params=params or {},
                headers={"x-apisports-key": self.key},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise ApiSportsStopped(f"{product} request failed: {exc.__class__.__name__}") from exc

        if response.status_code in (401, 403, 429):
            self.disabled.add(product)
            self.stop_reason = f"{product} HTTP {response.status_code}; requests stopped for this run"
            raise ApiSportsStopped(self.stop_reason)
        if response.status_code >= 400:
            raise ApiSportsStopped(f"{product} HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiSportsStopped(f"{product} returned invalid JSON") from exc

        error = self._errors(payload)
        lowered = error.lower()
        if error:
            if any(word in lowered for word in ("quota", "limit", "subscription", "plan", "token", "key", "access")):
                self.disabled.add(product)
                self.stop_reason = f"{product} API error; requests stopped for this run"
                raise ApiSportsStopped(self.stop_reason)
            raise ApiSportsQueryError(error)
        remaining = response.headers.get("x-ratelimit-requests-remaining")
        if remaining is not None:
            try:
                if int(remaining) <= 0:
                    self.disabled.add(product)
            except ValueError:
                pass
        if metadata:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps(payload, separators=(",", ":")))
            except OSError:
                pass
        return payload


class ApiSportsScoreSource:
    """Lazy, per-product batched schedule source for database game rows."""

    def __init__(self, games, translations=None, aliases=None, key=None, session=None,
                 request_budget=30, timeout=10, cache_dir=None, bypass_cache=False):
        self.games = list(games)
        self.translations = translations or {}
        self.aliases = aliases or {}
        self.client = ApiSportsClient(
            key=key, session=session, request_budget=request_budget, timeout=timeout,
            cache_dir=cache_dir, bypass_cache=bypass_cache,
        )
        self.events = {}
        self.loaded = set()
        self.warned = set()

    @property
    def disabled(self):
        return not self.client.key

    def _dates(self, product):
        dates = set()
        for game in self.games:
            sport, when = game[1], game[4]
            if product_for_sport(sport) != product:
                continue
            if isinstance(when, dt.datetime):
                local = when.replace(tzinfo=EASTERN) if when.tzinfo is None else when.astimezone(EASTERN)
                dates.add(local.date())
                if product != "soccer":
                    dates.add(local.astimezone(dt.timezone.utc).date())
            elif isinstance(when, dt.date):
                dates.add(when)
        return sorted(dates)

    def discover_leagues(self, product, sport, season=None):
        hints = LEAGUE_HINTS.get((sport or "").upper(), ())
        results = []
        searches = hints[:2] if PRODUCTS[product].league_search else (None,)
        for hint in searches:
            params = {"search": hint} if hint else {}
            if season:
                params["season"] = season
            payload = self.client.get(product, PRODUCTS[product].league_path, params, metadata=True)
            results.extend(payload.get("response") or [])
        unique = {}
        for item in results:
            league = item.get("league") or item
            identifier = league.get("id")
            if identifier is not None and league_compatible(sport, {"league": league}):
                unique[identifier] = item
        return list(unique.values())

    def search_teams(self, product, name):
        """Cached provider team lookup for diagnostics/manual alias discovery."""
        return (self.client.get(product, PRODUCTS[product].team_path,
                                {"search": name}, metadata=True).get("response") or [])

    def _load(self, product):
        if product in self.loaded:
            return
        self.loaded.add(product)
        collected = {}
        for day in self._dates(product):
            params = {"date": day.isoformat()}
            if product == "soccer":
                params["timezone"] = "America/New_York"
            try:
                payload = self.client.get(product, PRODUCTS[product].schedule_path, params, metadata=False)
            except ApiSportsQueryError as exc:
                message = str(exc).lower()
                if "league" in message or "season" in message:
                    try:
                        scoped = self._load_scoped(product, day)
                    except (ApiSportsStopped, ApiSportsQueryError) as scoped_exc:
                        if product not in self.warned:
                            print(f"   [API-Sports] {scoped_exc}")
                            self.warned.add(product)
                        break
                    for event in scoped:
                        fixture = event.get("fixture") or {}
                        if product == "soccer":
                            identifier = fixture.get("id")
                        elif product == "football":
                            identifier = (event.get("game") or {}).get("id")
                        else:
                            identifier = event.get("id")
                        if identifier is not None:
                            collected[str(identifier)] = event
                    continue
                if product not in self.warned:
                    print(f"   [API-Sports] schedule query rejected: {exc}")
                    self.warned.add(product)
                break
            except ApiSportsStopped as exc:
                if product not in self.warned:
                    print(f"   [API-Sports] {exc}")
                    self.warned.add(product)
                break
            for event in payload.get("response") or []:
                fixture = event.get("fixture") or {}
                if product == "soccer":
                    identifier = fixture.get("id")
                elif product == "football":
                    identifier = (event.get("game") or {}).get("id")
                else:
                    identifier = event.get("id")
                if identifier is None:
                    identifier = json.dumps([_teams(event, product), str(_kickoff(event, product))])
                collected[str(identifier)] = event
        self.events[product] = list(collected.values())

    def _load_scoped(self, product, day):
        """Discover only relevant league IDs/seasons, then retry a rejected date query."""
        sports = sorted({
            str(game[1]).upper().strip() for game in self.games
            if product_for_sport(game[1]) == product and LEAGUE_HINTS.get(str(game[1]).upper().strip())
        })
        scopes = {}
        for sport in sports:
            for item in self.discover_leagues(product, sport):
                league = item.get("league") or item
                league_id = league.get("id")
                if league_id is None:
                    continue
                seasons = item.get("seasons") or []
                season = next((s for s in seasons if s.get("current")), None)
                if season is None:
                    season = next((s for s in seasons if str(s.get("season", s.get("year"))) == str(day.year)), None)
                season_value = (season or {}).get("season", (season or {}).get("year"))
                if season_value is not None:
                    scopes[league_id] = season_value
                if len(scopes) >= 4:
                    break
            if len(scopes) >= 4:
                break

        events = []
        for league_id, season in scopes.items():
            params = {"date": day.isoformat(), "league": league_id, "season": season}
            if product == "soccer":
                params["timezone"] = "America/New_York"
            payload = self.client.get(product, PRODUCTS[product].schedule_path, params, metadata=False)
            events.extend(payload.get("response") or [])
        return events

    def scores(self, sport, home, away, kickoff):
        product = product_for_sport(sport)
        if not product:
            return None
        self._load(product)
        candidates = []
        db_time = kickoff
        if isinstance(db_time, dt.datetime):
            db_time = db_time.replace(tzinfo=EASTERN) if db_time.tzinfo is None else db_time.astimezone(EASTERN)
        else:
            db_time = None

        for event in self.events.get(product, []):
            if not league_compatible(sport, event):
                continue
            provider_home, provider_away = _teams(event, product)
            direct = (
                team_similarity(provider_home, home, sport, self.translations, self.aliases),
                team_similarity(provider_away, away, sport, self.translations, self.aliases),
                False,
            )
            reverse = (
                team_similarity(provider_home, away, sport, self.translations, self.aliases),
                team_similarity(provider_away, home, sport, self.translations, self.aliases),
                True,
            )
            side = direct if sum(direct[:2]) >= sum(reverse[:2]) else reverse
            if min(side[:2]) < 0.70 or sum(side[:2]) < 1.55:
                continue
            event_time = _kickoff(event, product)
            delta = abs((event_time - db_time).total_seconds()) if event_time and db_time else None
            if delta is not None and delta > 18 * 3600:
                continue
            time_score = max(0.0, 1.0 - (delta or 0) / (18 * 3600)) if delta is not None else 0.0
            score = side[0] + side[1] + 0.35 * time_score
            candidates.append((score, delta, side[2], event))

        if not candidates:
            return None
        candidates.sort(key=lambda item: (-item[0], item[1] if item[1] is not None else float("inf")))
        best = candidates[0]
        if len(candidates) > 1:
            second = candidates[1]
            same_score = abs(best[0] - second[0]) < 0.08
            same_kickoff = best[1] == second[1] or best[1] is None or second[1] is None
            if same_score and same_kickoff:
                return None
        return _score_result(best[3], product, reversed_sides=best[2])
