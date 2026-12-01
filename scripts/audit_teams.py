#!/usr/bin/env python3
"""Read-only audit of duplicate team identities and contradictory fixtures.

This tool NEVER merges entities, modifies SQLite, or contacts providers. Its
findings are review candidates, not permission to call catalog.py merge-teams.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import unicodedata
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "sportbot.sqlite3"
DEFAULT_REPORT = ROOT / "outputs" / "identity" / "team_audit.json"
OVERLAP_HOURS = {"football": 18, "hockey": 10, "basketball": 8, "volleyball": 10}
INACTIVE_STATUSES = {"cancelled", "canceled", "postponed", "abandoned"}


def words(name: str) -> list[str]:
    """Gentle, deterministic name normalization; never transliterate alphabets."""
    ascii_accents = "".join(
        ch for ch in unicodedata.normalize("NFKD", name.casefold().replace("ё", "е"))
        if not unicodedata.combining(ch)
    )
    return re.findall(r"[^\W_]+", ascii_accents, re.UNICODE)


def identity_parts(name: str, gender: str | None) -> tuple[str, str, str]:
    """Club spelling + explicit team division + gender; conservative aliases.

    'Manchester United' and 'Man Utd' may be candidates, but women's, youth
    and B/reserve teams remain distinct regardless of their shared stem.
    """
    tokens = words(name)
    explicit_gender = "women" if any(t in {"women", "woman", "ladies", "frauen", "femenino", "femenina"}
                                     for t in tokens) else None
    if explicit_gender is None and len(tokens) > 1 and tokens[-1] in {"w", "f"}:
        explicit_gender = "women"
    normalized_gender = (gender or "unknown").casefold()
    if normalized_gender in {"female", "women", "f"}:
        normalized_gender = "women"
    elif normalized_gender in {"male", "men", "m"}:
        normalized_gender = "men"
    else:
        normalized_gender = "unknown"
    division = "main"
    for index, token in enumerate(tokens):
        if re.fullmatch(r"u\d{2}", token):
            division = token
            break
        if token == "u" and index + 1 < len(tokens) and re.fullmatch(r"\d{2}", tokens[index + 1]):
            division = "u" + tokens[index + 1]
            break
        if token == "under" and index + 1 < len(tokens) and tokens[index + 1].isdigit():
            division = "u" + tokens[index + 1]
            break
    if division == "main" and any(t in {"reserves", "reserve", "youth", "academy"} for t in tokens):
        division = "reserve"
    # Willem II is the proper name of the senior Dutch club, not a B team.
    if (division == "main" and len(tokens) > 1 and tokens[-1] in {"ii", "b", "2"}
            and tokens != ["willem", "ii"]):
        division = "reserve"
    excluded = {"women", "woman", "ladies", "frauen", "femenino", "femenina",
                "reserves", "reserve", "youth", "academy", "under"}
    stem = [t for t in tokens if t not in excluded and not re.fullmatch(r"u\d{2}", t)]
    if division.startswith("u"):
        stem = [t for t in stem if t not in {division[1:], "u"}]
    if explicit_gender == "women" and stem and stem[-1] in {"w", "f"}:
        stem.pop()
    if division == "reserve" and stem and stem[-1] in {"ii", "b", "2"}:
        stem.pop()
    # Widely used name variants only; this generates candidates, not merges.
    stem = [{"utd": "united", "man": "manchester"}.get(t, t) for t in stem]
    if len(stem) > 1 and stem[0] in {"fc", "cf", "fk"}:
        stem.pop(0)
    if len(stem) > 1 and stem[-1] in {"fc", "cf", "fk"}:
        stem.pop()
    return " ".join(stem), division, explicit_gender or normalized_gender


def compatible(a: dict, b: dict) -> tuple[bool, list[str]]:
    warnings = []
    if {a["gender"], b["gender"]} & {"ambiguous", "conflict"}:
        return False, ["ambiguous or contradictory gender evidence"]
    if a["division"] != b["division"]:
        return False, ["different team divisions"]
    if {a["gender"], b["gender"]} == {"men", "women"}:
        return False, ["different genders"]
    if "women" in {a["gender"], b["gender"]} and a["gender"] != b["gender"]:
        # Unknown gender is unsafe to match automatically with an explicit women's side.
        return False, ["women/unknown gender"]
    if a["country"] and b["country"] and words(a["country"]) != words(b["country"]):
        return False, ["different countries"]
    if a["gender"] != b["gender"]:
        warnings.append("gender not established for both records")
    if not a["country"] or not b["country"]:
        warnings.append("country missing for at least one record")
    return True, warnings


def parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        return None


def load_teams(db: sqlite3.Connection, sport: str = "") -> dict[int, dict]:
    query = """SELECT t.id,t.name,t.sport,t.country,t.gender,x.provider,x.external_id
               FROM teams t LEFT JOIN team_external_ids x ON x.team_id=t.id"""
    args: list[str] = []
    if sport:
        query += " WHERE t.sport=?"
        args.append(sport)
    query += " ORDER BY t.id"
    teams = {}
    for row in db.execute(query, args):
        id_ = row["id"]
        if id_ not in teams:
            stem, division, gender = identity_parts(row["name"], row["gender"])
            teams[id_] = {"id": id_, "sport": row["sport"], "name": row["name"],
                          "country": row["country"], "gender": gender,
                          "division": division, "name_key": " ".join(words(row["name"])),
                          "alias_key": stem, "external_ids": [], "match_count": 0}
        if row["provider"]:
            teams[id_]["external_ids"].append(f"{row['provider']}:{row['external_id']}")
    return teams


def load_fixtures(db: sqlite3.Connection, teams: dict[int, dict]) -> dict[int, list[dict]]:
    # Fetch the whole local fixture index once: ~26k participants, no per-team SQL loop.
    query = """SELECT p.team_id,m.id AS match_id,m.kickoff_utc,m.status,
                      p.role,c.name AS competition,op.team_id AS opponent_id,
                      ot.name AS opponent_name
               FROM match_participants p
               JOIN canonical_matches m ON m.id=p.match_id
               LEFT JOIN competitions c ON c.id=m.competition_id
               LEFT JOIN match_participants op ON op.match_id=m.id AND op.position<>p.position
               LEFT JOIN teams ot ON ot.id=op.team_id
               WHERE p.team_id IS NOT NULL"""
    fixtures: dict[int, list[dict]] = defaultdict(list)
    for row in db.execute(query):
        team_id = row["team_id"]
        if team_id not in teams:
            continue
        teams[team_id]["match_count"] += 1
        kickoff = parse_utc(row["kickoff_utc"])
        if not kickoff or (row["status"] or "").casefold() in INACTIVE_STATUSES:
            continue
        opponent = teams.get(row["opponent_id"])
        opponent_key = (opponent["alias_key"] if opponent else
                        identity_parts(row["opponent_name"] or "", None)[0])
        fixtures[team_id].append({"match_id": row["match_id"], "kickoff": kickoff,
                                  "opponent": row["opponent_name"],
                                  "opponent_key": opponent_key, "role": row["role"],
                                  "competition": row["competition"]})
    for rows in fixtures.values():
        rows.sort(key=lambda x: x["kickoff"])
    return fixtures


def fixture_evidence(left: list[dict], right: list[dict], sport: str,
                     *, max_examples: int = 5) -> tuple[list[dict], list[dict]]:
    """Look only at nearby dates; findings are indicators, not identity proof."""
    agreement, conflicts = [], []
    if not left or not right:
        return agreement, conflicts
    right_dates = [r["kickoff"] for r in right]
    from datetime import timedelta
    span = timedelta(hours=OVERLAP_HOURS.get(sport, 12))
    for a in left:
        start = bisect_left(right_dates, a["kickoff"] - span)
        for b in right[start:]:
            diff = abs((a["kickoff"] - b["kickoff"]).total_seconds())
            if b["kickoff"] > a["kickoff"] + span:
                break
            same_opponent = bool(a["opponent_key"] and a["opponent_key"] == b["opponent_key"])
            same_role = a["role"] == b["role"]
            comp_a, comp_b = (" ".join(words(x["competition"] or "")) for x in (a, b))
            same_comp = not comp_a or not comp_b or comp_a == comp_b
            example = {"match_ids": [a["match_id"], b["match_id"]],
                       "kickoffs_utc": [a["kickoff"].isoformat(), b["kickoff"].isoformat()],
                       "opponents": [a["opponent"], b["opponent"]],
                       "competitions": [a["competition"], b["competition"]]}
            if diff <= 900 and same_opponent and same_role and same_comp:
                if len(agreement) < max_examples:
                    agreement.append(example)
            elif not same_opponent or not same_role:
                if len(conflicts) < max_examples:
                    conflicts.append(example)
    return agreement, conflicts


def audit(db: sqlite3.Connection, *, sport: str = "") -> dict:
    teams = load_teams(db, sport)
    fixtures = load_fixtures(db, teams)
    buckets: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for team in teams.values():
        if team["alias_key"]:
            # Division is part of the key; men's, women's and youth sides are not folded.
            buckets[(team["sport"], team["alias_key"], team["division"])].append(team)
    groups = []
    for (sport_name, stem, division), members in buckets.items():
        if len(members) < 2:
            continue
        # Gender and country compatibility may split a shared-name group.
        compatible_pairs = []
        for i, first in enumerate(members):
            for second in members[i + 1:]:
                possible, warnings = compatible(first, second)
                if not possible:
                    continue
                agreements, conflicts = fixture_evidence(
                    fixtures.get(first["id"], []), fixtures.get(second["id"], []), sport_name)
                compatible_pairs.append({"team_ids": [first["id"], second["id"]],
                                         "same_spelling": first["name_key"] == second["name_key"],
                                         "agreement": agreements, "schedule_conflicts": conflicts,
                                         "warnings": warnings})
        if not compatible_pairs:
            continue
        involved = {id_ for pair in compatible_pairs for id_ in pair["team_ids"]}
        group_members = [dict(team) for team in members if team["id"] in involved]
        agreement_count = sum(len(p["agreement"]) for p in compatible_pairs)
        conflict_count = sum(len(p["schedule_conflicts"]) for p in compatible_pairs)
        # 'Evidence' is intentionally not 'verified': source records can be wrong.
        grade = "schedule_conflict" if conflict_count else (
            "matching_fixtures" if agreement_count else "unverified_candidate")
        groups.append({"sport": sport_name, "name_key": stem,
                       "division": division, "grade": grade,
                       "same_spelling": len({m["name_key"] for m in group_members}) == 1,
                       "teams": group_members, "pairs": compatible_pairs,
                       "matching_fixture_examples": agreement_count,
                       "schedule_conflict_examples": conflict_count})
    priority = {"schedule_conflict": 0, "matching_fixtures": 1,
                "unverified_candidate": 2}
    groups.sort(key=lambda g: (priority[g["grade"]], -len(g["teams"]),
                               g["sport"], g["name_key"]))
    mapped = sum(len({mapping.split(":", 1)[0] for mapping in t["external_ids"]}) > 1
                 for t in teams.values())
    summary = {"teams": len(teams),
               "teams_with_multiple_providers": mapped,
               "candidate_groups": len(groups),
               "teams_in_candidate_groups": len({t["id"] for g in groups for t in g["teams"]}),
               "exact_spelling_groups": sum(g["same_spelling"] for g in groups),
               "name_variant_groups": sum(not g["same_spelling"] for g in groups),
               "groups_with_matching_fixtures": sum(g["matching_fixture_examples"] > 0 for g in groups),
               "groups_with_schedule_conflicts": sum(g["schedule_conflict_examples"] > 0 for g in groups)}
    return {"created_at_utc": datetime.now(timezone.utc).isoformat(),
            "sport_filter": sport or "all", "summary": summary,
            "groups": groups,
            "limitations": ["Candidates are NOT automatically mergeable.",
                            "Similar names can belong to unrelated clubs.",
                            "Overlapping fixtures are possible anomalies, not proof of bad data.",
                            "Provider rows may have wrong names, times or competitions.",
                            "Gender/age annotations in source data may be missing."]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--sport", choices=["football", "hockey", "basketball", "volleyball"])
    parser.add_argument("--name", default="", help="Show only examples matching this name; JSON remains complete")
    parser.add_argument("--limit", type=int, default=20,
                        help="Number of example groups printed (JSON always contains all groups)")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Database not found: " + str(args.db))
    if args.db.resolve() == args.output.resolve():
        parser.error("--output must not point at the SQLite database")
    try:
        db = sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        with db:
            report = audit(db, sport=args.sport or "")
        db.close()
    except sqlite3.DatabaseError as exc:
        print("ERROR: incompatible or unreadable catalog: " + str(exc), file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("TEAM IDENTITY AUDIT (read-only; zero API calls)")
    for key, value in report["summary"].items():
        print(f"  {key}: {value}")
    examples = report["groups"]
    if args.name:
        query = args.name.casefold().strip()
        examples = [group for group in examples if query in group["name_key"].casefold()
                    or any(query in team["name"].casefold() for team in group["teams"])]
        print(f"  groups matching {args.name!r}: {len(examples)}")
    for index, group in enumerate(examples[:max(0, args.limit)], 1):
        print(f"\n[{index}] {group['sport']} / {group['name_key']} [{group['grade']}]")
        for team in group["teams"]:
            print(f"  #{team['id']} {team['name']} ({team['country'] or '?'}, "
                  f"{team['gender']}) matches={team['match_count']} "
                  f"ids={','.join(team['external_ids'])}")
        if group["schedule_conflict_examples"]:
            print(f"  CHECK: {group['schedule_conflict_examples']} conflicting fixture example(s)")
        if group["matching_fixture_examples"]:
            print(f"  MATCH: {group['matching_fixture_examples']} matching fixture example(s)")
    print("\nReport: " + str(args.output))
    print("No database rows changed, no identities merged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
