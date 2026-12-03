"""Extract Flashscore identity evidence from the collector archive."""

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timezone
from html import unescape
import json
from pathlib import Path
import re

from archive_inputs import archive_tree
from model import Event, Feed, Record
from resolver import Ref


SOURCE = "flashscore"
SPORT_IDS = {"football": "1", "tennis": "2", "basketball": "3", "hockey": "4", "volleyball": "12"}
NATIVE_ID = re.compile(r"[a-zA-Z0-9]{8}\Z")
EMBEDDED_FEED = re.compile(r"\bdata:\s*`(SA÷[^`]*)`")
SPORT_IN_HTML = re.compile(r'"sport_id"\s*:\s*(\d+)')
SEASON_HEADING = re.compile(r'class="heading__info"[^>]*>\s*(\d{4}(?:/\d{4})?)\s*<')
TOURNAMENT_IN_HTML = re.compile(r'window\.tournamentId\s*=\s*"([a-zA-Z0-9]{8})"')
PROFILE_LINK = re.compile(r"/player/([^/\s¬~\"?]+)/([a-zA-Z0-9]{8})(?:/|(?=$|[¬~\s?'\"]))")
STAGE_TYPES = {
    "qualification": "qualifying", "play offs": "playoffs", "playoffs": "playoffs",
    "pre season": "preseason", "regular season": "regular season",
    "league phase": "league phase", "group stage": "group stage",
    "apertura": "apertura", "clausura": "clausura", "play in": "play in",
    "all stars": "all stars",
}


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _fields(row: str) -> dict[str, str]:
    return dict(item.split("÷", 1) for item in row.split("¬") if "÷" in item)


def _raw_feed(text: str):
    league = {}
    for part in text.split("~"):
        if part.startswith("ZA÷"):
            league = _fields(part)
            yield league, None
        elif part.startswith("AA÷"):
            yield league, _fields(part)


def _ref(provider_id) -> Ref | None:
    if isinstance(provider_id, str) and NATIVE_ID.fullmatch(provider_id):
        return Ref(SOURCE, provider_id)
    return None


def _epoch(raw) -> datetime | None:
    if raw is None or raw == "":
        return None
    try:
        seconds = int(raw)
        return datetime.fromtimestamp(seconds, timezone.utc) if seconds > 0 else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _round(value: str) -> str:
    value = value.casefold()
    numbered = re.fullmatch(r"round (\d+)", value)
    return numbered.group(1) if numbered else value


def _gender(value: str) -> str:
    value = value.casefold()
    if re.search(r"\b(?:women|women's|girls|wta)\b", value) or value.endswith(" w"):
        return "W"
    if re.search(r"\b(?:men|men's|boys|atp)\b", value):
        return "M"
    return ""


def _competition_title(sport: str, league: dict) -> tuple[str, str, str, str, str]:
    title = league.get("ZA", "")
    prefix, colon, body = title.partition(": ")
    country = league.get("ZY") or league.get("ZAF") or (prefix.title() if colon else "")
    label = body if colon else title
    gender = _gender(title)
    if sport == "tennis":
        location = re.search(r"\(([^)]+)\)", label.partition(", ")[0])
        country = location.group(1) if location else ""
        kind = "doubles" if "doubles" in prefix.casefold() else "singles" if "singles" in prefix.casefold() else ""
        return title, country, gender, kind, ""

    base, separator, suffix = label.partition(" - ")
    phase = ""
    if separator:
        stage = " ".join(re.findall(r"\w+", suffix.casefold()))
        # Keep unknown stages as evidence, since discarding them could join two fixtures.
        phase = STAGE_TYPES.get(stage, stage)
    path = league.get("ZL", "").split("/")
    if len(path) > 3 and path[2] == "world" and country != "World":
        phase = " ".join(part for part in (phase, country.casefold()) if part)
        country = "World"
    return base, country, gender, "", phase


