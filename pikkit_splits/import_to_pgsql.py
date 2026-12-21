import csv
import psycopg2
import argparse
import os
import re
import json
import subprocess
import shutil
import time
from thefuzz import fuzz
from dotenv import load_dotenv

# Load env files to find GEMINI_API_KEY
script_dir = os.path.dirname(os.path.realpath(__file__))
parent_dir = os.path.dirname(script_dir)
load_dotenv(os.path.join(parent_dir, '.env.local'))
load_dotenv(os.path.join(parent_dir, '.env'))
load_dotenv(os.path.join(parent_dir, 'env.txt'))
load_dotenv('.env.local')
load_dotenv('.env')

GEMINI_CLIENT = None
if os.environ.get('GEMINI_API_KEY'):
    try:
        from google import genai
        GEMINI_CLIENT = genai.Client(api_key=os.environ.get('GEMINI_API_KEY'))
    except Exception as gem_err:
        print(f"[import_to_pgsql] Gemini client init warning: {gem_err}")

import sys
if parent_dir not in sys.path:
    sys.path.insert(0, parent_dir)
try:
    from archive_unlinked_tennis import find_archived_tennis_candidates, restore_archived_tennis_game
except Exception as _aut_err:
    find_archived_tennis_candidates = None
    restore_archived_tennis_game = None
    print(f"[import_to_pgsql] Tennis archive restore unavailable: {_aut_err}")


def restore_tennis_from_archive(cur, away_raw, home_raw, date_cal, csv_dt=None):
    """
    If a Pikkit tennis event has no sports.data match, look for the same match in the
    sports.tennis archive (+/- 1 day, both names fuzzy >= 80, either orientation). On a match,
    move it back into sports.data so pk_id and splits can be filled in.

    Returns ((id, home_team, away_team, date), is_inverted) or (None, False).
    """
    if not find_archived_tennis_candidates or not restore_archived_tennis_game:
        return None, False
    try:
        candidates = find_archived_tennis_candidates(cur, date_cal, days=1)
    except Exception as exc:
        print(f"Warning: could not query sports.tennis archive: {exc}")
        return None, False

    def sc(a, b):
        a, b = str(a).lower(), str(b).lower()
        return max(fuzz.token_set_ratio(a, b), fuzz.token_sort_ratio(a, b))

    best, best_score, best_inv, best_diff = None, -1, False, None
    for t_id, t_home, t_away, t_date, _dk in candidates:
        s_home_n, s_away_n = sc(home_raw, t_home), sc(away_raw, t_away)
        s_home_i, s_away_i = sc(home_raw, t_away), sc(away_raw, t_home)
        ok_n = s_home_n >= 80 and s_away_n >= 80
        ok_i = s_home_i >= 80 and s_away_i >= 80
        if not (ok_n or ok_i):
            continue
        inv = ok_i and (not ok_n or (s_home_i + s_away_i) > (s_home_n + s_away_n))
        tot = (s_home_i + s_away_i) if inv else (s_home_n + s_away_n)
        diff = abs((t_date - csv_dt).total_seconds()) if (csv_dt and t_date) else 9999999
        if tot > best_score or (tot == best_score and (best_diff is None or diff < best_diff)):
            best, best_score, best_inv, best_diff = t_id, tot, inv, diff

    if best is None:
        return None, False
    restored = restore_archived_tennis_game(cur, best)
    if not restored:
        return None, False
    print(f"🎾 Restored archived tennis game {restored[0]} from sports.tennis to sports.data: {restored[2]} @ {restored[1]}")
    return (restored[0], restored[1], restored[2], restored[3]), best_inv



def gemini_match_game(*args, **kwargs):
    if len(args) == 6:
        _, away_raw, home_raw, db_games, sport, date_str = args
    elif len(args) == 5:
        away_raw, home_raw, db_games, sport, date_str = args
    else:
        away_raw = kwargs.get('away_raw')
        home_raw = kwargs.get('home_raw')
        db_games = kwargs.get('db_games')
        sport = kwargs.get('sport')
        date_str = kwargs.get('date_str')

    if not db_games:
        return None

    # Rank candidate games by relevance to the matchup so top candidates appear in prompt
    def score_cand(g):
        s_norm = fuzz.token_set_ratio(home_raw.lower(), str(g[1]).lower()) + fuzz.token_set_ratio(away_raw.lower(), str(g[2]).lower())
        s_inv = fuzz.token_set_ratio(home_raw.lower(), str(g[2]).lower()) + fuzz.token_set_ratio(away_raw.lower(), str(g[1]).lower())
        return max(s_norm, s_inv)

    ranked_games = sorted(db_games, key=score_cand, reverse=True)
    cand_str = "\n".join([f"ID: {c[0]} | Away: '{c[2]}' | Home: '{c[1]}' | Date: {c[3]}" for c in ranked_games[:40]])
    prompt = (
        f"Match the following {sport} event from Pikkit CSV to candidate game ID in sports.data on {date_str}:\n"
        f"Away Team/Player: '{away_raw}'\n"
        f"Home Team/Player: '{home_raw}'\n\n"
        f"Candidate games in sports.data on this date:\n"
        f"{cand_str}\n\n"
        f"Find the matching game ID where both teams/players match (account for 'Lastname, Firstname' vs 'Firstname Lastname', spelling, accents, abbreviations, or game start times).\n"
        f"Return ONLY valid JSON format: {{\"matched_game_id\": <int or null>}}"
    )

    txt = None
    llm_source = None

    # 1) agy CLI method (gemini-4-hydrogen-low primary, gemini-4-carbon-high 1st backup)
    agy_path = shutil.which("agy") or "/Users/joe/.local/bin/agy"
    if os.path.exists(agy_path):
        for model_args in (
            ["--model=gemini-4-hydrogen-low"],
            ["--model=gemini-4-carbon-high"],
        ):
            try:
                res = subprocess.run(
                    [agy_path, "--print", prompt, *model_args, "--dangerously-skip-permissions"],
                    capture_output=True, text=True, timeout=25
                )
                text = (res.stdout or "").strip()
                if res.returncode == 0 and text:
                    txt = text
                    llm_source = "agy CLI"
                    break
            except Exception as e:
                print(f"   [agy CLI Error] {e}")

    # 2) Gemini 2.5 Flash fallback if agy CLI not available or returns empty
    if not txt:
        api_key = os.environ.get('GEMINI_API_KEY')
        if api_key:
            for attempt in range(3):
                try:
                    from google import genai
                    active_client = genai.Client(api_key=api_key)
                    response = active_client.models.generate_content(
                        model="gemini-2.5-flash",
                        contents=prompt
                    )
                    text = response.text or ""
                    if text:
                        txt = text
                        llm_source = "Gemini API"
                        break
                except Exception as exc:
                    err_str = str(exc)
                    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                        print(f"   [Gemini Match] Rate limited (429). Retrying in 12s (attempt {attempt+1}/3)...")
                        time.sleep(12)
                    else:
                        print(f"   [Gemini Match] Error: {exc}")
                        break

    if txt:
        m = re.search(r'"matched_game_id":\s*(\d+)', txt) or re.search(r'matched_game_id["\']?\s*:\s*(\d+)', txt)
        if m:
            matched_id = int(m.group(1))
            for g in db_games:
                if g[0] == matched_id:
                    print(f"   [{llm_source} Match] Linked '{away_raw} @ {home_raw}' -> DB ID {g[0]} ({g[2]} @ {g[1]})")
                    return (g[0], g[1], g[2], g[3])

    return None


