"""Resolve entity identities using supplier metadata and corroborating fixtures."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta, timezone
from itertools import combinations
from typing import Iterable

from model import Event, Record
from names import cross_script_equal, normalize_name, transliterated_name
from resolver import DEFAULT_TOLERANCE, Match, Ref, match_events


SPORTS = ("football", "hockey", "basketball", "volleyball", "tennis")


class Groups:
    def __init__(self, refs: Iterable[Ref]):
        self.lookup = {ref: frozenset({ref}) for ref in refs}
        self.accepted = Counter()
        self.ambiguous = Counter()

    def groups(self):
        return sorted(set(self.lookup.values()), key=min)

    def canonical(self, ref: Ref | None) -> Ref | None:
        group = self.lookup.get(ref)
        return min(group) if group else None

    def reviewed(self, refs: Iterable[Ref], reason: str) -> None:
        groups = {self.lookup[ref] for ref in refs if ref in self.lookup}
        if len(groups) > 1:
            self._merge(groups, reason)

    def _merge(self, groups: set[frozenset[Ref]], reason: str) -> None:
        merged = frozenset().union(*groups)
        self.lookup.update(dict.fromkeys(merged, merged))
        self.accepted[reason] += len(groups) - 1

    def corroborated(self, pairs, reason: str, compatible=lambda left, right: True, *, clique=False):
        neighbors = defaultdict(set)
        for first, second in pairs:
            left, right = self.lookup.get(first), self.lookup.get(second)
            if not left or not right or left == right:
                continue
            if {ref.source for ref in left} & {ref.source for ref in right}:
                continue
            if any(not compatible(a, b) for a in left for b in right):
                continue
            neighbors[left].add(right)
            neighbors[right].add(left)

        unprocessed = set(neighbors)
        for start in sorted(neighbors, key=min):
            if start not in unprocessed:
                continue
            component = {start}
            pending = [start]
            unprocessed.remove(start)
            while pending:
                found = neighbors[pending.pop()] & unprocessed
                unprocessed.difference_update(found)
                component.update(found)
                pending.extend(found)
            providers = [source for group in component for source in {ref.source for ref in group}]
            complete = all(len(neighbors[group]) == len(component) - 1 for group in component)
            agrees = all(compatible(a, b) for left, right in combinations(component, 2) for a in left for b in right)
            if len(set(providers)) == len(providers) and agrees and (not clique or complete):
                self._merge(component, reason)
            else:
                self.ambiguous[reason] += len(component)


def unique_records(records: Iterable[Record]) -> dict[Ref, Record]:
    """Combine aliases in repeat observations of a single native record."""
    from dataclasses import replace

    buckets = defaultdict(list)
    for record in records:
        buckets[record.ref].append(record)
    result = {}
    for ref, rows in buckets.items():
        other = min(rows, key=lambda row: (not bool(row.name), row.name))
        fields = {}
        for field in ("country", "gender", "kind", "parent", "season", "phase", "members", "dob"):
            values = {getattr(row, field) for row in rows if getattr(row, field)}
            if len(values) == 1:
                fields[field] = values.pop()
            elif len(values) > 1:
                fields[field] = {"parent": None, "members": ()}.get(field, "")
        fields["aliases"] = tuple(sorted({name for row in rows for name in (row.name, *row.aliases)} - {"", other.name}))
        fields["external_ids"] = tuple(sorted({key for row in rows for key in row.external_ids}))
        fields["observed_events"] = tuple(sorted({ref for row in rows for ref in row.observed_events}))
        result[ref] = replace(other, **fields)
    return result


def _pairs_by_key(index):
    return {
        tuple(sorted((left, right)))
        for bucket in index.values()
        for left, right in combinations(sorted(set(bucket)), 2)
        if left.source != right.source
    }


def _external_pairs(records):
    index = defaultdict(list)
    for record in records:
        for key in record.external_ids:
            index[key].append(record.ref)
    return _pairs_by_key({
        key: refs for key, refs in index.items()
        if len({ref.source for ref in set(refs)}) == len(set(refs))
    })


def _gender(value: str) -> str:
    normalized = normalize_name(value)
    if normalized in {"m", "men", "male", "м", "мужчины", "муж"}:
        return "m"
    if normalized in {"w", "women", "female", "ж", "женщины", "жен"}:
        return "w"
    return normalized


def _compatible(left: Record, right: Record, *, country=False) -> bool:
    genders = (_gender(left.gender), _gender(right.gender))
    if all(genders) and genders[0] != genders[1]:
        return False
    for first, second in ((left.dob, right.dob), (left.season, right.season)):
        if first and second and first != second:
            return False
    if country:
        countries = tuple(normalize_name(record.country) for record in (left, right))
        if all(countries) and countries[0] != countries[1]:
            return False
    return bool(left.members) == bool(right.members) or not (left.members and right.kind == "athlete" or right.members and left.kind == "athlete")


def _name_keys(record: Record) -> set[str]:
    names = {normalize_name(value) for value in (record.name, *record.aliases)} - {""}
    keys = set(names)
    if record.section == "participants" and record.sport != "tennis":
        affixes = {"fc", "fk", "фк", "hc", "hk", "хк", "bc", "бк", "vc", "вк"}
        for name in names:
            parts = name.split()
            if len(parts) >= 2:
                if parts[0] in affixes:
                    keys.add(" ".join(parts[1:]))
                if parts[-1] in affixes:
                    keys.add(" ".join(parts[:-1]))
    return keys


def _names_agree(left: set[str], right: set[str]) -> bool:
    return bool(left & right) or any(cross_script_equal(a, b) for a in left for b in right)


def event_pairs(events: Iterable[Event], key, tolerance=DEFAULT_TOLERANCE):
    buckets = defaultdict(list)
    for event in events:
        index = key(event)
        if index is not None and event.starts is not None:
            buckets[index].append((event.starts.astimezone(timezone.utc), event.ref, event))
    for bucket in buckets.values():
        bucket.sort(key=lambda row: row[:2])
        for position, (start, _, first) in enumerate(bucket):
            for second_position in range(position + 1, len(bucket)):
                other_start, _, second = bucket[second_position]
                if other_start - start > tolerance:
                    break
                if first.ref.source != second.ref.source and _event_context_agrees(first, second):
                    yield first, second


def _event_context_agrees(first: Event, second: Event) -> bool:
    return not any(
        a and b and a != b
        for a, b in ((first.season, second.season), (first.phase, second.phase), (first.round, second.round))
    )


def _side_refs(side, records):
    if len(side) == 1 and side[0] in records and records[side[0]].members:
        return records[side[0]].members
    return side


def _permutations(first: Event, second: Event, records, agree):
    """Return independently compatible orientations and ordered constituent pairs."""
    orientations = []
    for sides in (second.sides, tuple(reversed(second.sides))):
        evidence = []
        for first_side, second_side in zip(first.sides, sides, strict=True):
            left = _side_refs(first_side, records)
            right = _side_refs(second_side, records)
            if not left or len(left) != len(right) or len(left) > 2:
                break
            orders = [right] if len(right) == 1 else [right, tuple(reversed(right))]
            solutions = [tuple(zip(left, ordered, strict=True)) for ordered in orders if all(agree(a, b) for a, b in zip(left, ordered, strict=True))]
            if len(solutions) != 1:
                break
            evidence.extend(solutions[0])
        else:
            orientations.append(evidence)
    return orientations


def competition_groups(
    records: dict[Ref, Record], participants: dict[Ref, Record], events: list[Event],
    reviewed: Iterable[tuple[Ref, ...]], tolerance: timedelta,
) -> Groups:
    groups = Groups(records)
    for row in reviewed:
        groups.reviewed(row, "reviewed_catalog")

    compatible = lambda a, b: _compatible(records[a], records[b])
    groups.corroborated(_external_pairs(records.values()), "shared_competition_id", compatible)
    matches = {row.ref: row for row in events}
    corroborated = defaultdict(set)
    for a, b in _external_pairs(events):
        first, second = matches[a], matches[b]
        if first.competition in records and second.competition in records:
            corroborated[(first.competition, second.competition)].add((a, b))
    groups.corroborated(
        (pair for pair, fixture_ids in corroborated.items() if len(fixture_ids) >= 2),
        "shared_fixture_ids", compatible,
    )

    known = defaultdict(list)
    for record in records.values():
        if record.country and record.gender and record.name:
            key = normalize_name(record.country), _gender(record.gender), normalize_name(record.name)
            known[key].append(record.ref)
    groups.corroborated(_pairs_by_key(known), "same_catalog_scope_and_name", compatible)

    names = {ref: _name_keys(record) for ref, record in participants.items()}
    fixture_pairs = defaultdict(set)
    for first, second in event_pairs(events, lambda event: event.sport, tolerance):
        a, b = first.competition, second.competition
        if a not in records or b not in records or groups.canonical(a) == groups.canonical(b):
            continue
        if not compatible(a, b):
            continue
        same_scope = normalize_name(records[a].country) == normalize_name(records[b].country) and bool(records[a].country)
        same_name = _names_agree(_name_keys(records[a]), _name_keys(records[b]))
        if not (same_scope or same_name):
            continue
        orientations = _permutations(first, second, participants, lambda x, y: _names_agree(names.get(x, set()), names.get(y, set())))
        if len(orientations) == 1:
            first_sides = tuple(sorted(ref for side in first.sides for ref in side))
            second_sides = tuple(sorted(ref for side in second.sides for ref in side))
            proof = (first_sides, second_sides) if a < b else (second_sides, first_sides)
            fixture_pairs[tuple(sorted((a, b)))].add(proof)
    groups.corroborated(
        (pair for pair, proof in fixture_pairs.items() if len(proof) >= 2),
        "independent_fixture_pairs", compatible,
    )
    return groups


def participant_groups(records: dict[Ref, Record], events: list[Event], competitions: Groups, tolerance: timedelta, reviewed=()) -> Groups:
    groups = Groups(records)
    names = {ref: _name_keys(record) for ref, record in records.items()}
    compatible = lambda a, b: _compatible(records[a], records[b])
    for row in reviewed:
        found = [ref for ref in row if ref in records]
        if any(not compatible(a, b) for a, b in combinations(found, 2)):
            raise ValueError(f"Reviewed participant rule contradicts observed identity: {found!r}")
        groups.reviewed(found, "reviewed_participant")
    groups.corroborated(_external_pairs(records.values()), "shared_participant_id", compatible)

    def agree(a, b):
        return a in records and b in records and compatible(a, b) and (
            groups.canonical(a) == groups.canonical(b) or _names_agree(names[a], names[b])
        )

    event_lookup = {event.ref: event for event in events}
    pairs = set()
    for left, right in _external_pairs(events):
        first, second = event_lookup[left], event_lookup[right]
        if first.starts is not None and second.starts is not None and abs(first.starts - second.starts) > tolerance:
            continue
        orientations = _permutations(first, second, records, agree)
        if len(orientations) == 1:
            pairs.update(orientations[0])
            continue
        # A shared fixture ID plus exactly one recognized team resolves the other side.
        if not all(len(side) == 1 for side in (*first.sides, *second.sides)):
            continue
        side_orders = (second.sides, tuple(reversed(second.sides)))
        candidates = [
            tuple((a[0], b[0]) for a, b in zip(first.sides, order, strict=True))
            for order in side_orders
        ]
        possible = [
            pair for pair in candidates if any(agree(a, b) for a, b in pair)
            and all(a in records and b in records and compatible(a, b) for a, b in pair)
        ]
        if len(possible) == 1:
            pairs.update(possible[0])
    groups.corroborated(pairs, "shared_fixture_id_and_orientation", compatible)

    membership = defaultdict(set)
    for event in events:
        competition = competitions.canonical(event.competition)
        if competition is None:
            continue
        for side in event.sides:
            for ref in set(side) | set(_side_refs(side, records)):
                if ref in records:
                    membership[ref].add(competition)

    catalog = defaultdict(list)
    for ref, competition_refs in membership.items():
        for competition in competition_refs:
            if len(competitions.lookup[competition]) > 1:
                for name in names[ref]:
                    catalog[(competition, name)].append(ref)
    groups.corroborated(_pairs_by_key(catalog), "same_name_in_verified_competition", compatible)

    event_candidates = list(event_pairs(events, lambda row: competitions.canonical(row.competition), tolerance))
    for _ in range(2):
        matches = []
        by_provider = Counter()
        for first, second in event_candidates:
            orientations = _permutations(first, second, records, agree)
            if len(orientations) == 1:
                matches.append((first, second, orientations[0]))
                by_provider[(first.ref, second.ref.source)] += 1
                by_provider[(second.ref, first.ref.source)] += 1
        candidates = {
            pair for first, second, matched in matches
            if by_provider[(first.ref, second.ref.source)] == by_provider[(second.ref, first.ref.source)] == 1
            for pair in matched
        }
        groups.corroborated(candidates, "unique_fixture_both_sides", compatible)
    return groups


def _persistent_team(record: Record, events: dict[Ref, Event], participants: Groups) -> Ref | None:
    opponents = set()
    for ref in record.observed_events:
        event = events.get(ref)
        if event is None or not all(len(side) == 1 for side in event.sides):
            return None
        field = frozenset(side[0] for side in event.sides)
        if len(field) != 2 or not all(team in participants.lookup for team in field):
            return None
        opponents.add(field)
    if len(opponents) < 2:
        return None
    persistent = frozenset.intersection(*opponents)
    return participants.canonical(next(iter(persistent))) if len(persistent) == 1 else None


def accessory_groups(records: dict[Ref, Record], participants: Groups | None, events=()) -> Groups:
    groups = Groups(records)
    compatible = lambda a, b: _compatible(records[a], records[b])
    groups.corroborated(_external_pairs(records.values()), "shared_external_id", compatible)
    index = defaultdict(list)
    team_index = defaultdict(list)
    by_event = {event.ref: event for event in events}
    for record in records.values():
        if not record.name:
            continue
        if record.section == "players":
            team = participants.canonical(record.parent) if participants is not None else None
            if team is None and participants is not None and record.observed_events:
                team = _persistent_team(record, by_event, participants)
            for name in _name_keys(record):
                tokens = name.split()
                if len(tokens) < 2 or any(len(part) < 2 for part in tokens):
                    continue
                full_name = tuple(sorted(tokens))
                if record.dob:
                    index[("player", full_name, record.dob)].append(record.ref)
                if team is not None:
                    romanized = transliterated_name(name)
                    team_index[("team", team, full_name)].append(record.ref)
                    if romanized:
                        team_index[("romanized", team, tuple(sorted(romanized.split())))].append(record.ref)
        if record.section in {"venues", "cities"} and record.country:
            parent = participants.canonical(record.parent) if participants is not None else None
            if record.section == "cities" or parent is not None:
                index[(normalize_name(record.name), normalize_name(record.country), parent)].append(record.ref)
    groups.corroborated(_pairs_by_key(index), "name_and_independent_metadata", compatible)
    groups.corroborated(_pairs_by_key(team_index), "full_name_and_verified_team", compatible)
    return groups


def event_groups(events: list[Event], records: dict[Ref, Record], competitions: Groups, participants: Groups, tolerance: timedelta) -> Groups:
    by_ref = {event.ref: event for event in events}
    if len(by_ref) != len(events):
        raise ValueError("Provider supplied duplicate event IDs after normalization")
    groups = Groups(by_ref)

    def compatible(first_ref, second_ref):
        first, second = by_ref[first_ref], by_ref[second_ref]
        return _event_context_agrees(first, second) and (
            first.starts is None or second.starts is None or
            abs(first.starts.astimezone(timezone.utc) - second.starts.astimezone(timezone.utc)) <= tolerance
        )

    groups.corroborated(_external_pairs(events), "shared_match_id", compatible, clique=True)
    normalized = []
    for event in events:
        if event.competition is None or event.starts is None:
            continue
        sides = tuple(_side_refs(side, records) for side in event.sides)
        refs = tuple(ref for side in sides for ref in side)
        if not all(sides) or len(refs) != len(set(refs)):
            continue
        normalized.append(Match(event.ref, event.competition, sides, event.starts, event.phase, event.round, event.season))
    competition_lookup = {ref: min(group) for ref, group in competitions.lookup.items()}
    participant_lookup = {ref: min(group) for ref, group in participants.lookup.items()}
    time_groups = match_events(normalized, competition_lookup, participant_lookup, tolerance)
    groups.corroborated(
        (pair for group in time_groups for pair in combinations(sorted(group), 2)),
        "competition_participants_kickoff", compatible, clique=True,
    )
    return groups
