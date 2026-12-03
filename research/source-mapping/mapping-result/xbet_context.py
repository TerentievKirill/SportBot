"""Competition context and explicit player identities from 1xBet raw files."""

from collections import defaultdict
import re


SPORTS = {"1": "football", "2": "hockey", "3": "basketball", "4": "tennis", "6": "volleyball"}
EVENT_PATH = re.compile(r"(?:^|/)events/(\d+)-(\d+)(-list)?\.json$")
SPECIAL_COMPETITION = re.compile(
    r"team\s+vs\.?\s+player|команда\s+(?:vs\.?|против)\s+игрок|statistics\s+round|статистик[аи]\s+тура",
    re.IGNORECASE,
)


def league_leaves(nodes):
    for node in nodes:
        children = node.get("subLigas")
        if children:
            yield from league_leaves(children)
        else:
            yield node


def is_special_competition(league):
    return any(SPECIAL_COMPETITION.search(league.get(key) or "") for key in ("nameEng", "name"))


def ordinary_event(event):
    return (
        event.get("id") is not None
        and event["id"] == event.get("mainGameId")
        and event.get("homeAwayFlag") is not True
        and all((event.get(side) or {}).get("opps") for side in ("opponent1", "opponent2"))
    )


def league_from_menu(menu, sport_id, league_id):
    for section in menu:
        if section.get("menuSectionId") != 2:
            continue
        for source_sport in section.get("sports", ()):
            if str(source_sport.get("id")) != sport_id:
                continue
            for league in league_leaves(source_sport.get("ligas", ())):
                if str(league.get("id")) == league_id:
                    return league
    return {}


def read_xbet_event_contexts(run):
    """Return event ID to (sport, leaf league ID, main event record)."""
    catalogue = run.load("catalog.json")
    leagues = {
        (sport, str(league["id"])): league
        for sport, league_rows in catalogue.items() for league in league_rows
    }
    contexts = {}
    conflicting_ids = set()
    for path in sorted(run.names()):
        match = EVENT_PATH.search(str(path))
        if match is None:
            continue
        sport_id, league_id, is_list = match.groups()
        sport = SPORTS.get(sport_id)
        if not sport or is_special_competition(leagues.get((sport, league_id), {})):
            continue
        raw = run.load(f"events/{sport_id}-{league_id}{is_list or ''}.json")
        if is_list:
            records = (
                event for event in raw
                if str((event.get("liga") or {}).get("id")) == league_id
                and not is_special_competition(event["liga"])
            )
        else:
            league = league_from_menu(raw, sport_id, league_id)
            records = league.get("games", ()) if not is_special_competition(league) else ()
        for event in records:
            if not ordinary_event(event):
                continue
            identifier = str(event["id"])
            observed = contexts.get(identifier)
            if observed and observed[:2] != (sport, league_id):
                conflicting_ids.add(identifier)
            if observed is None or not is_list:
                contexts[identifier] = (sport, league_id, event)
    return {identifier: value for identifier, value in contexts.items() if identifier not in conflicting_ids}


def iter_xbet_card_players(card):
    """Yield source person IDs and names within player-only detail blocks."""
    for block in card.get("subGamesForMainGame", ()):
        kind = block.get("gameTypeId")
        name = (block.get("subGameName") or "").casefold()
        player_stats = kind in {52, 159} and "статистика игроков" in name
        shots_on_goal = kind == 15 and name.startswith("броски в створ ворот")
        if not (player_stats or shots_on_goal):
            continue
        for group in block.get("eventGroups", ()):
            for row in group.get("events", ()):
                for selection in row:
                    person = selection.get("player") or {}
                    identifier = person.get("id")
                    person_name = person.get("name")
                    player_names = (selection.get("eventParams") or {}).get("playerNames")
                    if type(identifier) is int and identifier > 0 and person_name and player_names == [person_name]:
                        yield str(identifier), person_name


def read_xbet_players(run, event_contexts):
    """Return (sport, person ID) to (name, match IDs mentioning the person)."""
    observations = defaultdict(lambda: defaultdict(set))
    for path in run.names():
        match = re.search(r"(?:^|/)matches/(\d+)\.json$", str(path))
        if match is None:
            continue
        match_id = match[1]
        context = event_contexts.get(match_id)
        if context is None:
            continue
        sport = context[0]
        card = run.load(f"matches/{match_id}.json")
        if str(card.get("id")) != match_id or str(card.get("mainGameId")) != match_id:
            continue
        for player_id, name in iter_xbet_card_players(card):
            observations[sport, player_id][name].add(match_id)
    return {
        person: (next(iter(names)), tuple(sorted(next(iter(names.values())))))
        for person, names in observations.items() if len(names) == 1
    }
