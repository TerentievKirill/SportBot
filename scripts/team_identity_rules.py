"""Local-only team identity hints. Never use these hints to merge rows by name.

Gender labels are inferred conservatively from explicit team/competition labels;
missing or contradictory evidence remains unresolved.
"""
from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict

from audit_teams import compatible, identity_parts, words


WOMEN_TOKENS = {"women", "woman", "ladies", "lady", "frauen", "feminin",
                "feminina", "femenina", "femenino", "female", "femminile"}
MEN_TOKENS = {"men", "male", "maschile", "masculino", "manner", "herren"}
WOMEN_COMPETITIONS = {"liga f moeve", "women s super league",
                      "professional women s hockey league", "pwhl"}

# Exact competition-name equivalences observed in different feeds. Do not
# generalize a competition based on its sponsor or a partial name alone.
COMPETITION_ALIASES = {
    "vriendenloterij eredivisie": "dutch eredivisie",
    "liga portugal betclic": "portuguese primeira liga",
}

CLUB_PREFIXES = {"fc", "fk", "cf", "sk", "sc", "afc", "ac", "cd", "sv",
                 "vfb", "bsc", "kaa"}
CLUB_SUFFIXES = CLUB_PREFIXES | {"club", "football"}
CITY_SPELLINGS = {"praha": "prague", "munchen": "munich",
                  "kobenhavn": "copenhagen"}


def competition_gender(name: str | None, stored: str | None = None) -> str | None:
    """Return a gender only when the label explicitly supplies one."""
    value = (stored or "unknown").casefold()
    if value in {"women", "female", "f"}:
        return "women"
    if value in {"men", "male", "m"}:
        return "men"
    tokens = words(name or "")
    text = " ".join(tokens)
    if text in WOMEN_COMPETITIONS or "pwhl" in tokens:
        return "women"
    if any(t in WOMEN_TOKENS for t in tokens) or (
        len(tokens) >= 2 and tokens[-1] == "w"
    ):
        return "women"
    if any(t in MEN_TOKENS for t in tokens):
        return "men"
    return None


def gender_evidence(db: sqlite3.Connection) -> dict[int, dict]:
    """Analyze each team using only its saved name, gender and competitions.

    A team with a women's fixture AND an unlabeled fixture is not marked as a
    women's side: the canonical provider identity may be contaminated.
    """
    entries = {}
    for row in db.execute("SELECT id,name,gender FROM teams"):
        _, _, name_gender = identity_parts(row["name"], row["gender"])
        entries[row["id"]] = {"name": row["name"], "stored": row["gender"],
                              "name_gender": name_gender,
                              "counts": Counter(), "competitions": defaultdict(set)}
    rows = db.execute("""
        SELECT p.team_id,c.name AS competition,c.gender AS competition_gender
        FROM match_participants p
        JOIN canonical_matches m ON m.id=p.match_id
        LEFT JOIN competitions c ON c.id=m.competition_id
        WHERE p.team_id IS NOT NULL
    """)
    for row in rows:
        entry = entries.get(row["team_id"])
        if not entry:
            continue
        label = competition_gender(row["competition"], row["competition_gender"]) or "unknown"
        entry["counts"][label] += 1
        entry["competitions"][label].add(row["competition"] or "(missing)")
    result = {}
    for id_, entry in entries.items():
        counts = entry["counts"]
        existing = entry["name_gender"]
        opposing = (existing == "women" and counts["men"] > 0) or (
            existing == "men" and counts["women"] > 0)
        mixed = opposing or bool(counts["women"] and counts["men"])
        if mixed:
            label, reason = "conflict", "contradictory_gender_evidence"
        elif existing in {"men", "women"}:
            label, reason = existing, "team_name_or_stored_gender"
        elif counts["women"] and not counts["unknown"]:
            label, reason = "women", "women_competitions_only"
        elif counts["men"] and not counts["unknown"]:
            label, reason = "men", "men_competitions_only"
        elif counts["women"] or counts["men"]:
            label, reason = "ambiguous", "mixed_labeled_and_unlabeled_competitions"
        else:
            label, reason = "unknown", "no_explicit_gender_evidence"
        result[id_] = {"gender": label, "reason": reason,
                       "stored": entry["stored"], "name": entry["name"],
                       "counts": dict(counts),
                       "competition_examples": {k: sorted(v)[:4]
                                                for k, v in entry["competitions"].items()}}
    return result


def competition_key(label: str | None) -> str:
    name = " ".join(words(label or ""))
    return COMPETITION_ALIASES.get(name, name)


def _club_tokens(name: str) -> list[str]:
    tokens = words(name)
    while len(tokens) > 1 and tokens[0] in CLUB_PREFIXES | {"al", "el"}:
        tokens.pop(0)
    while len(tokens) > 1 and tokens[-1] in CLUB_SUFFIXES:
        tokens.pop()
    return [CITY_SPELLINGS.get(token, token) for token in tokens]


def plausible_opponent_alias(first: dict, second: dict) -> bool:
    """Recognize restrained spelling variants, not a general fuzzy name merge.

    This is only a match *indicator*. Reconciliation still requires independent
    fixtures, matching times and tournaments, plus its stronger evidence rules.
    """
    if first["sport"] != second["sport"] or not compatible(first, second)[0]:
        return False
    if first["country"] and second["country"] and (
        words(first["country"]) != words(second["country"])
    ):
        return False
    a, b = _club_tokens(first["name"]), _club_tokens(second["name"])
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    # Two or more shared full words followed by a geographic/club qualifier.
    # One-word prefixes are too ambiguous (Arsenal / Arsenal Tula etc.).
    return len(shorter) >= 2 and longer[:len(shorter)] == shorter


def possible_opponent_alias(first: dict, second: dict) -> bool:
    """Weaker ambiguity indicator: suppress a conflict, never add a vote."""
    if first["sport"] != second["sport"] or not compatible(first, second)[0]:
        return False
    a, b = _club_tokens(first["name"]), _club_tokens(second["name"])
    if not a or not b:
        return False
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return longer[:len(shorter)] == shorter