class _SportFeed:
    def __init__(self, sport: str):
        self.sport = sport
        self.records = {}
        self.events = {}
        self.events_by_priority = {}
        self.event_slots = defaultdict(set)
        self.player_parents = defaultdict(set)
        self.unmatched_history_competitions = set()
        self.competition_names = defaultdict(set)
        self.seasons = defaultdict(set)
        self.stages = set()
        self.summary_cities = set()
        self.summary_venues = set()
        self.counts = Counter()

    def record(self, section, provider_id, name="", *, country="", gender="", kind="", aliases=()):
        ref = Ref(SOURCE, provider_id) if section == "sports" else _ref(provider_id)
        if ref is None:
            return None
        key = section, ref
        previous = self.records.get(key)
        names = tuple(dict.fromkeys(value for value in (name, *aliases) if value))
        if previous is not None:
            names = tuple(dict.fromkeys(value for value in (previous.name, *previous.aliases, *names) if value))
            country = previous.country or country
            gender = previous.gender or gender
            kind = previous.kind or kind
        primary = names[0] if names else ""
        self.records[key] = Record(section, self.sport, ref, primary, country=country,
                                   gender=gender, kind=kind, aliases=names[1:])
        return ref

    def competition(self, league):
        base, country, gender, kind, phase = _competition_title(self.sport, league)
        if not base:
            return None, ""
        ref = self.record("competitions", league.get("ZEE"), base, country=country, gender=gender,
                          kind=kind, aliases=(league.get("ZA", ""),))
        if ref:
            labels = (base, league.get("ZA", "").partition(": ")[-1])
            countries = (country, league.get("ZY") or league.get("ZAF", ""))
            for label in labels:
                for region in countries:
                    if label and region:
                        self.competition_names[region.casefold(), label.casefold()].add(ref)
        if _ref(league.get("ZC")):
            self.stages.add(league["ZC"])
        return ref, phase

    def participant(self, code, names, gender, countries=(), slugs=()):
        codes = (code or "").split("/")
        result = []
        for index, (provider_id, name) in enumerate(zip(codes, names)):
            if not provider_id:
                continue
            cleaned = (name or "").lstrip("*").strip()
            raw_slug = slugs[index] if index < len(slugs) else ""
            country = countries[index] if index < len(countries) else ""
            ref = self.record("participants", provider_id, cleaned, country=country,
                              gender=_gender(cleaned) or gender, kind="athlete" if self.sport == "tennis" else "team",
                              aliases=(raw_slug.replace("-", " "),))
            if ref:
                result.append(ref)
        return tuple(result)

    def observe(self, ref, competition, sides, starts, phase, round_, season, priority):
        event = Event(self.sport, ref, competition, sides, starts, phase=phase, round=round_, season=season)
        old = self.events.get(ref)
        rank = self.events_by_priority.get(ref, -1)
        if old is None or priority > rank:
            self.events[ref] = event
            self.events_by_priority[ref] = priority
        elif priority == rank and old != event:
            # Same evidence class can contain multiple observations. Contradictory
            # match identities are retained by provider ID and cannot drive a match.
            if (old.sides, old.competition, old.starts) != (sides, competition, starts):
                self.counts["equal_priority_event_conflicts"] += 1
                self.events[ref] = Event(self.sport, ref, None, ((), ()), None)

    def event(self, data, league, priority):
        ref = _ref(data.get("AA"))
        if not ref:
            return
        comp, phase = self.competition(league)
        _, _, gender, _, _ = _competition_title(self.sport, league)
        if self.sport != "tennis" and not gender and comp:
            gender = "M"
        sides = (
            self.participant(data.get("PX"), (data.get("FH") or data.get("AE"), data.get("FJ")),
                             gender, (data.get("FU", ""), data.get("FW", "")), (data.get("WU", ""),)),
            self.participant(data.get("PY"), (data.get("FK") or data.get("AF"), data.get("FL")),
                             gender, (data.get("FV", ""), data.get("FX", "")), (data.get("WV", ""),)),
        )
        seasons = self.seasons.get(league.get("ZE"), set())
        season = next(iter(seasons)) if len(seasons) == 1 else ""
        self.observe(ref, comp, sides, _epoch(data.get("AD") or data.get("ADE")), phase,
                     _round(data.get("ER", "")), season, priority)
        for side, slot in zip(sides, (data.get("JA"), data.get("JB"))):
            if len(side) == 1 and _ref(slot):
                self.event_slots[ref, slot].add(side[0])

    def history(self, data, gender):
        ref = _ref(data.get("KP"))
        if not ref:
            return
        labels = (data.get("KF", "").casefold(), data.get("KH", "").casefold())
        possibilities = self.competition_names.get((labels[1], labels[0]), set())
        # Tennis history omits tour and singles/doubles part of the tournament ID.
        competition = next(iter(possibilities)) if len(possibilities) == 1 and self.sport != "tennis" else None
        if not competition:
            self.unmatched_history_competitions.add(ref)
        sides = (
            self.participant(data.get("UQ"), (data.get("FH") or data.get("KJ"), data.get("FJ")),
                             gender, slugs=(data.get("UE", ""),)),
            self.participant(data.get("UO"), (data.get("FK") or data.get("KK"), data.get("FL")),
                             gender, slugs=(data.get("UG", ""),)),
        )
        # H2H has only a display tournament label, so adding a missing event does
        # not override a main feed observation with stable stage/time/side evidence.
        self.observe(ref, competition, sides, _epoch(data.get("KC")), "", "", "", 10)

    def standings(self, data):
        data_ref = _ref(data.get("TI"))
        if data_ref and data.get("TN"):
            self.participant(data_ref.id, (data["TN"],), _gender(data["TN"]))
        ref = _ref(data.get("LME"))
        if ref and ref not in self.events:
            sides = (
                self.participant(data.get("LMH"), (data.get("LMJ"),), _gender(data.get("LMJ", ""))),
                self.participant(data.get("LMA"), (data.get("LMK"),), _gender(data.get("LMK", ""))),
            )
            self.observe(ref, None, sides, _epoch(data.get("LMC")), "", "", "", 5)

    def players(self, payload, event_ref):
        event = (payload.get("data", {}) or {}).get("findEventById") or {}
        for slot in event.get("eventParticipants") or ():
            lineup = slot.get("lineup") or {}
            players = list(lineup.get("players") or ())
            for section in ("missingPlayers", "unsureMissingPlayers"):
                players.extend(item.get("player") or {} for item in lineup.get(section) or ())
            for player in players:
                provider_id = player.get("participantId")
                name = player.get("name") or player.get("listName") or player.get("fieldName") or ""
                slug = (player.get("participant") or {}).get("url") or ""
                ref = self.record("players", provider_id, name, gender=_gender(player.get("gender") or ""),
                                  kind="athlete", aliases=(player.get("listName") or "", slug.replace("-", " ")))
                if ref:
                    self.player_parents[ref].update(self.event_slots.get((event_ref, slot.get("id")), ()))

    def player_links(self, text):
        for slug, provider_id in PROFILE_LINK.findall(text):
            self.record("players", provider_id, slug.replace("-", " "), kind="athlete")

    def summary(self, text):
        self.player_links(text)
        facilities = dict(re.findall(r"MIT÷(VEN|TWN)¬MIV÷([^¬~]+)", text))
        city = facilities.get("TWN")
        venue = facilities.get("VEN")
        if city:
            self.summary_cities.add(city)
        if venue:
            self.summary_venues.add((venue, city or ""))
        if city or venue:
            self.counts["summaries_with_venue_or_city_labels"] += 1

    def rankings(self, text, gender):
        for raw in text.split("TS÷RW¬"):
            fields = dict(re.findall(r"PT÷([^¬]+)¬PV÷([^¬~]*)¬", raw))
            path = fields.get("PU", "")
            match = PROFILE_LINK.search(path)
            provider_id = fields.get("PI", "")
            if match and match.group(2) == provider_id:
                self.participant(provider_id, (fields.get("PN", ""),), gender,
                                 (fields.get("CN", ""),), (match.group(1),))

    def ingest(self, root: Path):
        self.record("sports", SPORT_IDS[self.sport], self.sport)
        pages = []
        for path in sorted((root / "leagues").glob("*/*.html")):
            text = _text(path)
            season = SEASON_HEADING.search(text)
            tournament = TOURNAMENT_IN_HTML.search(text)
            if season and tournament:
                self.seasons[tournament.group(1)].add(season.group(1).replace("/", "-"))
            sport_id = SPORT_IN_HTML.search(text)
            if sport_id and sport_id.group(1) != SPORT_IDS[self.sport]:
                raise ValueError(f"Flashscore sport ID disagrees with path: {path}")
            pages.extend(unescape(feed) for feed in EMBEDDED_FEED.findall(text))

        catalog = root / "catalog.json"
        if catalog.is_file():
            for league in _json(catalog):
                self.competition(league)
        events = root / "events.json"
        if events.is_file():
            for event in _json(events):
                self.event(event, event.get("league") or {}, 50)

        for path in sorted((root / "leagues").glob("*/*.json")):
            if path.name in {"fixtures.json", "results.json"}:
                for event in _json(path):
                    self.event(event, event.get("league") or {}, 40)
        for path in sorted((root / "matches").glob("*/event.json")):
            event = _json(path)
            self.event(event, event.get("league") or {}, 60)

        daily = sorted(root.glob("daily_*.txt"))
        league_feeds = sorted(path for path in (root / "leagues").glob("*/*.txt")
                              if path.stem.startswith(("results_", "fixtures_")))
        for path in daily + league_feeds:
            self.raw(_text(path), 30)
        for page in pages:
            self.raw(page, 30)

        for path in sorted((root / "matches").glob("*/history.json")):
            event_ref = _ref(path.parent.name)
            match = self.events.get(event_ref)
            gender = ""
            if match and (record := self.records.get(("competitions", match.competition))):
                gender = record.gender
            for observation in _json(path):
                self.history(observation, gender)
        for path in sorted((root / "leagues").glob("*/standings.txt")):
            for row in _text(path).split("~"):
                if row.startswith(("TR÷", "LMS÷")):
                    self.standings(_fields(row))

        for path in sorted((root / "matches").glob("*/*")):
            if path.name in {"lineups.json", "missing_players.json"}:
                self.players(_json(path), _ref(path.parent.name))
            elif path.name == "player_statistics.raw":
                self.player_links(_text(path))
            elif path.name == "summary.txt":
                self.summary(_text(path))
            elif path.name == "state.txt" and (ref := _ref(path.parent.name)) and ref not in self.events:
                self.observe(ref, None, ((), ()), _epoch(_fields(_text(path)).get("DC")), "", "", "", 0)
        for path in sorted((root / "rankings").glob("*.raw")):
            gender = {"atp": "M", "wta": "W"}.get(path.stem, "")
            self.rankings(_text(path), gender)

    def identity_records(self):
        for record in self.records.values():
            parents = self.player_parents.get(record.ref)
            if record.section == "players" and parents and len(parents) == 1:
                record = replace(record, parent=next(iter(parents)))
            yield record

    def raw(self, text, priority):
        for league, event in _raw_feed(text):
            if event is None:
                self.competition(league)
            else:
                self.event(event, league, priority)

    def details(self):
        counts = Counter(section for section, _ in self.records)
        counts.update(self.counts)
        counts.update({
            "matches": len(self.events),
            "observed_season_ids_with_labels": len(self.seasons),
            "observed_stage_ids": len(self.stages),
            "city_labels_without_ids": len(self.summary_cities),
            "venue_city_labels_without_ids": len(self.summary_venues),
            "incomplete_event_evidence": sum(not event.competition or not event.starts or not all(event.sides)
                                             for event in self.events.values()),
            "players_with_unique_observed_team": sum(len(parents) == 1 for parents in self.player_parents.values()),
        })
        return dict(counts)


