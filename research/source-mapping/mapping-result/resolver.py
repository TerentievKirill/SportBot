"""Conservative entity resolution over normalized, provider-independent records."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import combinations
from typing import Iterable, Mapping
from uuid import UUID, uuid5


SOURCES = ("olimpbet", "winline", "xbet", "flashscore")
SECTIONS = (
    "sports", "competitions", "participants", "matches", "players",
    "venues", "cities", "markets", "outcomes",
)
DEFAULT_TOLERANCE = timedelta(hours=2)
ID_NAMESPACE = UUID("0fe641fb-08a0-4398-853b-b7e3907f3088")


@dataclass(frozen=True, order=True)
class Ref:
    source: str
    id: str

    def __post_init__(self) -> None:
        if self.source not in SOURCES:
            raise ValueError(f"Unknown source: {self.source!r}")
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("Provider IDs must be nonempty strings")


@dataclass(frozen=True)
class Match:
    ref: Ref
    competition: Ref
    sides: tuple[tuple[Ref, ...], tuple[Ref, ...]]
    starts: datetime
    phase: str = ""
    round: str = ""
    season: str = ""

    def __post_init__(self) -> None:
        if self.starts.utcoffset() is None:
            raise ValueError(f"Kickoff needs an explicit timezone: {self.ref!r}")
        if len(self.sides) != 2 or not all(self.sides):
            raise ValueError(f"Expected two nonempty sides: {self.ref!r}")
        competitors = tuple(ref for side in self.sides for ref in side)
        if len(set(competitors)) != len(competitors):
            raise ValueError(f"Repeated competitor: {self.ref!r}")
        if any(ref.source != self.ref.source for ref in (self.competition, *competitors)):
            raise ValueError(f"Match references must use its provider: {self.ref!r}")


def resolve_candidates(
    refs: Iterable[Ref], candidates: Iterable[tuple[Ref, Ref]],
) -> list[frozenset[Ref]]:
    """Merge a connected component only when all pairs agree and providers are unique."""
    neighbors: dict[Ref, set[Ref]] = {ref: set() for ref in refs}
    for first, second in candidates:
        if first.source == second.source:
            raise ValueError("Candidate edges must link distinct providers")
        neighbors[first].add(second)
        neighbors[second].add(first)

    resolved = []
    remaining = set(neighbors)
    for start in sorted(neighbors):
        if start not in remaining:
            continue
        component = {start}
        remaining.remove(start)
        pending = [start]
        while pending:
            new = neighbors[pending.pop()] & remaining
            component.update(new)
            remaining.difference_update(new)
            pending.extend(new)
        complete = all(len(neighbors[ref]) == len(component) - 1 for ref in component)
        if complete and len({ref.source for ref in component}) == len(component):
            resolved.append(frozenset(component))
        else:
            resolved.extend(frozenset({ref}) for ref in sorted(component))
    return resolved


def match_entities(identities: Mapping[Ref, tuple[str, ...]]) -> list[frozenset[Ref]]:
    """Group equal strong identities assembled by validated provider adapters."""
    buckets: dict[tuple[str, ...], list[Ref]] = defaultdict(list)
    for ref, identity in identities.items():
        if identity and all(identity):
            buckets[identity].append(ref)
    candidates = (
        (first, second)
        for bucket in buckets.values()
        for first, second in combinations(bucket, 2)
        if first.source != second.source
    )
    return resolve_candidates(identities, candidates)


def _event_key(
    match: Match,
    competition_lookup: Mapping[Ref, str],
    participant_lookup: Mapping[Ref, str],
) -> tuple[str, tuple[tuple[str, ...], ...]] | None:
    competition = competition_lookup.get(match.competition)
    if not competition or not all(participant_lookup.get(ref) for side in match.sides for ref in side):
        return None
    sides = tuple(sorted(tuple(sorted(participant_lookup[ref] for ref in side)) for side in match.sides))
    participants = tuple(participant for side in sides for participant in side)
    if len(set(participants)) != len(participants):
        return None
    return competition, sides


def _time_candidates(
    bucket: list[tuple[datetime, Match]], tolerance: timedelta,
) -> Iterable[tuple[Ref, Ref]]:
    bucket.sort(key=lambda entry: (entry[0], entry[1].ref))
    for position, (first_time, first) in enumerate(bucket):
        for other_position in range(position + 1, len(bucket)):
            second_time, second = bucket[other_position]
            if second_time - first_time > tolerance:
                break
            if first.ref.source == second.ref.source:
                continue
            comparable_fields = ((first.phase, second.phase), (first.round, second.round), (first.season, second.season))
            if any(left and right and left != right for left, right in comparable_fields):
                continue
            yield first.ref, second.ref


def match_events(
    matches: Iterable[Match],
    competition_lookup: Mapping[Ref, str],
    participant_lookup: Mapping[Ref, str],
    tolerance: timedelta = DEFAULT_TOLERANCE,
) -> list[frozenset[Ref]]:
    if tolerance < timedelta(0):
        raise ValueError("Time tolerance cannot be negative")
    records: dict[Ref, Match] = {}
    for match in matches:
        earlier = records.setdefault(match.ref, match)
        if earlier != match:
            raise ValueError(f"Conflicting observations for match {match.ref!r}")

    buckets = defaultdict(list)
    for match in records.values():
        key = _event_key(match, competition_lookup, participant_lookup)
        if key is not None:
            buckets[key].append((match.starts.astimezone(timezone.utc), match))
    candidates = (
        candidate for bucket in buckets.values() for candidate in _time_candidates(bucket, tolerance)
    )
    return resolve_candidates(records, candidates)


def empty_mapping() -> dict[str, list[dict]]:
    return {section: [] for section in SECTIONS}


def mapping_rows(
    section: str,
    sport: str,
    groups: Iterable[frozenset[Ref]],
    previous: Mapping[Ref, str] | None = None,
) -> list[dict]:
    """Serialize identity links while preserving ID assignments from a prior import."""
    if section not in SECTIONS:
        raise ValueError(f"Unknown entity category: {section!r}")
    previous = previous or {}
    used_ids: set[str] = set()
    seen: set[Ref] = set()
    result = []
    for group in groups:
        if not group or group & seen:
            raise ValueError("Identity groups must be nonempty and disjoint")
        seen.update(group)
        existing = {previous[ref] for ref in group if ref in previous}
        if len(existing) > 1:
            raise ValueError(f"Run would merge existing internal IDs: {sorted(existing)!r}")
        anchor = min(group)
        generated = str(uuid5(ID_NAMESPACE, f"{section}/{sport}/{anchor.source}/{anchor.id}"))
        identifier = next(iter(existing), generated)
        if identifier in used_ids:
            raise ValueError(f"Run would split existing internal ID: {identifier!r}")
        used_ids.add(identifier)
        row = {"id": identifier}
        if sport:
            row["sport"] = sport
        row.update({source: sorted(ref.id for ref in group if ref.source == source) for source in SOURCES})
        result.append(row)
    return sorted(result, key=lambda row: row["id"])
