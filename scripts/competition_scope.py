"""The customer's tournament scope, enforced *before* creating catalog rows.

The API-Sports numeric IDs in the client's list do not apply to other APIs.
Other feeds must match both the competition label and country when needed.
Unknown/ambiguous leagues are skipped, never guessed from a similar name.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from audit_teams import identity_parts, words
from team_identity_rules import competition_gender


ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "target_competitions.json"

COUNTRIES = {
    "gb": "england", "uk": "england", "eng": "england", "de": "germany",
    "es": "spain", "it": "italy", "nl": "netherlands", "fr": "france",
    "pt": "portugal", "tr": "turkey", "sa": "saudi arabia", "ru": "russia",
    "ch": "switzerland", "us": "usa", "br": "brazil", "ar": "argentina",
    "jp": "japan", "kr": "south korea", "au": "australia",
    "international": "world", "worldwide": "world", "global": "world",
}

# Source IDs are *provider-specific*. Only IDs directly checked in previous
# API experiments belong here; never copy an API-Sports ID into another feed.
PROVIDER_LEAGUES = {
    ("sportapi", "football", "24"): ("england", "premier league"),
}

# Bare labels are common across countries. Do not let a Brazilian Serie A
# silently become the Italian one (or a youth/foreign Premier League).
COUNTRY_REQUIRED = {
    "serie a", "serie b", "premier league", "super league", "superliga",
    "bundesliga", "2 bundesliga", "championship", "league one", "liga 1",
    "liga 2", "ligue 1", "ligue 2", "primeira liga", "primera division",
    "nbl", "nbl w", "1 bundesliga", "liga a",
}
NAME_ALIASES = {
    ("football", "english premier league"): "premier league",
    ("football", "epl"): "premier league",
    ("football", "la liga"): "la liga",
    ("football", "laliga"): "la liga",
    ("football", "la liga ea sports"): "la liga",
    ("football", "primera division"): "la liga",
    ("football", "liga portugal betclic"): "primeira liga",
    ("football", "vriendenloterij eredivisie"): "eredivisie",
    ("football", "eredivisie"): "eredivisie",
    ("football", "uefa conference league"): "uefa europa conference league",
    ("football", "conference league"): "uefa europa conference league",
    ("football", "major league soccer"): "major league soccer",
    ("football", "mls"): "major league soccer",
    ("football", "saudi pro league"): "pro league",
    ("volleyball", "sv league"): "sv league",
    ("volleyball", "sv league women"): "sv league women",
    ("basketball", "nba men"): "nba",
    ("hockey", "national hockey league"): "nhl",
    ("hockey", "american hockey league"): "ahl",
    ("hockey", "kontinental hockey league"): "khl",
}
EXCLUDE_TOKENS = {"friendly", "friendlies", "charity", "benefit", "exhibition",
                  "testimonial", "u17", "u18", "u19", "u20", "u21", "u23",
                  "junior", "juniors", "youth", "academy", "reserve", "reserves"}
GENERIC_TARGETS = {"top league men", "top league women", "continental championships",
                   "continental championships beyond europe",
                   "top league men besides vtb", "world league legacy if applicable"}


def norm(value: str | None) -> str:
    return " ".join(words(value or ""))


def country_key(value: str | None) -> str:
    name = norm(value)
    return COUNTRIES.get(name, name)


def league_key(sport: str, value: str | None) -> str:
    name = norm(value)
    if sport == "hockey":
        for suffix in (" playoffs", " play offs", " postseason"):
            if name.endswith(suffix):
                name = name[:-len(suffix)]
    return NAME_ALIASES.get((sport, name), name)


@dataclass(frozen=True)
class Scope:
    key: str
    sport: str
    name: str
    country: str
    gender: str


@dataclass(frozen=True)
class Decision:
    scope: Scope | None
    reason: str


@lru_cache(maxsize=1)
def targets() -> dict[str, list[Scope]]:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    result: dict[str, list[Scope]] = {}
    for sport, entries in config["sports"].items():
        matches: list[Scope] = []
        for entry in entries:
            name = league_key(sport, entry["name"])
            if name in GENERIC_TARGETS:
                continue
            country = country_key(entry["country"])
            # Every concrete league in the supplied list is a gendered
            # tournament. The women's counterparts are listed separately;
            # an unmarked target such as Euroleague or PlusLiga is men's.
            gender = competition_gender(entry["name"]) or "men"
            # Stable across providers, independent of any API numeric IDs.
            key = sport + ":" + country + ":" + name
            matches.append(Scope(key, sport, entry["name"], country, gender))
        result[sport] = matches
    return result


@lru_cache(maxsize=1)
def api_sports_leagues() -> dict[tuple[str, str], tuple[str, str]]:
    """Observed API-Sports IDs, scoped to that provider and sport alone."""
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    return {
        (sport, str(entry["api_sports_id"])):
            (country_key(entry["country"]), league_key(sport, entry["name"]))
        for sport, entries in config["sports"].items()
        for entry in entries if entry.get("api_sports_id") is not None
    }


def tennis_scope(league_name: str | None, home_name: str | None,
                 away_name: str | None) -> Decision:
    name = norm(league_name)
    if not name:
        return Decision(None, "missing_league")
    tokens = set(name.split())
    if tokens & {"doubles", "double", "mixed", "mix", "itf", "challenger",
                 "junior", "juniors", "u18", "u16", "wheelchair"}:
        return Decision(None, "tennis_not_singles_tour")
    if any("/" in (party or "") or " & " in (party or "")
           for party in (home_name,away_name)):
        return Decision(None, "tennis_doubles_participants")
    if not (tokens & {"atp", "wta"} or any(term in name for term in
            ("australian open", "roland garros", "french open", "wimbledon",
             "us open", "olympic games", "olympics"))):
        return Decision(None, "tennis_outside_tour")
    gender = "women" if "wta" in tokens else "men" if "atp" in tokens else (
        competition_gender(league_name) or "unknown")
    return Decision(Scope("tennis:tour:" + name, "tennis", league_name or name,
                          "world", gender), "allowed")


def classify(sport: str, provider: str, league_id: str | int | None,
             league_name: str | None, league_country: str | None,
             home_name: str | None = None, away_name: str | None = None) -> Decision:
    if sport == "tennis":
        return tennis_scope(league_name,home_name,away_name)
    name = league_key(sport, league_name)
    if not name:
        return Decision(None, "missing_league")
    if set(name.split()) & EXCLUDE_TOKENS:
        return Decision(None, "friendly_youth_or_exhibition")
    if any(x in name for x in ("friendly", "friendlies", "charity")):
        return Decision(None, "friendly_youth_or_exhibition")
    if sport in {"football", "hockey"}:
        if competition_gender(league_name) == "women" or any(
                identity_parts(team or "", "unknown")[2] == "women"
                for team in (home_name, away_name)):
            return Decision(None, "male_only_sport")

    wanted = targets().get(sport, [])
    supplied_country = country_key(league_country)
    provider_hint = PROVIDER_LEAGUES.get((provider, sport, str(league_id)))
    if provider == "api-sports" and league_id is not None and not provider_hint:
        # These IDs came from API-Sports' own league catalog. They are NEVER
        # transferable to another provider. Match their names as well as IDs.
        provider_hint = api_sports_leagues().get((sport,str(league_id)))
    if provider_hint:
        if supplied_country and supplied_country != provider_hint[0]:
            return Decision(None, "provider_country_conflict")
        supplied_country = provider_hint[0]
        if name != provider_hint[1]:
            return Decision(None, "provider_league_conflict")

    possible = [scope for scope in wanted if league_key(sport, scope.name) == name
                and (not supplied_country or supplied_country == scope.country)]
    if not possible:
        return Decision(None, "not_requested")
    if not supplied_country and name in COUNTRY_REQUIRED and not provider_hint:
        return Decision(None, "missing_country_for_generic_league")
    if len(possible) != 1:
        return Decision(None, "ambiguous_league")
    selected = possible[0]
    tournament_gender = competition_gender(league_name)
    if tournament_gender and selected.gender in {"men", "women"} and (
            tournament_gender != selected.gender):
        return Decision(None, "competition_gender_conflict")
    if selected.gender == "men" and any(
            identity_parts(team or "", "unknown")[2] == "women"
            for team in (home_name, away_name)):
        return Decision(None, "team_gender_conflict")
    return Decision(selected, "allowed")
