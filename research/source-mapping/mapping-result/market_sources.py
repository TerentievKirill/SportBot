"""Extract bookmaker market and selection type keys from collector archives.

The keys identify definitions observed in the archived feeds. Odds, lines,
specifier values and event IDs remain with the event-level observation. A
verified Settlement profile is required before different books can share a row.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Mapping

from archive_inputs import archive_tree
from markets import Market, Selection, Settlement, match_markets
from winline_binary import decode_events


SPORTS = {
    "olimpbet": {100: "football", 103: "hockey", 102: "basketball", 101: "tennis", 104: "volleyball"},
    "winline": {149: "football", 102: "hockey", 10: "basketball", 167: "tennis", 172: "volleyball"},
    "xbet": {1: "football", 2: "hockey", 3: "basketball", 4: "tennis", 6: "volleyball"},
}


def source_key(*parts):
    """Encode a provider-native composite key as one reversible JSON string."""
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def olimpbet_market_key(sport_id, event_type_id, market):
    return (
        sport_id, event_type_id, market["marketId"], market.get("originalCategoryId"),
    )


def winline_market_key(sport_id, market):
    return sport_id, market["id"]


def xbet_market_key(sport_id, game, group):
    return (
        sport_id, game.get("gameTypeId"), game.get("period"),
        group["groupId"], group.get("shortGroupId"), group.get("groupRuleId"),
    )


@dataclass(frozen=True)
class VerifiedMarket:
    family: str
    settlement: Settlement
    outcomes: Mapping[str, str]


class _Inventory:
    def __init__(self, provider):
        self.provider = provider
        self.markets = defaultdict(set)
        self.count = Counter()

    def market(self, key):
        self.count["market_occurrences"] += 1
        self.markets[key]
        return key

    def outcome(self, market, *outcome):
        self.count["outcome_occurrences"] += 1
        self.markets[market].add(outcome)

    def observations(self, profiles):
        for market, outcomes in sorted(self.markets.items(), key=lambda item: source_key(*item[0])):
            market_id = source_key(*market)
            profile = profiles.get((self.provider, market_id))
            selections = []
            for outcome in sorted(outcomes, key=lambda key: source_key(*key)):
                outcome_id = source_key(*market, *outcome)
                contract = profile.outcomes.get(outcome_id) if profile else None
                selections.append(Selection(outcome_id, contract))
            yield Market(
                self.provider, market_id, SPORTS[self.provider][market[0]],
                profile.family if profile else None,
                profile.settlement if profile else None,
                tuple(selections),
            )

    def statistics(self):
        return {
            "market_keys": len(self.markets),
            "outcome_keys": sum(map(len, self.markets.values())),
            **dict(sorted(self.count.items())),
        }


def _read(path):
    with path.open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def _optional(path, empty):
    return _read(path) if path.is_file() else empty


def _sport_runs(root, provider):
    runs = {
        path.parent
        for path in root.rglob("events.json")
        if path.parent == root or path.parent.parent.name == provider
    }
    if not runs:
        raise ValueError(f"No {provider} collector run with events.json under {root}")
    if provider == "olimpbet":
        return [max(
            runs,
            key=lambda folder: (sum(path.stat().st_size for path in folder.rglob("*") if path.is_file()), folder.name),
        )]
    return sorted(runs)


def _cards(run, store):
    for file in sorted((run / "matches").glob("*.json")):
        store.count["card_files"] += 1
        yield _read(file)


def _walk_sports(items):
    for section in items:
        yield from section.get("sports") or []


def _walk_ligas(ligas):
    for liga in ligas:
        yield liga
        yield from _walk_ligas(liga.get("subLigas") or [])


def _xbet_sports(run, store):
    options = defaultdict(set)
    for listing in sorted((run / "events").glob("*.json")):
        store.count["event_listing_files"] += 1
        for sport in _walk_sports(_read(listing)):
            sport_id = sport.get("id")
            if sport_id not in SPORTS["xbet"]:
                continue
            for liga in _walk_ligas(sport.get("ligas") or []):
                for game in liga.get("games") or []:
                    if game.get("id") is not None:
                        options[game["id"]].add(sport_id)
    return {key: next(iter(values)) for key, values in options.items() if len(values) == 1}


def _read_xbet_dictionary(run):
    groups = defaultdict(set)
    files = sorted((run / "dictionaries").glob("part-*.json"))
    for file in files:
        for page in _read(file).values():
            for group_id, definition in page.items():
                groups[int(group_id)].update(map(int, (definition.get("M") or {})))
    return groups, len(files)


def _load_xbet(run, store):
    sports = _xbet_sports(run, store)
    dictionary, parts = _read_xbet_dictionary(run)
    store.count["dictionary_files"] += parts
    store.count["dictionary_market_types"] += len(dictionary)
    store.count["dictionary_outcome_types"] += sum(map(len, dictionary.values()))
    cards = _cards(run, store)
    for event in cards:
        event_id = event.get("id")
        if event_id not in sports:
            store.count["card_sport_unknown"] += 1
            continue
        sport = sports[event_id]
        for game in (event, *(event.get("subGamesForMainGame") or [])):
            for group in game.get("eventGroups") or []:
                market = store.market(xbet_market_key(sport, game, group))
                defined = dictionary.get(group["groupId"])
                store.count["market_missing_dictionary"] += defined is None
                for choices in group.get("events") or []:
                    for outcome in choices:
                        outcome_type = outcome["type"]
                        store.outcome(market, outcome_type, outcome.get("ruleId"))
                        store.count["outcome_missing_dictionary"] += defined is None or outcome_type not in defined
                        store.count["outcome_with_rule_code"] += outcome.get("ruleId") is not None
                store.count["market_with_rule_code"] += group.get("groupRuleId") is not None


def _winline_events(run, store):
    binary = run / "winline-events.bin"
    if binary.is_file():
        for event in decode_events(binary.read_bytes(), include_markets=True):
            yield "binary", event
    else:
        for event in _read(run / "events.json"):
            yield "events_json", event
    for card in _cards(run, store):
        for event in card:
            yield "card", event


def _load_winline(run, store):
    catalog = _optional(run / "catalog.json", {})
    cyber = {
        category["id"]
        for category in catalog.get("categories", [])
        if "кибер" in category.get("name", "").casefold()
    }
    dictionaries = run / "dictionaries"
    table = _optional(dictionaries / "marketbook.json", {}).get("marketTable", {})
    outcome_dictionary = {
        selection["id"]
        for page in sorted(dictionaries.glob("outcomes-*.json"))
        for selection in _read(page)["rows"]
    }
    store.count["dictionary_market_types"] += len(table)
    store.count["dictionary_outcome_types"] += len(outcome_dictionary)
    for origin, event in _winline_events(run, store):
        sport = event.get("sport_id")
        if sport not in SPORTS["winline"] or event.get("category_id") in cyber:
            continue
        store.count[f"{origin}_events"] += 1
        for market in event.get("markets") or []:
            store.count[f"{origin}_market_occurrences"] += 1
            key = store.market(winline_market_key(sport, market))
            store.count["market_missing_dictionary"] += str(market["id"]) not in table
            for outcome in market.get("outcomes") or []:
                store.count[f"{origin}_outcome_occurrences"] += 1
                outcome_type = outcome["id"]
                store.outcome(key, outcome_type)
                store.count["outcome_missing_dictionary"] += outcome_type not in outcome_dictionary


def _olimpbet_dictionaries(run, store):
    dictionaries = run / "dictionaries"
    markets = _optional(dictionaries / "markets.json", {}).get("items", [])
    virtual_categories = _optional(dictionaries / "virtual-categories.json", {}).get("items", [])
    known = {
        market["id"]: {outcome["id"] for outcome in market["orderedOutcomeTypes"]}
        for market in markets
    }
    virtual = {
        variant["id"]: variant["filteredBy"]["marketId"]
        for category in virtual_categories
        for variant in category["orderedVirtualMarkets"]
    }
    store.count["dictionary_market_types"] += len(known)
    store.count["dictionary_outcome_types"] += sum(map(len, known.values()))
    store.count["dictionary_virtual_markets"] += len(virtual)
    store.count["dictionary_descriptions"] += sum(bool(row.get("description")) for row in virtual_categories)
    return known, virtual


def _olimpbet_events(run, store):
    for event in _read(run / "events.json"):
        yield "events_json", event
    for event in _cards(run, store):
        yield "card", event


def _load_olimpbet(run, store):
    dictionary, virtual = _olimpbet_dictionaries(run, store)
    for origin, event in _olimpbet_events(run, store):
        sport = (event.get("tournament") or {}).get("sportId")
        if sport not in SPORTS["olimpbet"]:
            continue
        store.count[f"{origin}_events"] += 1
        for game in (event, *(event.get("linkedEvents") or [])):
            event_type = (game.get("eventType") or {}).get("id")
            for market in (game.get("probabilities") or {}).get("markets") or []:
                prefix = olimpbet_market_key(sport, event_type, market)
                defined = dictionary.get(market["marketId"])
                store.count["market_missing_dictionary"] += defined is None
                seen = set()
                for outcome in market.get("probabilities") or []:
                    variant = outcome.get("virtualMarketId")
                    key = (*prefix, variant)
                    if key not in seen:
                        store.market(key)
                        seen.add(key)
                        store.count[f"{origin}_market_occurrences"] += 1
                    outcome_type = outcome["outcomeTypeId"]
                    store.outcome(key, outcome_type)
                    store.count[f"{origin}_outcome_occurrences"] += 1
                    store.count["outcome_missing_dictionary"] += defined is None or outcome_type not in defined
                    store.count["outcome_without_virtual_id"] += variant is None
                    store.count["outcome_virtual_mismatch"] += variant is not None and virtual.get(variant) != market["marketId"]
                if not seen:
                    store.market((*prefix, None))
                    store.count[f"{origin}_market_occurrences"] += 1


_LOADERS = {"olimpbet": _load_olimpbet, "winline": _load_winline, "xbet": _load_xbet}


def load_market_mappings(paths, *, profiles=None):
    """Build ID-only mapping sections and separate archive evidence counts.

    Paths maps each provided bookmaker to a ZIP or an extracted directory.
    profiles is an optional mapping of (provider, source market key) to an
    independently verified VerifiedMarket. The supplied archives lack matching
    settlement profiles between books, so their unresolved keys remain single.
    """
    provider_counts = {}
    observations = []
    for provider, loader in _LOADERS.items():
        if provider not in paths:
            continue
        store = _Inventory(provider)
        with archive_tree(Path(paths[provider]), provider) as root:
            runs = _sport_runs(root, provider)
            for run in runs:
                loader(run, store)
        observations.extend(store.observations(profiles or {}))
        provider_counts[provider] = {"runs": [run.name for run in runs], **store.statistics()}

    mapping = match_markets(observations)
    for rows in mapping.values():
        for row in rows:
            provider = next(provider for provider in _LOADERS if row[provider])
            native_sport = json.loads(row[provider][0])[0]
            row["sport"] = SPORTS[provider][native_sport]
    return mapping, provider_counts
