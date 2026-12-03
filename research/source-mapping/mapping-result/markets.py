"""Conservative settlement matching for normalized bookmaker records.

Source adapters supply canonical semantics established by the available metadata.
An adapter uses None for unverified rules, selections, scopes and orientations.
"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import json
import re
from uuid import UUID, uuid5


BOOKMAKERS = ("olimpbet", "winline", "xbet")
ALL_PROVIDERS = (*BOOKMAKERS, "flashscore")
MARKET_NAMESPACE = UUID("2f719d7f-08c2-42fe-a3e0-25d36c29094e")


@dataclass(frozen=True)
class Settlement:
    """Canonical rules, including explicit inapplicability where established.

    period covers the phase, such as full match, first set or second half.
    time_basis covers regulation, overtime and shootout rules as applicable.
    scoring defines the measured statistic and its aggregation method.
    tie covers draw, push and related refunds.
    line_method distinguishes straight and split Asian lines, for example.
    incomplete covers cancellations, retirements and other void conditions.
    conditions are additional verified rules affecting the identity.
    """

    period: str | None
    time_basis: str | None
    scoring: str | None
    tie: str | None
    line_method: str | None
    incomplete: str | None
    conditions: tuple[str, ...] | None = ()

    def signature(self) -> tuple | None:
        fields = (
            self.period, self.time_basis, self.scoring, self.tie,
            self.line_method, self.incomplete,
        )
        if not all(fields) or self.conditions is None:
            return None
        if not all(self.conditions):
            return None
        return (*fields, tuple(sorted(set(self.conditions))))


def decimal_line(value: str | int | None) -> str | None:
    """Convert a single explicitly supplied line to a stable decimal string."""
    if value is None:
        return None
    candidate = str(value).strip().replace(",", ".")
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", candidate):
        raise ValueError(f"invalid decimal line: {value!r}")
    number = Decimal(candidate)
    if number == 0:
        return "0"
    canonical = format(number, "f")
    if "." in canonical:
        canonical = canonical.rstrip("0").rstrip(".")
    return canonical


def scoped_id(*parts: str) -> str:
    """Encode the original provider key components without delimiter ambiguity."""
    if not parts or not all(parts) or not all(isinstance(part, str) for part in parts):
        raise ValueError("each key part must be a nonempty string")
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class Selection:
    """A provider selection with a canonical contract and optional subject.

    For a participant-specific selection on an event instance, subject is the
    internal participant ID, after any provider slot reversal is resolved.
    """

    source_id: str
    contract: str | None
    subject: str | None = None
    line: str | int | None = None

    def signature(self, event_id: str | None) -> tuple | None:
        if not self.contract:
            return None
        if event_id is not None and self.contract in {"home", "away", "side_1", "side_2"}:
            return None
        if self.contract == "participant" and not self.subject:
            return None
        return self.contract, self.subject, decimal_line(self.line)


@dataclass(frozen=True)
class Market:
    provider: str
    source_id: str
    sport: str
    family: str | None
    settlement: Settlement | None
    selections: tuple[Selection, ...] = ()
    scope: str = "definition"
    event_id: str | None = None
    subject: str | None = None
    line: str | int | None = None

    def signature(self) -> tuple | None:
        if not self.sport or not self.family or self.settlement is None:
            return None
        if self.scope not in {"definition", "event"}:
            return None
        if (self.scope == "event") != bool(self.event_id):
            return None
        settlement = self.settlement.signature()
        if settlement is None:
            return None
        return (
            self.sport, self.family, self.scope, self.event_id, self.subject,
            decimal_line(self.line), settlement,
        )


def _linked_groups(observations):
    """Join only complete, unique signatures with evidence on both sides."""
    by_key = defaultdict(set)
    for provider, source_id, signature in observations:
        if provider not in BOOKMAKERS or not isinstance(source_id, str) or not source_id:
            raise ValueError(f"invalid bookmaker key: {(provider, source_id)!r}")
        by_key[provider, source_id].add(signature)

    by_signature = defaultdict(list)
    groups = []
    for key, signatures in sorted(by_key.items()):
        if len(signatures) == 1 and None not in signatures:
            signature, = signatures
            by_signature[signature].append(key)
        else:
            groups.append((key,))

    for group in by_signature.values():
        if len({provider for provider, _ in group}) != len(group):
            groups.extend((key,) for key in group)
        else:
            groups.append(tuple(group))
    return sorted(groups)


def _rows(kind, groups):
    rows = []
    for group in groups:
        payload = json.dumps([kind, group[0]], ensure_ascii=False, separators=(",", ":"))
        row = {"id": str(uuid5(MARKET_NAMESPACE, payload))}
        identities = dict(group)
        for provider in ALL_PROVIDERS:
            row[provider] = [identities[provider]] if provider in identities else []
        rows.append(row)
    return rows


def match_markets(observations) -> dict:
    """Return ID-only rows, with unresolved bookmaker keys represented singly."""
    markets = tuple(observations)
    groups = _linked_groups(
        (market.provider, market.source_id, market.signature())
        for market in markets
    )
    rows = _rows("markets", groups)
    linked_markets = {
        key: row["id"]
        for group, row in zip(groups, rows, strict=True)
        for key in group
    }
    selections = []
    for market in markets:
        market_id = linked_markets[market.provider, market.source_id]
        for selection in market.selections:
            signature = selection.signature(market.event_id)
            if signature is not None:
                signature = (market_id, signature)
            selections.append((market.provider, selection.source_id, signature))
    outcomes = _rows("outcomes", _linked_groups(selections))
    return {"markets": rows, "outcomes": outcomes}
