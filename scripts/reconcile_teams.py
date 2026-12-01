#!/usr/bin/env python3
"""Experimental, read-only, multi-pass team identity reconciliation.

Already known canonical team IDs provide opponent anchors. Subsequent passes
use tentative high-evidence links as additional anchors. NO database writes,
provider requests or actual entity merges occur. Review the proposals first.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from audit_teams import compatible, load_teams, parse_utc, words, OVERLAP_HOURS
from team_identity_rules import (competition_gender, competition_key, gender_evidence,
                                 plausible_opponent_alias, possible_opponent_alias)


ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "sportbot.sqlite3"
REPORT = ROOT / "outputs" / "identity" / "reconciliation.json"
EXCLUDED_NAMES = {"tbd", "unknown", "to be determined", "bye", "winner", "loser"}
UNUSABLE_STATUSES = {"cancelled", "canceled", "abandoned", "postponed"}


@dataclass(frozen=True)
class Game:
    id: int
    kickoff: datetime
    sport: str
    home: int
    away: int
    competition: str
    competition_id: int | None
    sources: frozenset[str]


@dataclass
class Union:
    parent: dict[int, int]
    members: dict[int, set[int]]

    @classmethod
    def create(cls, ids: list[int]) -> "Union":
        return cls({id_: id_ for id_ in ids}, {id_: {id_} for id_ in ids})

    def root(self, id_: int) -> int:
        parent = self.parent[id_]
        if parent != id_:
            self.parent[id_] = self.root(parent)
        return self.parent[id_]

    def join(self, first: int, second: int) -> bool:
        a, b = self.root(first), self.root(second)
        if a == b:
            return False
        if len(self.members[a]) < len(self.members[b]):
            a, b = b, a
        self.parent[b] = a
        self.members[a].update(self.members.pop(b))
        return True


def placeholder(name: str) -> bool:
    value = " ".join(words(name))
    return (value in EXCLUDED_NAMES or value.startswith("tbd ") or
            value.startswith("winner of ") or value.startswith("loser of "))


def candidates(teams: dict[int, dict]) -> list[tuple[int, int]]:
    """Conservative spelling/alias blocks; no fuzzy global cartesian product."""
    buckets = defaultdict(list)
    for team in teams.values():
        if (placeholder(team["name"]) or not team["alias_key"] or
                team["gender"] in {"conflict", "ambiguous"}):
            continue
        buckets[(team["sport"], team["division"], team["alias_key"])].append(team)
    pairs = []
    for group in buckets.values():
        for i, first in enumerate(group):
            for second in group[i + 1:]:
                ok, _ = compatible(first, second)
                if ok:
                    pairs.append((first["id"], second["id"]))
    return pairs


def fixtures(db: sqlite3.Connection, teams: dict[int, dict]) -> dict[int, list[tuple[Game, str, int]]]:
    """Load canonical games and providers once, indexed by each participant."""
    query = """SELECT m.id,m.sport,m.kickoff_utc,m.status,m.competition_id,
                      c.name AS competition,
                      MAX(CASE WHEN p.position=1 THEN p.team_id END) AS home,
                      MAX(CASE WHEN p.position=2 THEN p.team_id END) AS away
               FROM canonical_matches m
               LEFT JOIN competitions c ON c.id=m.competition_id
               LEFT JOIN match_participants p ON p.match_id=m.id
               WHERE m.sport != 'tennis' GROUP BY m.id"""
    sources: dict[int, set[str]] = defaultdict(set)
    for row in db.execute("SELECT match_id,provider FROM match_external_ids"):
        sources[row["match_id"]].add(row["provider"])
    result: dict[int, list[tuple[Game, str, int]]] = defaultdict(list)
    for row in db.execute(query):
        when = parse_utc(row["kickoff_utc"])
        home, away = row["home"], row["away"]
        if not when or home not in teams or away not in teams:
            continue
        if (row["status"] or "").casefold() in UNUSABLE_STATUSES:
            continue
        game = Game(row["id"], when, row["sport"], home, away,
                    " ".join(words(row["competition"] or "")),
                    row["competition_id"], frozenset(sources[row["id"]]))
        result[home].append((game, "home", away))
        result[away].append((game, "away", home))
    for rows in result.values():
        rows.sort(key=lambda x: x[0].kickoff)
    return result


def compare(first: int, second: int, teams: dict[int, dict],
            games: dict[int, list[tuple[Game, str, int]]],
            grouped: Union, max_examples: int = 4) -> dict:
    """Compare match evidence without mistaking a name for an identity proof."""
    left, right = games.get(first, []), games.get(second, [])
    matched, conflicts = [], []
    if not left or not right:
        return {"matches": [], "conflicts": [], "total_matches": 0,
                "independent": 0, "anchored": 0}
    right_times = [g.kickoff for g, _, _ in right]
    time_window = timedelta(hours=OVERLAP_HOURS.get(teams[first]["sport"], 12))
    signatures = set()
    seen_conflicts = set()
    for g1, role1, opponent1 in left:
        begin = bisect_left(right_times, g1.kickoff - time_window)
        for g2, role2, opponent2 in right[begin:]:
            if g2.kickoff > g1.kickoff + time_window:
                break
            delta_seconds = abs((g1.kickoff - g2.kickoff).total_seconds())
            anchor = grouped.root(opponent1) == grouped.root(opponent2)
            names_match = (teams[opponent1]["alias_key"] == teams[opponent2]["alias_key"]
                           and compatible(teams[opponent1], teams[opponent2])[0])
            alias_match = plausible_opponent_alias(teams[opponent1], teams[opponent2])
            same_opponent = anchor or names_match or alias_match
            same_role = role1 == role2
            same_competition = bool(g1.competition and g2.competition and
                                    (competition_key(g1.competition) == competition_key(g2.competition) or
                                     g1.competition_id == g2.competition_id))
            gender1, gender2 = (competition_gender(name) for name in
                                (g1.competition, g2.competition))
            incompatible_competitions = bool(gender1 and gender2 and gender1 != gender2)
            if incompatible_competitions:
                continue
            # Source sets must not overlap: an API reporting the same game twice
            # is not independent corroboration, even if one row has other IDs.
            independent_sources = bool(g1.sources and g2.sources and g1.sources.isdisjoint(g2.sources))
            example = {"match_ids": [g1.id, g2.id],
                       "kickoffs": [g1.kickoff.isoformat(), g2.kickoff.isoformat()],
                       "opponents": [teams[opponent1]["name"], teams[opponent2]["name"]],
                       "competition": [g1.competition, g2.competition],
                       "source_sets": [sorted(g1.sources), sorted(g2.sources)]}
            if delta_seconds <= 900 and same_role and same_opponent and same_competition:
                # At most one vote for the same opponent, time and side.
                signature = (g1.kickoff.date(), role1,
                             grouped.root(opponent1) if anchor else teams[opponent1]["alias_key"])
                if signature in signatures:
                    continue
                signatures.add(signature)
                matched.append({**example, "anchored_opponent": anchor,
                                "independent_sources": independent_sources})
            elif same_competition and not same_opponent:
                # A different string is not necessarily a different opponent.
                # If another club has a plausible name variant, it cannot be
                # used as hard negative evidence until the identity is resolved.
                if possible_opponent_alias(teams[opponent1], teams[opponent2]):
                    continue
                signature = (g1.id, g2.id)
                if signature not in seen_conflicts:
                    seen_conflicts.add(signature)
                    if len(conflicts) < max_examples:
                        conflicts.append(example)
    # Source diversity and confirmed opponents count only for distinct matches.
    return {"matches": matched[:max_examples],
            "conflicts": conflicts,
            "total_matches": len(matched),
            "independent": sum(item["independent_sources"] for item in matched),
            "anchored": sum(item["anchored_opponent"] and item["independent_sources"]
                            for item in matched)}


def grade(info: dict) -> str:
    if info["conflicts"]:
        return "schedule_conflict"
    if (info["independent"] >= 2 and info["anchored"] >= 1) or info["independent"] >= 3:
        return "high_evidence"
    if info["total_matches"]:
        return "needs_review"
    return "name_only"


def group_is_compatible(left_root: int, right_root: int, teams: dict[int, dict],
                        games: dict[int, list[tuple[Game, str, int]]], grouped: Union) -> bool:
    """Prevent transitive unions that cross a known division/country or date conflict."""
    for first in grouped.members[left_root]:
        for second in grouped.members[right_root]:
            if not compatible(teams[first], teams[second])[0]:
                return False
            if compare(first, second, teams, games, grouped)["conflicts"]:
                return False
    return True


def reconcile(db: sqlite3.Connection, *, sport: str = "", max_passes: int = 5,
              detail_limit: int = 100) -> dict:
    teams = load_teams(db, sport)
    gender_hints = gender_evidence(db)
    for id_, team in teams.items():
        team["gender"] = gender_hints[id_]["gender"]
    games = fixtures(db, teams)
    pairs = candidates(teams)
    roster_teams = {row[0] for row in db.execute("SELECT DISTINCT team_id FROM team_rosters")
                    if row[0] in teams}
    grouped = Union.create(list(teams))
    accepted = []
    passes = []
    for step in range(1, max_passes + 1):
        proposals = []
        for a, b in pairs:
            if grouped.root(a) == grouped.root(b):
                continue
            info = compare(a, b, teams, games, grouped)
            if grade(info) == "high_evidence":
                proposals.append((a, b, info))
        # Promote strongest evidence first; recheck against merged roots.
        proposals.sort(key=lambda item: (-item[2]["anchored"],
                                         -item[2]["independent"],
                                         -item[2]["total_matches"], item[0], item[1]))
        newly = 0
        for a, b, _ in proposals:
            root_a, root_b = grouped.root(a), grouped.root(b)
            if root_a == root_b:
                continue
            current = compare(a, b, teams, games, grouped)
            if grade(current) != "high_evidence":
                continue
            if not group_is_compatible(root_a, root_b, teams, games, grouped):
                continue
            before = [sorted(grouped.members[root_a]), sorted(grouped.members[root_b])]
            grouped.join(a, b)
            accepted.append({"pass": step, "team_ids": [a, b], "previous_groups": before,
                             "evidence": current})
            newly += 1
        passes.append({"pass": step, "new_links": newly})
        if newly == 0:
            break

    linked = []
    for members in grouped.members.values():
        if len(members) > 1:
            linked.append({"team_ids": sorted(members),
                           "names": [teams[id_]["name"] for id_ in sorted(members)],
                           "provider_ids": {str(id_): teams[id_]["external_ids"]
                                            for id_ in sorted(members)}})
    linked.sort(key=lambda item: (-len(item["team_ids"]), item["team_ids"]))

    other = []
    counts = Counter()
    for a, b in pairs:
        if grouped.root(a) == grouped.root(b):
            continue
        info = compare(a, b, teams, games, grouped)
        category = grade(info)
        counts[category] += 1
        other.append({"team_ids": [a, b],
                      "names": [teams[a]["name"], teams[b]["name"]],
                      "sport": teams[a]["sport"], "category": category,
                      "evidence": info})
    priority = {"schedule_conflict": 0, "high_evidence": 1,
                "needs_review": 2, "name_only": 3}
    other.sort(key=lambda item: (priority[item["category"]],
                                 -item["evidence"]["independent"],
                                 -item["evidence"]["total_matches"],
                                 item["team_ids"]))
    return {"created_at_utc": datetime.now(timezone.utc).isoformat(),
            "mode": "READ_ONLY_PROPOSALS",
            "sport": sport or "all",
            "summary": {"teams": len(teams), "candidate_pairs": len(pairs),
                        "teams_with_rosters": len(roster_teams),
                        "gender_labels": dict(Counter(team["gender"] for team in teams.values())),
                        "proposed_link_pairs": len(accepted),
                        "proposed_identity_groups": len(linked),
                        "remaining_pairs": len(other),
                        "remaining_by_category": dict(counts)},
            "passes": passes, "proposed_groups": linked,
            "gender_review_examples": [
                {"team_id": id_, **gender_hints[id_]}
                for id_, team in teams.items()
                if team["gender"] in {"conflict", "ambiguous"}
            ][:min(30, detail_limit)],
            "proposed_links": accepted,
            "review_examples": other[:max(0, detail_limit)],
            "review_total": len(other),
            "limitations": [
                "No SQLite records were modified. This is a proposal, not a verified mapping.",
                "The graph starts from existing canonical identities, which can themselves contain bad provider mappings.",
                "Similar labels, competitions, roster absence or bad kickoffs can hide or invent equivalences.",
                "Conflicts may indicate a bad fixture, a wrong identity, or source timing differences.",
                "Review proposed groups against official competitions and original provider fixtures before any merge.",
                "Player rosters are counted for coverage but not yet used as identity proof.",
                "Gender inferred from competition labels is virtual, not persisted by this command."
            ]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB)
    parser.add_argument("--output", type=Path, default=REPORT)
    parser.add_argument("--sport", choices=["football", "basketball", "hockey", "volleyball"],
                        default="")
    parser.add_argument("--name", default="", help="Filter displayed examples only")
    parser.add_argument("--max-passes", type=int, default=5)
    parser.add_argument("--limit", type=int, default=20, help="Max console examples")
    parser.add_argument("--detail-limit", type=int, default=100,
                        help="Maximum review pairs included in JSON (summaries cover all)")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Database not found: " + str(args.db))
    if args.db.resolve() == args.output.resolve():
        parser.error("Output must not overwrite the database")
    if args.max_passes < 1:
        parser.error("--max-passes must be at least 1")
    try:
        db = sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        result = reconcile(db, sport=args.sport, max_passes=args.max_passes,
                           detail_limit=args.detail_limit)
        db.close()
    except sqlite3.DatabaseError as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("TEAM RECONCILIATION EXPERIMENT — READ-ONLY; ZERO API CALLS")
    for name, value in result["summary"].items():
        print(f"  {name}: {value}")
    for item in result["passes"]:
        print(f"  PASS {item['pass']}: {item['new_links']} proposed links")
    print("\nProposed identity groups:")
    printed = 0
    for item in result["proposed_groups"]:
        if args.name and not any(args.name.casefold() in name.casefold() for name in item["names"]):
            continue
        if printed >= args.limit:
            break
        print("  " + ", ".join(f"#{id_} {name}" for id_, name in zip(item["team_ids"], item["names"])))
        printed += 1
    print("\nUnresolved review examples:")
    printed = 0
    for item in result["review_examples"]:
        if args.name and not any(args.name.casefold() in name.casefold() for name in item["names"]):
            continue
        if printed >= args.limit:
            break
        print(f"  {item['category']}: " + ", ".join(
            f"#{id_} {name}" for id_, name in zip(item["team_ids"], item["names"])))
        printed += 1
    print("\nReport: " + str(args.output))
    print("No database writes, no provider requests, and no automatic merges.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
