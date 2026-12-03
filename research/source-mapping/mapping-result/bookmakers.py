"""Read the local Olimpbet, Winline and 1xBet collector snapshots."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from model import Event, Feed, Record
from resolver import Ref
from winline_binary import decode_events
from xbet_context import is_special_competition, read_xbet_event_contexts, read_xbet_players


SPORT_LABELS = {
    "football": "football", "футбол": "football",
    "ice hockey": "hockey", "hockey": "hockey", "хоккей": "hockey",
    "basketball": "basketball", "баскетбол": "basketball",
    "volleyball": "volleyball", "волейбол": "volleyball",
    "tennis": "tennis", "теннис": "tennis",
}
XBET_SPORT_IDS = {"football": "1", "hockey": "2", "basketball": "3", "volleyball": "6", "tennis": "4"}
DOUBLES = re.compile(r"\b(?:пары|парный|doubles|doppel)\b", re.IGNORECASE)
SPECIAL_COMPETITION = re.compile(
    r"\b(?:статистика (?:тура|раунда)|statistics (?:round|of the round)|специальные предложения|special offers|"
    r"специальные ставки|special bets|команда против игрока|team (?:vs\.?|against) player)\b", re.IGNORECASE,
)


class ZipRun:
    """Access one collector run as relative paths without extracting the archive."""

    def __init__(self, path: Path, source: str):
        self.zip = ZipFile(path)
        runs = defaultdict(dict)
        for member in self.zip.infolist():
            if member.is_dir():
                continue
            parts = member.filename.split("/")
            for index in range(len(parts) - 3):
                if parts[index:index + 2] == ["research_raw", source]:
                    prefix = "/".join(parts[:index + 3])
                    relative = "/".join(parts[index + 3:])
                    if relative in runs[prefix]:
                        self.zip.close()
                        raise ValueError(f"Duplicate archive member in {path}: {member.filename}")
                    runs[prefix][relative] = member
                    break
        complete = {prefix: paths for prefix, paths in runs.items() if "catalog.json" in paths}
        if not complete:
            self.zip.close()
            raise ValueError(f"No {source} collector run with catalog.json in {path}")
        self.prefix = max(complete, key=lambda prefix: (
            len(complete[prefix]), sum(info.file_size for info in complete[prefix].values()), prefix,
        ))
        self.members = complete[self.prefix]
        self.run_counts = {
            prefix.rsplit("/", 1)[-1]: {
                "files": len(paths), "bytes": sum(info.file_size for info in paths.values()),
            }
            for prefix, paths in sorted(runs.items())
        }

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.zip.close()

    def names(self):
        return sorted(self.members)

    def read(self, relative_path: str):
        return self.zip.read(self.members[relative_path])

    def load(self, relative_path: str):
        return json.loads(self.read(relative_path).decode("utf-8-sig"))

    def report(self):
        return {"selected_run": self.prefix.rsplit("/", 1)[-1], "runs": self.run_counts}


def source_ref(source, raw_id):
    if raw_id is None or isinstance(raw_id, (float, bool)) or str(raw_id).strip() in {"", "0"}:
        return None
    return Ref(source, str(raw_id))


def unique_names(*names):
    return tuple(dict.fromkeys(name.strip() for name in names if isinstance(name, str) and name.strip()))


def gender_hint(*labels):
    text = " ".join(label.casefold() for label in labels if label)
    if re.search(r"\b(?:wta|wnba|женщины|женская|женский|жен|women|feminine|femminile)\b|\(ж\)", text):
        return "W"
    if re.search(r"\b(?:atp|nba|мужчины|мужская|мужской|муж|men)\b|\(м\)", text):
        return "M"
    return ""


def competition_kind(sport, *labels):
    if sport != "tennis":
        return ""
    return "doubles" if any(label and DOUBLES.search(label) for label in labels) else "singles"


def participant_kind(sport, name, tournament_kind=""):
    if sport != "tennis":
        return "team"
    return "pair" if tournament_kind == "doubles" or "/" in name else "athlete"


def timestamp(raw, scale=1):
    if raw is None or raw == "":
        return None
    if isinstance(raw, str) and not raw.isdecimal():
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.utcoffset() is not None else None
    return datetime.fromtimestamp(int(raw) / scale, timezone.utc)


def sr_tracker(url):
    if not isinstance(url, str) or not url:
        return ()
    parts = urlsplit(url)
    match_ids = parse_qs(parts.fragment).get("matchId", [])
    if parts.hostname == "widgets.sir.sportradar.com" and len(match_ids) == 1 and match_ids[0].isdecimal():
        return (f"sr:match:{match_ids[0]}",)
    return ()


def olimp_sr(event):
    return tuple(sorted({
        feature["headToHeadId"] for feature in event.get("integrations", [])
        if feature.get("type") == "HeadToHeadIntegration"
        and re.fullmatch(r"sr:match:[0-9]+", feature.get("headToHeadId") or "")
    }))


def round_number(text):
    hit = re.search(r"\b(?:тур|round)\s+(\d+)\b", text or "", re.IGNORECASE)
    return hit[1] if hit else ""


def competition_record(source, sport, raw_id, name, country, alias="", parent=None, category=""):
    aliases = unique_names(alias)
    return Record(
        "competitions", sport, Ref(source, str(raw_id)), name, country, gender_hint(name, alias, category),
        competition_kind(sport, name, alias, category), aliases=aliases, parent=parent,
    )


def merge_people(grouped):
    records = []
    for (sport, ref), observations in sorted(grouped.items()):
        names = unique_names(*(name for name, _ in observations))
        parents = {parent for _, parent in observations if parent is not None}
        records.append(Record(
            "players", sport, ref, names[0] if names else "", aliases=names[1:], kind="player",
            parent=next(iter(parents)) if len(parents) == 1 else None,
        ))
    return records


def olimp_player_ids(card):
    for market_event in (card, *(card.get("linkedEvents") or [])):
        for market in (market_event.get("probabilities") or {}).get("markets", []):
            for outcome in market.get("probabilities", []):
                for parameter in outcome.get("parameters", []):
                    if parameter.get("type") == "PARAMETER_PLAYER_ID":
                        identifier = str(parameter.get("value"))
                        if identifier.isdecimal() and int(identifier) > 0:
                            yield identifier


def parse_olimpbet(path: Path) -> Feed:
    source = "olimpbet"
    feed = Feed()
    with ZipRun(path, source) as run:
        report = run.report()
        feed.details[source] = report
        sports = {
            row["id"]: (SPORT_LABELS[row["code"].casefold()], row["name"])
            for row in run.load("dictionaries/sports.json")["items"]
            if row.get("code", "").casefold() in SPORT_LABELS
        }
        countries = {row["id"]: row["name"] for row in run.load("dictionaries/countries.json")["items"]}
        feed.records.extend(Record("sports", sport, Ref(source, str(key)), label) for key, (sport, label) in sorted(sports.items()))
        available = {}
        for rows in run.load("catalog.json").values():
            for row in rows:
                if row.get("sportId") in sports:
                    available[row["id"]] = row
        event_rows = []
        if "events.json" in run.members:
            event_rows = run.load("events.json")
        else:
            for name in run.names():
                if name.startswith("events/") and name.endswith(".json"):
                    event_rows.extend(run.load(name)["items"])
        for event in event_rows:
            tournament = event.get("tournament") or {}
            if tournament.get("sportId") in sports:
                available.setdefault(tournament["id"], tournament)
        competitions = {}
        for key, row in sorted(available.items()):
            if row.get("kind") != "GENERAL" or SPECIAL_COMPETITION.search(row.get("name") or ""):
                continue
            sport = sports[row["sportId"]][0]
            competitions[key] = competition_record(
                source, sport, key, row["name"], countries.get(row.get("countryId"), ""),
                parent=source_ref(source, row.get("baseTournamentId")),
            )
        feed.records.extend(competitions.values())
        unique_events = {}
        participants = set()
        skipped = Counter()
        for event in event_rows:
            tournament = event.get("tournament") or {}
            competition = competitions.get(tournament.get("id"))
            if (competition is None or event.get("kind") != "GENERAL" or event.get("baseEventId") is not None
                    or (event.get("eventType") or {}).get("code") != "Main"):
                skipped["not_main_sport_fixture"] += 1
                continue
            sport = competition.sport
            event_ref = source_ref(source, event.get("id"))
            participant_rows = event.get("competitors", [])
            if event_ref is None or len(participant_rows) != 2:
                skipped["missing_event_or_two_sides"] += 1
                continue
            home = set(event.get("homeCompetitorIds") or [])
            ordered = sorted(participant_rows, key=lambda row: row.get("id") not in home)
            sides = []
            for row in ordered:
                ref = source_ref(source, row.get("id"))
                if ref is None or row.get("type") == "FREE_TEXT":
                    sides.append(())
                    skipped["side_without_entity_id"] += 1
                    continue
                name = row.get("name") or ""
                kind = participant_kind(sport, name, competition.kind)
                participants.add(Record(
                    "participants", sport, ref, name, countries.get(row.get("countryId"), ""),
                    competition.gender if kind != "team" else gender_hint(name), kind,
                ))
                sides.append((ref,))
            observation = Event(
                sport, event_ref, competition.ref, tuple(sides), timestamp(event.get("eventDate")),
                external_ids=olimp_sr(event),
            )
            if unique_events.setdefault(event_ref, observation) != observation:
                raise ValueError(f"Conflicting Olimpbet event {event_ref.id}")
        feed.records.extend(sorted(participants, key=lambda item: (item.sport, item.ref, item.name, item.kind, item.gender, item.country)))
        feed.events.extend(unique_events.values())
        players = set()
        matched_cards = 0
        for event in feed.events:
            name = f"matches/{event.ref.id}.json"
            if name not in run.members:
                continue
            card = run.load(name)
            if str(card.get("id")) != event.ref.id:
                raise ValueError(f"Olimpbet card has unexpected event ID: {name}")
            matched_cards += 1
            players.update((event.sport, identifier) for identifier in olimp_player_ids(card))
        feed.records.extend(Record("players", sport, Ref(source, identifier), kind="player") for sport, identifier in sorted(players))
        report["listed_events"] = len(event_rows)
        report["catalog_competitions"] = len(available)
        report["matched_cards"] = matched_cards
        report["player_ids_without_names"] = len(players)
        report["skipped"] = dict(skipped)
    return feed


def winline_cards(run):
    for name in run.names():
        if name.startswith("matches/") and name.endswith(".json"):
            rows = run.load(name)
            if not isinstance(rows, list) or len(rows) != 1:
                raise ValueError(f"Unexpected Winline card shape in {name}")
            yield rows[0]


def parse_winline(path: Path) -> Feed:
    source = "winline"
    feed = Feed()
    with ZipRun(path, source) as run:
        report = run.report()
        feed.details[source] = report
        catalog = run.load("catalog.json")
        sports = {
            row["id"]: (SPORT_LABELS[row["name"].casefold()], row["name"])
            for row in catalog["sports"] if row["name"].casefold() in SPORT_LABELS
        }
        feed.records.extend(Record("sports", sport, Ref(source, str(key)), label) for key, (sport, label) in sorted(sports.items()))
        categories = {row["id"]: row["name"] for row in catalog["categories"]}
        tournaments = {row["id"]: row for row in catalog["tournaments"]}
        cards = {row["id"]: row for row in winline_cards(run)}
        aggregate = run.load("events.json") if "events.json" in run.members else []
        event_rows = list(decode_events(run.read("winline-events.bin"))) if "winline-events.bin" in run.members else aggregate
        events_by_id = {row["id"]: row for row in event_rows}
        for row in aggregate:
            decoded = events_by_id.get(row["id"])
            if decoded is None or any(decoded.get(key) != value for key, value in row.items() if key != "markets"):
                raise ValueError(f"Winline binary/catalog identity mismatch for event {row['id']}")
        report["binary_events_all_sports"] = len(event_rows)
        report["aggregate_events"] = len(aggregate)
        report["match_cards"] = len(cards)
        indexed_participants = defaultdict(set)
        competitions = {}
        players = defaultdict(list)
        skipped = Counter()
        for event in event_rows:
            if event.get("sport_id") not in sports:
                skipped["other_sport"] += 1
                continue
            label = categories.get(event.get("category_id"), "")
            if "кибер" in label.casefold():
                skipped["esports_category"] += 1
                continue
            sport = sports[event["sport_id"]][0]
            tournament_id = event.get("tournament_id")
            tournament = tournaments.get(tournament_id)
            if tournament is None or tournament.get("category_id") != event.get("category_id"):
                skipped["no_or_conflicting_catalog_tournament"] += 1
                continue
            name = tournament["name"]
            if SPECIAL_COMPETITION.search(name):
                skipped["special_competition"] += 1
                continue
            key = (sport, tournament_id)
            if key not in competitions:
                competitions[key] = competition_record(source, sport, tournament_id, name, label, category=label)
            competition = competitions[key]
            card = cards.get(event["id"]) or {}
            card_teams = {team["id"]: team for team in card.get("competitors", [])}
            if len(event.get("competitors", [])) != 2:
                skipped["missing_two_sides"] += 1
                continue
            sort_teams = event["competitors"]
            qualifiers = {team.get("qualifier") for team in card_teams.values()}
            if qualifiers == {"home", "away"}:
                sort_teams = sorted(sort_teams, key=lambda team: card_teams.get(team["id"], {}).get("qualifier") != "home")
            sides = []
            for row in sort_teams:
                ref = source_ref(source, row.get("id"))
                if ref is None:
                    sides.append(())
                    skipped["side_without_entity_id"] += 1
                    continue
                details = card_teams.get(row["id"], {})
                team_name = row.get("name") or details.get("name") or ""
                kind = participant_kind(sport, team_name, competition.kind)
                names = unique_names(team_name, details.get("name"))
                indexed_participants[(sport, ref, kind)].add((
                    names, details.get("country_code") or "", competition.gender if kind != "team" else gender_hint(team_name),
                ))
                sides.append((ref,))
                for player in details.get("players", []):
                    player_ref = source_ref(source, player.get("id"))
                    if player_ref is not None:
                        players[(sport, player_ref)].append((player.get("name"), ref))
            begins = None if card.get("start_time_tbd") is True else timestamp(event.get("scheduled"), 1000)
            normalized_round = card.get("tournament_round_number")
            feed.events.append(Event(
                sport, Ref(source, str(event["id"])), competition.ref, tuple(sides), begins,
                round=str(normalized_round) if normalized_round and normalized_round > 0 else "",
                external_ids=sr_tracker(event.get("tracker_ref")),
            ))
        feed.records.extend(competitions.values())
        for (sport, ref, kind), observations in sorted(indexed_participants.items()):
            names = unique_names(*(name for aliases, _, _ in sorted(observations) for name in aliases))
            countries = {country for _, country, _ in observations if country}
            genders = {gender for _, _, gender in observations if gender}
            feed.records.append(Record(
                "participants", sport, ref, names[0] if names else "",
                next(iter(countries)) if len(countries) == 1 else "",
                next(iter(genders)) if len(genders) == 1 else "", kind, aliases=names[1:],
            ))
        feed.records.extend(merge_people(players))
        report["player_ids_without_names"] = sum(
            all(not name for name, _ in observations) for observations in players.values()
        )
        report["skipped"] = dict(skipped)
    return feed


def parse_xbet(path: Path) -> Feed:
    source = "xbet"
    feed = Feed()
    with ZipRun(path, source) as run:
        report = run.report()
        feed.details[source] = report
        sports = {}
        for sport, raw_id in XBET_SPORT_IDS.items():
            if f"catalog-{sport}.json" not in run.members:
                continue
            for section in run.load(f"catalog-{sport}.json"):
                for item in section.get("sports", []):
                    if str(item.get("id")) == raw_id:
                        sports[sport] = Record(
                            "sports", sport, Ref(source, raw_id), item.get("name") or sport,
                            aliases=unique_names(item.get("nameEng")),
                        )
        feed.records.extend(sports.values())
        catalog = run.load("catalog.json")
        country_names = {}
        competitions = {}
        for sport, rows in catalog.items():
            if sport not in sports:
                continue
            for row in rows:
                country = row.get("countryNameEng") or row.get("countryName") or ""
                if row.get("countryId") is not None and country:
                    country_names[row["countryId"]] = country
                name = row.get("nameEng") or row.get("name") or ""
                native_name = row.get("name") or ""
                if is_special_competition(row) or SPECIAL_COMPETITION.search(name) or SPECIAL_COMPETITION.search(native_name):
                    continue
                competition = competition_record(source, sport, row["id"], name, country, alias=native_name)
                competitions[(sport, str(row["id"]))] = competition
        feed.records.extend(competitions.values())
        contexts = read_xbet_event_contexts(run)
        indexed_participants = defaultdict(set)
        skipped = Counter()
        locations = set()
        for event_id, (sport, league_id, event) in sorted(contexts.items()):
            competition = competitions.get((sport, league_id))
            if competition is None:
                skipped["no_competition_catalog_entry"] += 1
                continue
            sides = []
            for label in ("opponent1", "opponent2"):
                side = event.get(label) or {}
                side_refs = []
                opponents = side.get("opps", [])
                for opponent in opponents:
                    participant_ref = source_ref(source, opponent.get("id"))
                    if participant_ref is None:
                        skipped["participant_without_id"] += 1
                        continue
                    if len(opponents) == 1:
                        names = unique_names(side.get("fullNameEng"), side.get("fullName"), opponent.get("name"))
                        country = country_names.get(side.get("countryId"), "")
                    else:
                        names = unique_names(opponent.get("nameEng"), opponent.get("name"))
                        country = country_names.get(opponent.get("countryId"), "")
                    kind = "athlete" if sport == "tennis" else "team"
                    gender = competition.gender if kind == "athlete" else gender_hint(*names)
                    indexed_participants[(sport, participant_ref, kind)].add((names, country, gender))
                    side_refs.append(participant_ref)
                sides.append(tuple(side_refs) if len(side_refs) == len(opponents) else ())
            info = event.get("matchInfoObj") or {}
            if info.get("location"):
                locations.add(info["location"])
            feed.events.append(Event(
                sport, Ref(source, event_id), competition.ref, tuple(sides), timestamp(event.get("startTs")),
                round=round_number(info.get("tournamentStage")),
            ))
        for (sport, ref, kind), observations in sorted(indexed_participants.items()):
            strongest = sorted(observations, key=lambda item: (-len(item[0]), item))
            names = unique_names(*(name for aliases, _, _ in strongest for name in aliases))
            countries = {country for _, country, _ in observations if country}
            genders = {gender for _, _, gender in observations if gender}
            feed.records.append(Record(
                "participants", sport, ref, names[0] if names else "",
                next(iter(countries)) if len(countries) == 1 else "",
                next(iter(genders)) if len(genders) == 1 else "", kind, aliases=names[1:],
            ))
        for (sport, player_id), (name, match_ids) in sorted(read_xbet_players(run, contexts).items()):
            feed.records.append(Record(
                "players", sport, Ref(source, player_id), name, kind="player",
                observed_events=tuple(Ref(source, identifier) for identifier in match_ids),
            ))
        report["listed_events"] = len(run.load("events.json")) if "events.json" in run.members else None
        report["fixture_contexts"] = len(contexts)
        report["skipped"] = dict(skipped)
        report["location_labels_without_native_ids"] = len(locations)
    return feed


def parse_bookmakers(winline: Path, xbet: Path, olimpbet: Path) -> Feed:
    combined = Feed()
    for selected in (parse_winline(winline), parse_xbet(xbet), parse_olimpbet(olimpbet)):
        combined.records.extend(selected.records)
        combined.events.extend(selected.events)
        combined.details.update(selected.details)
    return combined
