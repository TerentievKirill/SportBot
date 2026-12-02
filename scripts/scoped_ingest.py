"""Clean first-pass import: requested competitions only, verified match IDs.

No HTTP. Team identities are linked by confirmed provider IDs, never local name aliases.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

from audit_teams import compatible, identity_parts
from catalog_db import (init_catalog, merge_matches, merge_players, merge_teams,
                        resolve_player, resolve_team, upsert_match, utcnow)
from competition_scope import Scope, classify, country_key


@dataclass(frozen=True)
class ImportResult:
    status: str  # stored, linked, skipped
    reason: str
    match_id: int | None = None


def _kickoff(value: str | None) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None  # Never guess the timezone of an anonymous provider.
        return dt.astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def _competition(db: sqlite3.Connection, scope: Scope, provider: str,
                 league_id: str | int | None) -> int:
    row = db.execute("SELECT competition_id FROM target_scope_competitions WHERE scope_key=?",
                     (scope.key,)).fetchone()
    if row:
        comp_id = int(row[0])
    else:
        row = db.execute("""
            INSERT INTO competitions(sport,name,country,gender,created_at)
            VALUES(?,?,?,?,?)
        """, (scope.sport, scope.name, scope.country, scope.gender, utcnow()))
        comp_id = int(row.lastrowid)
        db.execute("INSERT INTO target_scope_competitions(scope_key,competition_id) VALUES(?,?)",
                   (scope.key,comp_id))
    if league_id is not None and str(league_id).strip():
        existing = db.execute("""
            SELECT competition_id FROM competition_external_ids
            WHERE provider=? AND sport=? AND external_id=?
        """, (provider,scope.sport,str(league_id))).fetchone()
        if existing and int(existing[0]) != comp_id:
            raise ValueError("Provider competition ID points at two client tournaments")
        db.execute("""
            INSERT OR IGNORE INTO competition_external_ids
            (competition_id,provider,sport,external_id) VALUES(?,?,?,?)
        """,(comp_id,provider,scope.sport,str(league_id)))
    return comp_id


def _gender_for_party(scope: Scope, name: str) -> str:
    _, division, annotated = identity_parts(name,"unknown")
    if division != "main":
        raise ValueError("Reserve/youth participant in senior tournament")
    if annotated in {"men", "women"} and scope.gender in {"men", "women"} and (
            annotated != scope.gender):
        raise ValueError("Team gender differs from tournament")
    return scope.gender if scope.gender != "unknown" else annotated



def preferred_team(db, rows):
    return min(rows,key=lambda r: (not bool(db.execute(
        "SELECT 1 FROM team_external_ids WHERE team_id=? AND provider='api-sports'",
        (r["id"],)).fetchone()),r["id"]))

def safe_merge_team(db, keep_id, remove_id):
    if keep_id==remove_id:
        return
    a,b=[db.execute("SELECT * FROM teams WHERE id=?",(i,)).fetchone() for i in (keep_id,remove_id)]
    if not a or not b or a["sport"]!=b["sport"] or (
            a["gender"]!="unknown" and b["gender"]!="unknown" and a["gender"]!=b["gender"]):
        raise ValueError("incompatible team identities")
    if a["country"] and b["country"] and country_key(a["country"])!=country_key(b["country"]):
        raise ValueError("different team countries")
    if db.execute("""SELECT 1 FROM match_participants a JOIN match_participants b
        ON a.match_id=b.match_id WHERE a.team_id=? AND b.team_id=? LIMIT 1""",
        (keep_id,remove_id)).fetchone():
        raise ValueError("teams have played one another")
    if a["gender"]=="unknown" and b["gender"]!="unknown":
        db.execute("UPDATE teams SET gender=? WHERE id=?",(b["gender"],keep_id))
    if not a["country"] and b["country"]:
        db.execute("UPDATE teams SET country=? WHERE id=?",(b["country"],keep_id))
    merge_teams(db,keep_id,remove_id)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sportsapi_schedule_checks_v2'").fetchone():
        db.execute("""UPDATE OR IGNORE sportsapi_schedule_checks_v2 SET entity_id=?
                      WHERE entity_kind='team' AND entity_id=?""",(keep_id,remove_id))
        db.execute("DELETE FROM sportsapi_schedule_checks_v2 WHERE entity_kind='team' AND entity_id=?",(remove_id,))

def merge_fixture_records(db, keep_id, remove_id):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='odds_events'").fetchone():
        db.execute("UPDATE odds_events SET match_id=? WHERE match_id=?",(keep_id,remove_id))
    merge_matches(db,keep_id,remove_id)


def _participant(db: sqlite3.Connection, *, scope: Scope, comp_id: int, provider: str,
                 external_id: str | int, name: str, tennis: bool) -> int:
    gender = _gender_for_party(scope,name) if not tennis else scope.gender
    resolver = resolve_player if tennis else resolve_team
    id_ = resolver(db,scope.sport,provider,external_id,name,gender=gender)
    if id_ is None:
        raise ValueError("Missing participant provider ID")
    table, mapping, fk = (("players","player_external_ids","player_id") if tennis else
                          ("teams","team_external_ids","team_id"))
    current = db.execute(f"SELECT gender,name FROM {table} WHERE id=?",(id_,)).fetchone()
    if current and current["gender"] not in ("unknown",gender) and gender != "unknown":
        raise ValueError("Provider participant reused across incompatible genders")
    if current and current["gender"] == "unknown" and gender != "unknown":
        db.execute(f"UPDATE {table} SET gender=? WHERE id=?", (gender,id_))
    return id_


def _party_match(a: sqlite3.Row, b: sqlite3.Row, sport: str) -> bool:
    if a["gender"] not in (None,"unknown") and b["gender"] not in (None,"unknown") and (
            a["gender"] != b["gender"]):
        return False
    left_stem,left_div,left_gender = identity_parts(a["name"],a["gender"])
    right_stem,right_div,right_gender = identity_parts(b["name"],b["gender"])
    left = {"sport":sport,"name":a["name"],"gender":left_gender,
            "division":left_div,"country":a["country"]}
    right = {"sport":sport,"name":b["name"],"gender":right_gender,
             "division":right_div,"country":b["country"]}
    return bool(compatible(left,right)[0] and left_stem == right_stem)


def _parties(db: sqlite3.Connection, id_: int, sport: str) -> list[sqlite3.Row]:
    table = "players" if sport == "tennis" else "teams"
    field = "player_id" if sport == "tennis" else "team_id"
    return db.execute(f"""
        SELECT p.position,e.id,e.name,e.gender,e.country FROM match_participants p
        JOIN {table} e ON e.id=p.{field}
        WHERE p.match_id=? ORDER BY p.position
    """,(id_,)).fetchall()


def _link_unique_match(db: sqlite3.Connection, match_id: int, provider: str,
                       sport: str, comp_id: int, kickoff: str) -> int | None:
    new_parties = _parties(db,match_id,sport)
    if len(new_parties) != 2:
        return None
    candidates = db.execute("""
        SELECT m.id FROM canonical_matches m WHERE m.sport=? AND m.competition_id=?
          AND m.id<>? AND ABS((julianday(m.kickoff_utc)-julianday(?))*86400)<=900
          AND NOT EXISTS (SELECT 1 FROM match_external_ids x
                          WHERE x.match_id=m.id AND x.provider=?)
    """,(sport,comp_id,match_id,kickoff,provider)).fetchall()
    matches = []
    for row in candidates:
        old = _parties(db,int(row[0]),sport)
        if len(old) == 2 and all(
                (_party_match(a,b,sport) if sport=="tennis" else a["id"]==b["id"])
                for a,b in zip(new_parties,old)):
            matches.append((int(row[0]),old))
    if len(matches) != 1:
        return None
    old_id, old_parties = matches[0]
    for new, old in zip(new_parties,old_parties):
        if new["id"] == old["id"]:
            continue
        if sport == "tennis":
            merge_players(db,int(old["id"]),int(new["id"]))
        else:
            raise ValueError("Team IDs differ; resolve via provider search first")
    merge_fixture_records(db,old_id,match_id)
    return old_id


def import_target_fixture(db: sqlite3.Connection, *, known_teams_only: bool = False, **fixture) -> ImportResult:
    """Admit one requested fixture atomically; reject before creating objects."""
    sport = fixture["sport"]
    decision = classify(sport,fixture["provider"],fixture.get("league_id"),
                        fixture.get("league_name"),fixture.get("league_country"),
                        fixture.get("home_name"),fixture.get("away_name"))
    if not decision.scope:
        return ImportResult("skipped",decision.reason)
    required = ("fixture_id","home_id","home_name","away_id","away_name")
    if any(fixture.get(key) is None or not str(fixture[key]).strip() for key in required):
        return ImportResult("skipped","missing_provider_identity")
    kickoff = _kickoff(fixture.get("kickoff"))
    if not kickoff:
        return ImportResult("skipped","missing_or_ambiguous_kickoff")
    scope = decision.scope
    init_catalog(db)
    db.execute("SAVEPOINT scoped_match")
    try:
        if known_teams_only and sport!="tennis":
            for side in ("home","away"):
                if not db.execute("""SELECT 1 FROM team_external_ids
                        WHERE provider=? AND sport=? AND external_id=?""",
                        (fixture["provider"],sport,str(fixture[side+"_id"]))).fetchone():
                    raise ValueError("unmapped_opponent")
        comp_id = _competition(db,scope,fixture["provider"],fixture.get("league_id"))
        home = _participant(db,scope=scope,comp_id=comp_id,provider=fixture["provider"],
                            external_id=fixture["home_id"],name=str(fixture["home_name"]),
                            tennis=sport=="tennis")
        away = _participant(db,scope=scope,comp_id=comp_id,provider=fixture["provider"],
                            external_id=fixture["away_id"],name=str(fixture["away_name"]),
                            tennis=sport=="tennis")
        if home == away:
            raise ValueError("same canonical participant on both sides")
        existing = db.execute("""
            SELECT m.competition_id FROM canonical_matches m
            JOIN match_external_ids x ON x.match_id=m.id
            WHERE x.provider=? AND x.sport=? AND x.external_id=?
        """,(fixture["provider"],sport,str(fixture["fixture_id"]))).fetchone()
        if existing and existing[0] != comp_id:
            raise ValueError("Existing provider fixture moved to a different competition")
        match_id = upsert_match(
            db,provider=fixture["provider"],sport=sport,
            external_id=fixture["fixture_id"],kickoff=kickoff,
            status=fixture.get("status"),competition_id=comp_id,
            home_team_id=home if sport!="tennis" else None,
            away_team_id=away if sport!="tennis" else None,
            home_player_id=home if sport=="tennis" else None,
            away_player_id=away if sport=="tennis" else None,
            season=fixture.get("season"))
        linked_id = _link_unique_match(db,match_id,fixture["provider"],sport,comp_id,kickoff)
        db.execute("RELEASE SAVEPOINT scoped_match")
        return ImportResult("linked" if linked_id is not None else "stored",
                            "allowed",linked_id if linked_id is not None else match_id)
    except (ValueError,sqlite3.IntegrityError) as exc:
        db.execute("ROLLBACK TO SAVEPOINT scoped_match")
        db.execute("RELEASE SAVEPOINT scoped_match")
        return ImportResult("skipped",str(exc))
