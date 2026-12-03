"""Build and validate an ID-only sports directory from four offline archives."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile

from audit_mapping import compare_edges, inspect_mapping
from identity import SPORTS, accessory_groups, competition_groups, event_groups, participant_groups, unique_records
from model import Feed
from resolver import SECTIONS, SOURCES, Ref, empty_mapping, mapping_rows


def load_json(path: Path):
    with path.open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def load_rules(path: Path | None):
    by_sport = defaultdict(list)
    used = set()
    for row in load_json(path) if path else []:
        sport = row["sport"]
        if sport not in SPORTS or not row.get("evidence"):
            raise ValueError(f"Rule needs a supported sport and evidence: {row!r}")
        refs = tuple(Ref(source, code) for source in SOURCES for code in row.get(source, ()))
        keys = {(sport, ref) for ref in refs}
        if len(refs) < 2 or keys & used or len(keys) != len(refs):
            raise ValueError(f"Duplicate or incomplete rule: {row!r}")
        used.update(keys)
        by_sport[sport].append(refs)
    return by_sport


def prior_scopes(previous):
    scopes = defaultdict(dict)
    for section, rows in previous.items():
        if section not in SECTIONS:
            raise ValueError(f"Unexpected prior section: {section!r}")
        for row in rows:
            scope = scopes[section, row.get("sport", "")]
            for source in SOURCES:
                for native_id in row[source]:
                    ref = Ref(source, native_id)
                    if ref in scope:
                        raise ValueError(f"Prior mapping reuses a native ID: {ref!r}")
                    scope[ref] = row["id"]
    return scopes


def summarize(mapping):
    statistics = {}
    for section, rows in mapping.items():
        by_count = Counter(sum(bool(row[source]) for source in SOURCES) for row in rows)
        actual = Counter(row.get("sport", "unscoped") for row in rows if sum(bool(row[s]) for s in SOURCES) > 1)
        statistics[section] = {
            "entities": len(rows),
            "linked_entities": len(rows) - by_count[1],
            "groups_by_provider_count": {str(size): by_count[size] for size in range(1, 5)},
            "native_ids_by_provider": {source: sum(len(row[source]) for row in rows) for source in SOURCES},
            "linked_entities_by_sport": {sport: actual[sport] for sport in (*SPORTS, "unscoped") if actual[sport]},
        }
    return statistics


def fixture_checks(mapping, feeds, tolerance):
    observations = {(event.sport, event.ref): event for feed in feeds for event in feed.events}
    windows = Counter()
    maximum = timedelta()
    for row in mapping["matches"]:
        records = [
            observations[row["sport"], Ref(source, native_id)]
            for source in SOURCES for native_id in row[source]
        ]
        if len(records) < 2:
            continue
        if len({record.ref.source for record in records}) != len(records):
            raise ValueError(f"Fixture group repeats a provider: {row['id']!r}")
        starts = sorted(record.starts.astimezone(timezone.utc) for record in records if record.starts is not None)
        if len(starts) != len(records):
            windows["partial_kickoff_evidence"] += 1
        if len(starts) < 2:
            continue
        span = starts[-1] - starts[0]
        if span > tolerance:
            raise ValueError(f"Fixture group exceeds the configured tolerance: {row['id']!r}")
        maximum = max(maximum, span)
        if not span:
            windows["same_kickoff"] += 1
        elif span <= timedelta(minutes=30):
            windows["within_30_minutes"] += 1
        elif span <= timedelta(hours=1):
            windows["within_60_minutes"] += 1
        else:
            windows["over_60_minutes"] += 1
    return {"max_kickoff_span_seconds": maximum.total_seconds(), "kickoff_spans": dict(windows)}


def archive_hashes(paths):
    result = {}
    for source, path in paths.items():
        if path.is_file():
            with path.open("rb") as stream:
                result[source] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def validate(mapping, expected):
    used = set()
    for section, rows in mapping.items():
        for row in rows:
            scope = row.get("sport", "")
            if set(row) - {"id", "sport", *SOURCES} or not row["id"]:
                raise ValueError(f"Invalid directory row in {section}: {row!r}")
            if row["id"] in used:
                raise ValueError(f"Repeated internal ID: {row['id']!r}")
            used.add(row["id"])
            if not any(row[source] for source in SOURCES):
                raise ValueError(f"Empty identity group in {section}: {row!r}")
            for source in SOURCES:
                for identifier in row[source]:
                    ref = Ref(source, identifier)
                    key = (section, scope, ref)
                    if key not in expected:
                        raise ValueError(f"Unexpected or repeated source ID: {key!r}")
                    expected.remove(key)
    if expected:
        raise ValueError(f"Directory omitted {len(expected)} source IDs")


def build(feeds: list[Feed], competition_rules, participant_rules, tolerance, previous=None, market_rows=None):
    mapping = empty_mapping()
    evidence = {}
    expected = set()
    scopes = prior_scopes(previous or {})
    observations = defaultdict(list)
    events = defaultdict(list)
    for feed in feeds:
        for record in feed.records:
            observations[record.section, record.sport].append(record)
        for event in feed.events:
            events[event.sport].append(event)

    def store(section, sport, groups):
        mapping[section].extend(mapping_rows(section, sport, groups.groups(), scopes[section, sport]))
        evidence.setdefault(section, {})[sport] = {
            "accepted_merges": dict(groups.accepted), "ambiguous_candidates": dict(groups.ambiguous),
        }
        expected.update((section, sport, ref) for ref in groups.lookup)

    for sport in SPORTS:
        sports = unique_records(observations["sports", sport])
        if sports:
            row = {"id": sport, **{source: sorted(ref.id for ref in sports if ref.source == source) for source in SOURCES}}
            mapping["sports"].append(row)
            expected.update(("sports", "", ref) for ref in sports)
        competitions = unique_records(observations["competitions", sport])
        participants = unique_records(observations["participants", sport])
        competition_links = competition_groups(competitions, participants, events[sport], competition_rules.get(sport, ()), tolerance)
        participant_links = participant_groups(participants, events[sport], competition_links, tolerance, participant_rules.get(sport, ()))
        store("competitions", sport, competition_links)
        store("participants", sport, participant_links)
        store("matches", sport, event_groups(events[sport], participants, competition_links, participant_links, tolerance))
        store("players", sport, accessory_groups(unique_records(observations["players", sport]), participant_links, events[sport]))

    for sport in (*SPORTS, ""):
        cities = accessory_groups(unique_records(observations["cities", sport]), None)
        venues = accessory_groups(unique_records(observations["venues", sport]), cities)
        store("cities", sport, cities)
        store("venues", sport, venues)

    for section in ("markets", "outcomes"):
        if market_rows is None:
            continue
        market_scopes = defaultdict(list)
        for row in market_rows[section]:
            sport = row.get("sport", "")
            refs = frozenset(Ref(source, native_id) for source in SOURCES for native_id in row[source])
            market_scopes[sport].append(refs)
            expected.update((section, sport, ref) for ref in refs)
        for sport, groups in sorted(market_scopes.items()):
            mapping[section].extend(mapping_rows(section, sport, groups, scopes[section, sport]))

    supported = {(section, sport) for section in SECTIONS for sport in SPORTS}
    supported.update({("venues", ""), ("cities", "")})
    if set(key for key, rows in observations.items() if rows) - supported or set(events) - set(SPORTS):
        raise ValueError("Unexpected normalized entity category or sport")
    for key in mapping:
        mapping[key].sort(key=lambda row: (row.get("sport", ""), row["id"]))
    validate(mapping, expected)
    return mapping, evidence


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for source in SOURCES:
        parser.add_argument(f"--{source}", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--stats", required=True, type=Path)
    parser.add_argument("--example", type=Path, help="Only compare against the example after resolution")
    parser.add_argument("--previous", type=Path, help="Prior verified output for persistent IDs")
    parser.add_argument("--tolerance-minutes", type=int, default=120)
    here = Path(__file__).resolve().parent
    parser.add_argument("--competition-rules", type=Path, default=here / "competition_rules.json")
    parser.add_argument("--participant-rules", type=Path, default=here / "participant_rules.json")
    args = parser.parse_args(argv)
    if args.tolerance_minutes < 0 or args.output.resolve() == args.stats.resolve():
        parser.error("Choose a nonnegative tolerance and distinct output and report paths")

    from bookmakers import parse_bookmakers
    from flashscore import parse_flashscore
    from market_sources import load_market_mappings

    feed = parse_bookmakers(args.winline, args.xbet, args.olimpbet)
    flashscore = parse_flashscore(args.flashscore)
    market_rows, market_info = load_market_mappings({source: getattr(args, source) for source in SOURCES if source != "flashscore"})
    participant_rules = args.participant_rules if args.participant_rules.exists() else None
    tolerance = timedelta(minutes=args.tolerance_minutes)
    directory, evidence = build(
        [feed, flashscore], load_rules(args.competition_rules), load_rules(participant_rules),
        tolerance, load_json(args.previous) if args.previous else None, market_rows,
    )
    report = {
        "tolerance_minutes": args.tolerance_minutes,
        "counts": summarize(directory),
        "match_validation": fixture_checks(directory, [feed, flashscore], tolerance),
        "evidence": evidence,
        "input_sha256": archive_hashes({source: getattr(args, source) for source in SOURCES}),
        "archives": {"bookmakers": feed.details, "flashscore": flashscore.details, "markets": market_info},
    }
    if args.example:
        example = load_json(args.example)
        audit, _, example_edges = inspect_mapping(example)
        generated_audit, owners, generated_edges = inspect_mapping(directory)
        if generated_audit["errors"]:
            raise ValueError(f"Generated directory did not pass structural audit: {generated_audit['errors']!r}")
        report["example_audit"] = audit
        report["example_comparison"] = compare_edges(example_edges, owners, generated_edges)
    write_json(args.output, directory)
    write_json(args.stats, report)


if __name__ == "__main__":
    main()