def parse_flashscore(archive: Path) -> Feed:
    with archive_tree(archive, SOURCE) as tree:
        manifests = {}
        for path in sorted(tree.rglob("manifest.json")):
            data = _json(path)
            if data.get("source") == SOURCE:
                manifests[path.parent] = data
        roots = sorted(manifests)
        if not roots and any((tree / sport).is_dir() for sport in SPORT_IDS):
            roots = [tree]
        if not roots:
            raise ValueError("No Flashscore collection snapshot found")
        feeds = {sport: _SportFeed(sport) for sport in SPORT_IDS}
        for root in roots:
            for sport, feed in feeds.items():
                if (root / sport).is_dir():
                    feed.ingest(root / sport)
        records = [record for feed in feeds.values() for record in feed.identity_records()]
        events = [event for feed in feeds.values() for event in feed.events.values()]
        details = {sport: feed.details() for sport, feed in feeds.items()}
        details["manifests"] = [_manifest_summary(data) for data in manifests.values()]
        return Feed(records, events, details)


def _manifest_summary(manifest):
    coverage = {}
    for sport, data in manifest.get("coverage", {}).items():
        tournaments = data.get("tournaments", [])
        summary = {"tournaments_requested": len(tournaments)}
        for feed in ("fixtures", "results"):
            reported = [tournament[feed] for tournament in tournaments if feed in tournament]
            summary[feed] = {
                "tournaments_with_manifest_counts": len(reported),
                "expected": sum(entry["expected"] for entry in reported if isinstance(entry.get("expected"), int)),
                "received": sum(entry["received"] for entry in reported if isinstance(entry.get("received"), int)),
            }
        coverage[sport] = summary
    return {
        "complete_run": manifest.get("complete_run"),
        "full_tz_coverage_verified": manifest.get("full_tz_coverage_verified"),
        "request_status_counts": dict(Counter(str(request.get("http")) for request in manifest.get("requests", []))),
        "recorded_errors": len(manifest.get("errors", [])),
        "collector_coverage": coverage,
    }