def _normalize_sport_code(sport):
    sp = (sport or '').upper().strip()
    if sp in ('CBB', 'NCAAM', 'NCAAB', 'NCAAW', 'WCBB', 'COLLEGE_BASKETBALL', 'COLLEGE-BASKETBALL', 'COLLEGE BASKETBALL'):
        return 'CBB'
    if sp in ('CFB', 'NCAAF', 'NCAAFB', 'COLLEGE_FOOTBALL', 'COLLEGE-FOOTBALL', 'COLLEGE FOOTBALL'):
        return 'CFB'
    return sp


def load_team_translations_map(conn):
    cur = conn.cursor()
    try:
        cur.execute("SELECT UPPER(sport), raw_name, translated_name FROM sports.team_translations;")
        translations = {}
        for sp, raw_n, trans_n in cur.fetchall():
            norm_sp = _normalize_sport_code(sp)
            r_low = raw_n.lower().strip()
            t_str = trans_n.strip()
            t_low = t_str.lower()
            translations[(sp, r_low)] = t_str
            translations[(norm_sp, r_low)] = t_str
            translations[('', r_low)] = t_str
            if (sp, t_low) not in translations:
                translations[(sp, t_low)] = raw_n.strip()
            if (norm_sp, t_low) not in translations:
                translations[(norm_sp, t_low)] = raw_n.strip()
            if ('', t_low) not in translations:
                translations[('', t_low)] = raw_n.strip()
            if norm_sp in ('CBB', 'CFB'):
                for c_sp in ('CBB', 'NCAAM', 'NCAAB', 'CFB', 'NCAAF', 'NCAAFB'):
                    translations.setdefault((c_sp, r_low), t_str)
                    translations.setdefault((c_sp, t_low), raw_n.strip())
        return translations
    except Exception as e:
        print(f"[load_team_translations_map] Warning: {e}")
        return {}
    finally:
        cur.close()


def is_safe_translation(raw, target, opponent=None):
    if not raw or not target:
        return False
    r = raw.strip().lower()
    t = target.strip().lower()
    if r == t:
        return False  # exact match, no translation needed
    if opponent and fuzz.token_set_ratio(r, opponent.strip().lower()) >= 60:
        return False  # raw name matches opponent! Never cross-translate!
    sim = fuzz.token_set_ratio(r, t)
    if sim < 60:
        return False  # not similar enough
    return True


