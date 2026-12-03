"""Evidence extracted from supplier data before resolving identities."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from resolver import Ref


@dataclass(frozen=True)
class Record:
    section: str
    sport: str
    ref: Ref
    name: str = ""
    country: str = ""
    gender: str = ""
    kind: str = ""
    aliases: tuple[str, ...] = ()
    parent: Ref | None = None
    season: str = ""
    phase: str = ""
    members: tuple[Ref, ...] = ()
    dob: str = ""
    external_ids: tuple[str, ...] = ()
    observed_events: tuple[Ref, ...] = ()


@dataclass(frozen=True)
class Event:
    sport: str
    ref: Ref
    competition: Ref | None
    sides: tuple[tuple[Ref, ...], tuple[Ref, ...]]
    starts: datetime | None
    phase: str = ""
    round: str = ""
    season: str = ""
    external_ids: tuple[str, ...] = ()


@dataclass
class Feed:
    records: list[Record] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    details: dict = field(default_factory=dict)