def save_team_translation(conn, sport, raw_name, translated_name, source='agy', opponent_name=None):
    if not is_safe_translation(raw_name, translated_name, opponent_name):
        return
    raw_clean = raw_name.strip()
    if raw_clean in ('-', '+', '+1.5', '-1.5') or re.match(r'^[0-9.+-]+$', raw_clean):
        return
    sp_upper = _normalize_sport_code(sport)
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO sports.team_translations (sport, raw_name, translated_name, source, modified_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT (sport, raw_name)
            DO UPDATE SET translated_name = EXCLUDED.translated_name, source = EXCLUDED.source, modified_at = NOW();
        """, (sp_upper, raw_clean, translated_name.strip(), source))
        print(f"   💾 [Memory] Saved translation: [{sp_upper}] '{raw_name}' -> '{translated_name}' (source: {source})")
    except Exception as e:
        print(f"   ⚠️ Warning saving translation ({raw_name} -> {translated_name}): {e}")
    finally:
        cur.close()


REQUIRED_COLUMNS = {
    'date', 'home_team', 'road_team', 'home_points', 'road_points',
    'spread', 'total_line', 'total_wagered', 'num_picks',
    'home_bet_pct', 'home_handle_pct',
    'home_spread_bet_pct', 'home_spread_handle_pct',
    'over_total_handle', 'over_total_bet_pct', 'over_total_handle_pct',
}

TEAM_MAPPINGS = {
    "MLB": {
        "BAL": ["baltimore", "orioles", "bal"],
        "TAM": ["tampa", "rays", "tb", "tam"],
        "PIT": ["pittsburgh", "pirates", "pit"],
        "SFO": ["san francisco", "giants", "sf", "sfo"],
        "WAS": ["washington", "nationals", "was"],
        "ATL": ["atlanta", "braves", "atl"],
        "PHI": ["philadelphia", "phillies", "phi"],
        "KAN": ["kansas", "royals", "kc", "kan"],
        "DET": ["detroit", "tigers", "det"],
        "BOS": ["boston", "red sox", "bos"],
        "MIL": ["milwaukee", "brewers", "mil"],
        "MIA": ["miami", "marlins", "mia"],
        "CIN": ["cincinnati", "reds", "cin"],
        "MIN": ["minnesota", "twins", "min"],
        "STL": ["st. louis", "st louis", "cardinals", "stl"],
        "HOU": ["houston", "astros", "hou"],
        "LAD": ["los angeles dodgers", "dodgers", "la dodgers", "lad"],
        "COL": ["colorado", "rockies", "col"],
        "CUB": ["chicago cubs", "cubs", "cub", "chc"],
        "CHC": ["chicago cubs", "cubs", "cub", "chc"],
        "NYM": ["new york mets", "mets", "nym"],
        "NYY": ["new york yankees", "yankees", "nyy", "ny yankees"],
        "TOR": ["toronto", "blue jays", "tor"],
        "ARI": ["arizona", "diamondbacks", "ari"],
        "CWS": ["chicago white sox", "white sox", "cws", "chw"],
        "OAK": ["oakland", "athletics", "oak", "as"],
        "SDG": ["san diego", "padres", "sdg", "sd"],
        "LAA": ["los angeles angels", "angels", "la angels", "laa"],
        "TEX": ["texas", "rangers", "tex"],
        "SEA": ["seattle", "mariners", "sea"],
        "CLE": ["cleveland", "guardians", "cle"]
    },
    "NBA": {
        "NYK": ["new york knicks", "knicks", "ny knicks", "nyk"],
        "CLE": ["cleveland", "cavaliers", "cavs", "cle"],
        "BOS": ["boston", "celtics", "bos"],
        "PHI": ["philadelphia", "76ers", "sixers", "phi"],
        "MIA": ["miami", "heat", "mia"],
        "MIL": ["milwaukee", "bucks", "mil"],
        "LAL": ["los angeles lakers", "lakers", "la lakers", "lal"],
        "LAC": ["los angeles clippers", "clippers", "la clippers", "lac"],
        "GSW": ["golden state", "warriors", "gsw", "gs"],
        "PHX": ["phoenix", "suns", "phx"],
        "SAC": ["sacramento", "kings", "sac"],
        "DEN": ["denver", "nuggets", "den"],
        "MIN": ["minnesota", "timberwolves", "t-wolves", "min"],
        "OKC": ["oklahoma", "thunder", "okc"],
        "POR": ["portland", "trail blazers", "blazers", "por"],
        "UTA": ["utah", "jazz", "uta"],
        "DAL": ["dallas", "mavericks", "mavs", "dal"],
        "MEM": ["memphis", "grizzlies", "mem"],
        "NOP": ["new orleans", "pelicans", "nop"],
        "HOU": ["houston", "rockets", "hou"],
        "SAS": ["san antonio", "spurs", "sas"],
        "CHI": ["chicago", "bulls", "chi"],
        "DET": ["detroit", "pistons", "det"],
        "IND": ["indiana", "pacers", "ind"],
        "TOR": ["toronto", "raptors", "tor"],
        "ATL": ["atlanta", "hawks", "atl"],
        "CHA": ["charlotte", "hornets", "cha"],
        "ORL": ["orlando", "magic", "orl"],
        "WAS": ["wizards", "washington", "was"],
        "BKN": ["brooklyn", "nets", "bkn"]
    },
    "NHL": {
        "BOS": ["boston", "bruins", "bos"],
        "BUF": ["buffalo", "sabres", "buf"],
        "DET": ["detroit", "red wings", "redwings", "det"],
        "FLA": ["florida", "panthers", "fla"],
        "MTL": ["montreal", "canadiens", "habs", "mtl"],
        "OTT": ["ottawa", "senators", "sens", "ott"],
        "TAM": ["tampa", "lightning", "tb", "tam"],
        "TOR": ["toronto", "maple leafs", "leafs", "tor"],
        "CAR": ["carolina", "hurricanes", "canes", "car"],
        "CBJ": ["columbus", "blue jackets", "jackets", "cbj"],
        "NJD": ["new jersey", "devils", "njd", "nj"],
        "NYI": ["new york islanders", "islanders", "nyi"],
        "NYR": ["new york rangers", "rangers", "nyr"],
        "PHI": ["philadelphia", "flyers", "phi"],
        "PIT": ["pittsburgh", "penguins", "pens", "pit"],
        "WAS": ["washington", "capitals", "caps", "was"],
        "CHI": ["chicago", "blackhawks", "hawks", "chi"],
        "COL": ["colorado", "avalanche", "avs", "col"],
        "DAL": ["dallas", "stars", "dal"],
        "MIN": ["minnesota", "wild", "min"],
        "NSH": ["nashville", "predators", "preds", "nsh"],
        "STL": ["st. louis", "st louis", "blues", "stl"],
        "WPG": ["winnipeg", "jets", "wpg"],
        "ANA": ["anaheim", "ducks", "ana"],
        "CGY": ["calgary", "flames", "cgy"],
        "EDM": ["edmonton", "oilers", "edm"],
        "LAK": ["los angeles kings", "kings", "la kings", "lak", "la"],
        "SJS": ["san jose", "sharks", "sjs"],
        "SEA": ["seattle", "kraken", "sea"],
        "VAN": ["vancouver", "canucks", "van"],
        "VEG": ["vegas", "golden knights", "knights", "veg", "vgk"],
        "ARI": ["arizona", "coyotes", "ari"]
    },
    "NFL": {
        "ARI": ["arizona", "cardinals", "ari"],
        "ATL": ["atlanta", "falcons", "atl"],
        "BAL": ["baltimore", "ravens", "bal"],
        "BUF": ["buffalo", "bills", "buf"],
        "CAR": ["carolina", "panthers", "car"],
        "CHI": ["chicago", "bears", "chi"],
        "CIN": ["cincinnati", "bengals", "cin"],
        "CLE": ["cleveland", "browns", "cle"],
        "DAL": ["dallas", "cowboys", "dal"],
        "DEN": ["denver", "broncos", "den"],
        "DET": ["detroit", "lions", "det"],
        "GB": ["green bay", "packers", "gb"],
        "HOU": ["houston", "texans", "hou"],
        "IND": ["indiana", "colts", "ind"],
        "JAC": ["jacksonville", "jaguars", "jax", "jac"],
        "KC": ["kansas", "chiefs", "kc"],
        "LV": ["vegas", "raiders", "lv"],
        "LAC": ["chargers", "lac"],
        "LAR": ["rams", "lar", "la"],
        "MIA": ["miami", "dolphins", "mia"],
        "MIN": ["minnesota", "vikings", "min"],
        "NE": ["england", "patriots", "ne"],
        "NO": ["orleans", "saints", "no"],
        "NYG": ["giants", "nyg"],
        "NYJ": ["jets", "nyj"],
        "PHI": ["philadelphia", "eagles", "phi"],
        "PIT": ["pittsburgh", "steelers", "pit"],
        "SF": ["francisco", "49ers", "sf"],
        "SEA": ["seattle", "seahawks", "sea"],
        "TB": ["tampa", "buccaneers", "tb"],
        "TEN": ["tennessee", "titans", "ten"],
        "WAS": ["washington", "commanders", "was"]
    },
    "MLS": {
        "NYCFC": ["new york city fc", "new york city", "nycfc", "nyc fc", "nyc"],
        "PHI": ["philadelphia union", "union", "phi union", "philadelphia", "phi"],
        "LAFC": ["los angeles fc", "lafc", "la fc"],
        "LAG": ["la galaxy", "los angeles galaxy", "galaxy", "lag"],
        "RBNY": ["new york red bulls", "red bulls", "rbny", "ny red bulls", "new york rb"],
        "NER": ["new england revolution", "revolution", "new england", "revs", "ne revolution"],
        "SKC": ["sporting kansas city", "sporting kc", "skc", "sporting"],
        "DCU": ["d.c. united", "dc united", "dc", "dcu"],
        "MTL": ["cf montreal", "montreal", "montreal impact", "mtl"],
        "SJE": ["san jose earthquakes", "earthquakes", "sj earthquakes", "sje", "sj"],
        "SEA": ["seattle sounders", "sounders", "sea sounders", "seattle"],
        "POR": ["portland timbers", "timbers", "por timbers", "portland"],
        "CLB": ["columbus crew", "crew", "columbus"],
        "CIN": ["fc cincinnati", "cincinnati", "fcc"],
        "ATL": ["atlanta united", "atlanta utd", "atlanta", "atl"],
        "MIA": ["inter miami", "inter miami cf", "miami"],
        "ORL": ["orlando city", "orlando city sc", "orlando"],
        "NSH": ["nashville sc", "nashville"],
        "TOR": ["toronto fc", "toronto", "tfc"],
        "CHI": ["chicago fire", "chicago fire fc", "chicago"],
        "MIN": ["minnesota united", "minnesota utd", "minnesota", "mnufc"],
        "HOU": ["houston dynamo", "houston dynamo fc", "houston"],
        "DAL": ["fc dallas", "dallas", "fcd"],
        "ATX": ["austin fc", "austin", "atx"],
        "COL": ["colorado rapids", "rapids", "colorado"],
        "RSL": ["real salt lake", "salt lake", "rsl"],
        "VAN": ["vancouver whitecaps", "whitecaps", "vancouver"],
        "STL": ["st. louis city sc", "st louis city", "st louis", "stl city", "stl"],
        "SD": ["san diego fc", "san diego", "sdfc"]
    }
}
TEAM_MAPPINGS["XFB"] = TEAM_MAPPINGS["NFL"]
TEAM_MAPPINGS["UFL"] = TEAM_MAPPINGS["NFL"]
TEAM_MAPPINGS["SOC"] = TEAM_MAPPINGS["MLS"]
TEAM_MAPPINGS["SOCCER"] = TEAM_MAPPINGS["MLS"]
TEAM_MAPPINGS["WSOC"] = TEAM_MAPPINGS["MLS"]

def _build_cfb_team_mappings():
    try:
        from cfb_team_map import CFB_CUSTOM_MAP
    except ImportError:
        try:
            import sys
            from pathlib import Path
            repo_root = Path(__file__).resolve().parent.parent
            if str(repo_root) not in sys.path:
                sys.path.insert(0, str(repo_root))
            from cfb_team_map import CFB_CUSTOM_MAP
        except Exception:
            return {}

    mapping = {}
    for code, aliases in CFB_CUSTOM_MAP.items():
        all_aliases = set([code.lower()] + [a.lower().strip() for a in aliases])
        for a1 in list(all_aliases):
            for a2 in list(all_aliases):
                if a1 != a2 and len(a1) >= 3 and len(a2) >= 3 and not (' ' in a1 and ' ' in a2):
                    all_aliases.add(f"{a1} {a2}")
        alias_list = sorted(list(all_aliases))
        for a in all_aliases:
            mapping[a.upper()] = alias_list
            clean_k = re.sub(r'[^A-Z0-9]', '', a.upper())
            if clean_k:
                mapping[clean_k] = alias_list
    return mapping

CFB_TEAM_MAPPINGS = _build_cfb_team_mappings()
TEAM_MAPPINGS["CFB"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["NCAAF"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["NCAAFB"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["NCA"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["COLLEGE FOOTBALL"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["CBB"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["NCAAM"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["NCAAB"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["NCAAW"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["WCBB"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["COLLEGE BASKETBALL"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["COLLEGE_BASKETBALL"] = CFB_TEAM_MAPPINGS
TEAM_MAPPINGS["COLLEGE-BASKETBALL"] = CFB_TEAM_MAPPINGS


def match_team(raw_name, candidate_teams, sport, translations=None):
    if not raw_name or not candidate_teams:
        return raw_name

    # Invert "Lastname, Firstname" -> "Firstname Lastname" for Tennis/individual sports
    if "," in raw_name:
        parts = [p.strip() for p in raw_name.split(",", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            raw_name = f"{parts[1]} {parts[0]}"

    raw_name_lower = raw_name.lower().strip()
    sp_u = _normalize_sport_code(sport)

    # 0. Check team translations mapping
    if translations:
        trans_name = translations.get((sp_u, raw_name_lower), translations.get(('', raw_name_lower)))
        if trans_name:
            for cand in candidate_teams:
                if cand.lower().strip() == trans_name.lower().strip():
                    return cand
            for cand in candidate_teams:
                if fuzz.token_set_ratio(trans_name.lower().strip(), cand.lower().strip()) >= 80:
                    return cand
        for cand in candidate_teams:
            cand_trans = translations.get((sp_u, cand.lower().strip()), translations.get(('', cand.lower().strip())))
            if cand_trans and cand_trans.lower().strip() == raw_name_lower:
                return cand
            if cand_trans and trans_name and cand_trans.lower().strip() == trans_name.lower().strip():
                return cand

    # 1. If the sport is defined in TEAM_MAPPINGS, match using aliases
    sport_mapping = TEAM_MAPPINGS.get(sport.upper())
    if sport_mapping:
        best_code = None
        best_score = -1
        for code in candidate_teams:
            c_upper = code.upper().strip()
            c_clean = re.sub(r'[^A-Z0-9]', '', c_upper)
            aliases = sport_mapping.get(c_upper) or sport_mapping.get(c_clean) or [code.lower()]
            for alias in aliases:
                score = fuzz.token_set_ratio(raw_name_lower, alias)
                if score > best_score:
                    best_score = score
                    best_code = code
        if best_score >= 70:
            return best_code

    # 2. Acronym matching (e.g. "NYCFC" <-> "New York City FC", "LAFC" <-> "Los Angeles FC")
    clean_words = re.findall(r'[a-zA-Z0-9]+', raw_name)
    raw_clean = re.sub(r'[^a-zA-Z0-9]', '', raw_name).upper()
    raw_acronym = "".join(w[0] for w in clean_words).upper() if clean_words else ""
    for cand in candidate_teams:
        cand_words = re.findall(r'[a-zA-Z0-9]+', cand)
        cand_acronym = "".join(w[0] for w in cand_words).upper() if cand_words else ""
        cand_clean = re.sub(r'[^a-zA-Z0-9]', '', cand).upper()
        if len(raw_clean) >= 3 and raw_clean == cand_acronym:
            return cand
        if len(cand_clean) >= 3 and cand_clean == raw_acronym:
            return cand

    # 3. Direct composite fuzzy matching fallback (token_set_ratio primary, token_sort_ratio tie-breaker)
    best_cand = None
    best_score = -1
    for cand in candidate_teams:
        score = fuzz.token_set_ratio(raw_name_lower, cand.lower().strip()) * 1000 + fuzz.token_sort_ratio(raw_name_lower, cand.lower().strip())
        if score > best_score:
            best_score = score
            best_cand = cand
    if best_score >= 70000:
        return best_cand

    return raw_name

def parse_perc(val, factor=1):
    if val is None or val == "":
        return 0
    try:
        v = float(val)
        if 0.0 < v < 1.0:
            return int(round(v * 100))
        if "." in str(val) and 0.0 < v <= 1.0:
            return int(round(v * 100))
        return int(round(v))
    except:
        return 0


def parse_lm_pct(val):
    """Pikkit line movement fraction from the CSV (0.125 / -0.11) -> signed percent, 1 decimal (12.5 / -11.0)."""
    if val is None or val == "":
        return None
    try:
        return round(float(val) * 100.0, 1)
    except (TypeError, ValueError):
        return None


def select_csv_file(sport):
    sport_clean = sport.lower()
    if sport_clean in ("ten", "tennis"):
        names = ["tennis.csv", "pikkit_tennis.csv", "ten.csv", "pikkit_ten.csv"]
    else:
        names = [f"pikkit_{sport_clean}.csv", f"{sport_clean}.csv"]

    script_dir = os.path.dirname(os.path.realpath(__file__))
    candidates = []
    for name in names:
        candidates.append(name)
        candidates.append(os.path.join(script_dir, name))

    existing = [path for path in candidates if os.path.exists(path)]
    if not existing:
        return f"pikkit_{sport_clean}.csv"
    return max(existing, key=os.path.getmtime)

def main():
    parser = argparse.ArgumentParser(description="Import Pikkit CSV to PostgreSQL")
    parser.add_argument("--sport", required=True, help="Sport abbreviation (e.g. mlb, nba, nhl)")
    args = parser.parse_args()
    try:
        dsn = (
            os.environ.get("SPORTS_DB_DSN")
            or os.environ.get("DATABASE_URL")
            or "dbname='sports' user='postgres' host='localhost' port='5432'"
        )
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        cur = conn.cursor()
    except Exception as e:
        print("I am unable to connect to the database:", e)
        return 1

    csv_file = select_csv_file(args.sport)
    print(f"Importing Pikkit splits from {csv_file}")
    
    translations = load_team_translations_map(conn)
    processed = 0
    updated = 0

    try:
        with open(csv_file, 'r') as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if not header:
                print("Empty CSV file")
                return 1
            
            # Strip whitespace and build a name->index map from the header row
            header = [h.strip() for h in header]
            col = {name: idx for idx, name in enumerate(header)}
            print(f"CSV columns: {header}")
            missing_columns = sorted(REQUIRED_COLUMNS - set(col))
            if missing_columns:
                print(f"Invalid CSV header; missing columns: {', '.join(missing_columns)}")
                return 1

            # Normalise the moneyline header (some files use different names)
            ml_key = 'moneyline_home_line' if 'moneyline_home_line' in col else 'home_moneyline_close'
            
            # Detect percentage factor (float vs integer) from the first data row
            pct_fields = ['home_bet_pct', 'home_handle_pct',
                          'home_spread_bet_pct', 'home_spread_handle_pct',
                          'over_total_bet_pct', 'over_total_handle_pct']
            factor = 1
            first_row = next(reader, None)
            if first_row:
                for fname in pct_fields:
                    if fname in col:
                        try:
                            pct_val = float(first_row[col[fname]])
                            if 0.0 < pct_val < 1.0:
                                factor = 100
                                break
                        except:
                            pass
                rows = [first_row] + list(reader)
            else:
                rows = []
            
            for row in rows:
                if not row or len(row) < len(header):
                    continue
                
                event_id = row[col['event_id']] if 'event_id' in col else None
                date = row[col['date']]
                home_team_raw = row[col['home_team']]
                away_team_raw = row[col['road_team']]
                
                def parse_line_val(v):
                    if v is None or str(v).strip() in ("", "None", "null"):
                        return None
                    try:
                        return float(v)
                    except (ValueError, TypeError):
                        return None

                close_spread_pk = parse_line_val(row[col['spread']])
                close_total_pk = parse_line_val(row[col['total_line']])
                close_ml_pk = parse_line_val(row[col[ml_key]]) if ml_key in col else None

                if close_total_pk == 0.0:
                    close_total_pk = None
                if close_ml_pk == 0.0:
                    close_ml_pk = None
                if close_spread_pk == 0.0 and close_total_pk is None and close_ml_pk is None:
                    close_spread_pk = None

                home_team_points = None
                away_team_points = None
                cover = None
                cover_t = None
                raw_home_pts = row[col['home_points']].strip() if 'home_points' in col and col['home_points'] < len(row) else ""
                raw_away_pts = row[col['road_points']].strip() if 'road_points' in col and col['road_points'] < len(row) else ""
                try:
                    if raw_home_pts != "" and raw_away_pts != "":
                        home_team_points = int(raw_home_pts)
                        away_team_points = int(raw_away_pts)
                        diff_pts = home_team_points - away_team_points
                        total_pts = home_team_points + away_team_points
                        if close_total_pk is not None:
                            cover_t = total_pts - close_total_pk
                        if close_spread_pk is not None:
                            cover = diff_pts - close_spread_pk
                except (ValueError, TypeError):
                    pass

                raw_is_final = row[col['is_final']].strip().lower() if 'is_final' in col and col['is_final'] < len(row) else ""
                is_final_bool = raw_is_final in ("true", "1", "t", "yes", "closed", "final", "finished", "completed")
                home_reg_score = home_team_points
                away_reg_score = away_team_points
                
                # Extract % fields (multiplying by factor to store as int, matching DK style)
                tickets_pk_ml = parse_perc(row[col['home_bet_pct']], factor)
                cash_pk_ml = parse_perc(row[col['home_handle_pct']], factor)
                
                tickets_pk = parse_perc(row[col['home_spread_bet_pct']], factor)
                cash_pk = parse_perc(row[col['home_spread_handle_pct']], factor)
                
                tickets_pk_t = parse_perc(row[col['over_total_bet_pct']], factor)
                cash_pk_t = parse_perc(row[col['over_total_handle_pct']], factor)
                over_total_handle =row[col['over_total_handle']]
                
                try:
                    total_wagered_pk = float(row[col['total_wagered']])
                except ValueError:
                    total_wagered_pk = 0.0

                try:
                    num_bets_pk = int(row[col['num_picks']])
                except ValueError:
                    num_bets_pk = 0

                try:
                    lm_total_change_pk = parse_lm_pct(row[col['lm_total_change']])
                except (ValueError, IndexError, KeyError):
                    lm_total_change_pk = None

                try:
                    lm_spread_change_pk = parse_lm_pct(row[col['lm_spread_change']])
                except (ValueError, IndexError, KeyError):
                    lm_spread_change_pk = None

                try:
                    lm_ml_change_pk = parse_lm_pct(row[col['lm_ml_change']])
                except (ValueError, IndexError, KeyError):
                    lm_ml_change_pk = None
                
                # Fetch all active candidate games from DB on this calendar date for this sport
                sport_upper = args.sport.upper()
                is_tennis = sport_upper in ("TEN", "TENNIS")
                date_cal = date[:10] if len(date) >= 10 else date

                if sport_upper in ("MLS", "UCL", "SOC", "SOCCER", "EPL", "WC"):
                    dk_pattern = f"%{sport_upper}%"
                    cur.execute("""
                        SELECT id, home_team, away_team, date, pk_id
                        FROM sports.data
                        WHERE date::date = %s::date
                          AND (left(sport,3) = 'SOC' OR dk_id ILIKE %s)
                          AND dk_id IS NOT NULL AND dk_id <> ''
                    """, (date_cal, dk_pattern))
                elif sport_upper in ("NFL", "XFB", "UFL"):
                    cur.execute("""
                        SELECT id, home_team, away_team, date, pk_id
                        FROM sports.data
                        WHERE date::date = %s::date
                          AND left(sport,3) IN ('NFL', 'XFB', 'UFL')
                          AND dk_id IS NOT NULL AND dk_id <> ''
                    """, (date_cal,))
                elif is_tennis:
                    cur.execute("""
                        SELECT id, home_team, away_team, date, pk_id
                        FROM sports.data
                        WHERE date::date = %s::date AND left(sport,3) = 'TEN'
                          AND dk_id IS NOT NULL AND dk_id <> ''
                    """, (date_cal,))
                elif sport_upper in ("CFB", "NCAAF", "NCAAFB", "COLLEGE_FOOTBALL", "COLLEGE-FOOTBALL"):
                    cur.execute("""
                        SELECT id, home_team, away_team, date, pk_id
                        FROM sports.data
                        WHERE date::date = %s::date AND left(sport,3) = 'CFB'
                        ORDER BY CASE WHEN dk_id IS NOT NULL AND dk_id <> '' THEN 0 ELSE 1 END, id DESC
                    """, (date_cal,))
                elif sport_upper in ("CBB", "NCAAB", "NCAAM", "NCAAW", "COLLEGE_BASKETBALL"):
                    cur.execute("""
                        SELECT id, home_team, away_team, date, pk_id
                        FROM sports.data
                        WHERE date::date = %s::date AND left(sport,3) = 'CBB'
                        ORDER BY CASE WHEN dk_id IS NOT NULL AND dk_id <> '' THEN 0 ELSE 1 END, id DESC
                    """, (date_cal,))
                else:
                    sport_key = sport_upper[:3]
                    cur.execute("""
                        SELECT id, home_team, away_team, date, pk_id
                        FROM sports.data
                        WHERE date::date = %s::date AND left(sport,3) = %s
                          AND dk_id IS NOT NULL AND dk_id <> ''
                    """, (date_cal, sport_key))
                db_games = cur.fetchall()
                
                from datetime import datetime
                csv_dt = None
                csv_has_time = False
                try:
                    csv_dt = datetime.strptime(date, "%Y-%m-%d %H:%M:%S")
                    csv_has_time = True
                except ValueError:
                    try:
                        csv_dt = datetime.strptime(date, "%Y-%m-%d")
                    except ValueError:
                        pass

                matched_game = None
                is_inverted = False

                # 1. Fast match: check if game was already linked via stored pk_id
                if event_id:
                    for g in db_games:
                        if len(g) >= 5 and g[4] and str(g[4]).strip() == str(event_id).strip():
                            matched_game = (g[0], g[1], g[2], g[3])
                            break
                    if not matched_game:
                        if is_tennis:
                            cur.execute(
                                "SELECT id, home_team, away_team, date FROM sports.data WHERE pk_id = %s AND date::date BETWEEN %s::date - 1 AND %s::date + 1 LIMIT 1",
                                (str(event_id).strip(), date_cal, date_cal)
                            )
                        else:
                            cur.execute(
                                "SELECT id, home_team, away_team, date FROM sports.data WHERE pk_id = %s AND date::date = %s::date LIMIT 1",
                                (str(event_id).strip(), date_cal)
                            )
                        row_pk = cur.fetchone()
                        if row_pk:
                            matched_game = (row_pk[0], row_pk[1], row_pk[2], row_pk[3])

                    if matched_game:
                        db_id, db_home, db_away, db_date = matched_game[:4]
                        s_norm = fuzz.token_set_ratio(home_team_raw.lower(), str(db_home).lower()) + fuzz.token_set_ratio(away_team_raw.lower(), str(db_away).lower())
                        s_inv = fuzz.token_set_ratio(home_team_raw.lower(), str(db_away).lower()) + fuzz.token_set_ratio(away_team_raw.lower(), str(db_home).lower())
                        is_inverted = (s_inv > s_norm)

                # 2. If not matched by pk_id, resolve names using sports.team_translations and candidate match
                if matched_game is None:
                    home_resolved = translations.get((sport_upper, home_team_raw.lower().strip()), translations.get(('', home_team_raw.lower().strip()), home_team_raw))
                    away_resolved = translations.get((sport_upper, away_team_raw.lower().strip()), translations.get(('', away_team_raw.lower().strip()), away_team_raw))

                    candidate_teams = list({
                        team
                        for game in db_games
                        for team in game[1:3]
                        if team
                    })
                    
                    # Fuzzy match names against candidate teams
                    home_match = match_team(home_resolved, candidate_teams, args.sport)
                    away_match = match_team(away_resolved, candidate_teams, args.sport)
                    
                    min_diff = None
                    for db_id, db_home, db_away, db_date, *rest in db_games:
                        matched = False
                        inv = False
                        if db_home == home_match and db_away == away_match:
                            matched = True
                            inv = False
                        elif db_home == away_match and db_away == home_match:
                            matched = True
                            inv = True

                        if matched:
                            diff = 9999999
                            if csv_dt and db_date:
                                db_dt_naive = db_date.replace(tzinfo=None) if db_date.tzinfo else db_date
                                diff = abs((db_dt_naive - csv_dt).total_seconds())
                            if min_diff is None or diff < min_diff:
                                min_diff = diff
                                matched_game = (db_id, db_home, db_away, db_date)
                                is_inverted = inv

                    # 3. Direct game-level scoring fallback
                    if matched_game is None and db_games:
                        best_cand_game = None
                        best_cand_score = -1
                        best_cand_inv = False
                        min_cand_diff = None
                        for db_id, db_home, db_away, db_date, *rest in db_games:
                            s_home_n = max(fuzz.token_set_ratio(home_resolved.lower(), str(db_home).lower()), fuzz.token_sort_ratio(home_resolved.lower(), str(db_home).lower()))
                            s_away_n = max(fuzz.token_set_ratio(away_resolved.lower(), str(db_away).lower()), fuzz.token_sort_ratio(away_resolved.lower(), str(db_away).lower()))
                            tot_n = s_home_n + s_away_n

                            s_home_i = max(fuzz.token_set_ratio(home_resolved.lower(), str(db_away).lower()), fuzz.token_sort_ratio(home_resolved.lower(), str(db_away).lower()))
                            s_away_i = max(fuzz.token_set_ratio(away_resolved.lower(), str(db_home).lower()), fuzz.token_sort_ratio(away_resolved.lower(), str(db_home).lower()))
                            tot_i = s_home_i + s_away_i

                            if (s_home_n >= 70 and s_away_n >= 70) or (s_home_i >= 70 and s_away_i >= 70):
                                inv = tot_i > tot_n
                                tot = tot_i if inv else tot_n
                                diff = 9999999
                                if csv_dt and db_date:
                                    db_dt_naive = db_date.replace(tzinfo=None) if db_date.tzinfo else db_date
                                    diff = abs((db_dt_naive - csv_dt).total_seconds())
                                if tot > best_cand_score or (tot == best_cand_score and (min_cand_diff is None or diff < min_cand_diff)):
                                    best_cand_score = tot
                                    min_cand_diff = diff
                                    best_cand_game = (db_id, db_home, db_away, db_date)
                                    best_cand_inv = inv
                        if best_cand_game:
                            matched_game = best_cand_game
                            is_inverted = best_cand_inv

                    # 4. Tennis: pull a matching game back out of the sports.tennis archive
                    if matched_game is None and is_tennis:
                        matched_game, is_inverted = restore_tennis_from_archive(
                            cur, away_team_raw, home_team_raw, date_cal, csv_dt=csv_dt
                        )

                    # 5. LLM fallback using agy CLI / Gemini
                    if matched_game is None and db_games:
                        matched_game = gemini_match_game(away_team_raw, home_team_raw, db_games, args.sport, date)
                        if matched_game:
                            db_id, db_home, db_away, db_date = matched_game[:4]
                            s_norm = (fuzz.token_set_ratio(home_team_raw.lower(), str(db_home).lower()) +
                                      fuzz.token_set_ratio(away_team_raw.lower(), str(db_away).lower()))
                            s_inv = (fuzz.token_set_ratio(home_team_raw.lower(), str(db_away).lower()) +
                                     fuzz.token_set_ratio(away_team_raw.lower(), str(db_home).lower()))
                            is_inverted = (s_inv > s_norm)

                            target_home = db_away if is_inverted else db_home
                            target_away = db_home if is_inverted else db_away
                            opp_home = db_home if is_inverted else db_away
                            opp_away = db_away if is_inverted else db_home

                            if is_safe_translation(home_team_raw, target_home, opp_home):
                                save_team_translation(conn, args.sport, home_team_raw, target_home, source="agy", opponent_name=opp_home)
                                translations[(sport_upper, home_team_raw.lower().strip())] = target_home

                            if is_safe_translation(away_team_raw, target_away, opp_away):
                                save_team_translation(conn, args.sport, away_team_raw, target_away, source="agy", opponent_name=opp_away)
                                translations[(sport_upper, away_team_raw.lower().strip())] = target_away

                processed += 1

                if matched_game:
                    db_id, db_home, db_away, db_date = matched_game[:4]

                    # Account for inverted home/away orientation
                    row_tickets_pk = tickets_pk
                    row_cash_pk = cash_pk
                    row_tickets_pk_ml = tickets_pk_ml
                    row_cash_pk_ml = cash_pk_ml
                    row_close_spread_pk = close_spread_pk
                    row_close_ml_pk = close_ml_pk
                    row_lm_spread_change_pk = lm_spread_change_pk
                    row_lm_ml_change_pk = lm_ml_change_pk
                    row_home_team_points = home_team_points
                    row_away_team_points = away_team_points
                    row_home_reg_score = home_reg_score
                    row_away_reg_score = away_reg_score
                    row_cover = cover

                    if is_inverted:
                        if row_tickets_pk is not None:
                            row_tickets_pk = 100 - row_tickets_pk
                        if row_cash_pk is not None:
                            row_cash_pk = 100 - row_cash_pk
                        if row_tickets_pk_ml is not None:
                            row_tickets_pk_ml = 100 - row_tickets_pk_ml
                        if row_cash_pk_ml is not None:
                            row_cash_pk_ml = 100 - row_cash_pk_ml
                        if row_close_spread_pk is not None:
                            row_close_spread_pk = -row_close_spread_pk
                        if row_lm_spread_change_pk is not None:
                            row_lm_spread_change_pk = -row_lm_spread_change_pk
                        if row_lm_ml_change_pk is not None:
                            row_lm_ml_change_pk = -row_lm_ml_change_pk
                        row_close_ml_pk = None
                        row_home_team_points, row_away_team_points = row_away_team_points, row_home_team_points
                        row_home_reg_score, row_away_reg_score = row_away_reg_score, row_home_reg_score
                        if row_cover is not None:
                            row_cover = -row_cover
                    
                    query = """
                        UPDATE sports.data AS target SET
                            date = CASE WHEN UPPER(sport) IN ('TEN', 'TENNIS') AND %s IS NOT NULL THEN %s ELSE target.date END,
                            tickets_pk = %s, tickets_pk_t = %s, tickets_pk_ml = %s,
                            cash_pk = %s, cash_pk_t = %s, cash_pk_ml = %s, pk_id = %s,
                            total_wagered_pk = %s, num_bets_pk = %s,
                            lm_total_change_pk = COALESCE(%s, lm_total_change_pk), lm_spread_change_pk = COALESCE(%s, lm_spread_change_pk), lm_ml_change_pk = COALESCE(%s, lm_ml_change_pk),
                            close_spread_pk = COALESCE(%s, close_spread_pk),
                            close_total_pk = COALESCE(%s, close_total_pk),
                            close_ml_pk = COALESCE(%s, close_ml_pk),
                            tickets = COALESCE(tickets, %s),
                            tickets_t = COALESCE(tickets_t, %s),
                            tickets_pg_ml = COALESCE(tickets_pg_ml, %s),
                            cash = COALESCE(cash, %s),
                            cash_t = COALESCE(cash_t, %s),
                            cash_pg_ml = COALESCE(cash_pg_ml, %s),
                            close = COALESCE(close, NULLIF(%s, 0.0)),
                            total = COALESCE(total, NULLIF(%s, 0.0)),
                            close_ml = COALESCE(close_ml, NULLIF(%s, 0.0)),
                            wager_sum = COALESCE(wager_sum, %s),
                            raw_tix_sum = COALESCE(raw_tix_sum, %s),
                            ou_cash = COALESCE(ou_cash, ROUND(%s, 0)::int),
                            cover_t = %s,
                            cover = %s,
                            home_score = COALESCE(%s, home_score),
                            away_score = COALESCE(%s, away_score),
                            home_reg_score = COALESCE(%s, home_reg_score),
                            away_reg_score = COALESCE(%s, away_reg_score),
                            is_final = CASE WHEN %s THEN true ELSE is_final END
                        WHERE target.id = %s
                    """
                    
                    pikkit_tennis_dt = csv_dt if (is_tennis and csv_has_time) else None
                    away_tickets_pg = (100 - row_tickets_pk) if row_tickets_pk is not None else None
                    away_cash_pg = (100 - row_cash_pk) if row_cash_pk is not None else None
                    away_tickets_pg_ml = (100 - row_tickets_pk_ml) if row_tickets_pk_ml is not None else None
                    away_cash_pg_ml = (100 - row_cash_pk_ml) if row_cash_pk_ml is not None else None
                    try:
                        cur.execute(query, (
                            pikkit_tennis_dt, pikkit_tennis_dt,
                            row_tickets_pk, tickets_pk_t, row_tickets_pk_ml,
                            row_cash_pk, cash_pk_t, row_cash_pk_ml, event_id,
                            total_wagered_pk, num_bets_pk,
                            lm_total_change_pk, row_lm_spread_change_pk, row_lm_ml_change_pk,
                            row_close_spread_pk, close_total_pk, row_close_ml_pk,
                            away_tickets_pg, tickets_pk_t, away_tickets_pg_ml,
                            away_cash_pg, cash_pk_t, away_cash_pg_ml,
                            row_close_spread_pk, close_total_pk, row_close_ml_pk,
                            round(total_wagered_pk) if total_wagered_pk is not None else None, num_bets_pk,
                            over_total_handle, cover_t, row_cover,
                            row_home_team_points, row_away_team_points,
                            row_home_reg_score, row_away_reg_score,
                            is_final_bool,
                            db_id,
                        ))
                        if cur.rowcount > 0:
                            display_dt = pikkit_tennis_dt if pikkit_tennis_dt is not None else db_date
                            inv_note = " (inverted matchup)" if is_inverted else ""
                            print(f"Successfully updated splits in DB for {db_away} @ {db_home} on {display_dt}{inv_note}")
                            updated += 1
                            if is_final_bool and row_home_team_points is not None and row_away_team_points is not None:
                                try:
                                    cur.execute("SELECT grade_sports_data_game(%s)", (db_id,))
                                except Exception as grade_err:
                                    print(f"Error grading game {db_id}: {grade_err}")
                    except Exception as db_err:
                        conn.rollback()
                        print(f"Error updating DB for game {db_id}: {db_err}")
                else:
                    print(f"Skipping game (not in DB): {away_team_raw} ({away_match}) @ {home_team_raw} ({home_match}) on {date}")
                    
    except FileNotFoundError:
        print(f"CSV file not found at {csv_file}")
        return 1
        
    print(f"\nFinished processing. Updated {updated} out of {processed} rows.")
    cur.close()
    conn.close()
    return 0 if processed else 1

if __name__ == "__main__":
    raise SystemExit(main())
