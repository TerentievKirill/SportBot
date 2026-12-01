# Team identity audit (read-only)

`scripts/audit_teams.py` examines the **existing canonical SQLite** for likely duplicate team records and schedule conflicts. It does not request any sports API, call an LLM, edit SQLite, or merge clubs. The report is **review evidence only**.

The catalog already supports multiple provider IDs for one canonical team via `team_external_ids`, and manual merging via `catalog.py merge-teams`. This audit helps decide which records deserve investigation **before** using those existing facilities.

## Run on the VPS (Docker)

```bash
docker compose run --rm sportbot python scripts/audit_teams.py

# View only Manchester candidates in the console; JSON still contains every group.
docker compose run --rm sportbot python scripts/audit_teams.py --sport football --name Manchester --limit 30

# Show more groups in the console without changing or querying providers.
docker compose run --rm sportbot python scripts/audit_teams.py --limit 100
```

The complete JSON report is saved at `outputs/identity/team_audit.json` on the host (assuming the standard Compose outputs volume). It includes all candidate groups, both teams' internal IDs, their external provider IDs, match counts, matched-fixture examples, suspicious scheduling overlaps, and warnings. Console output is limited to 20 groups by default.

Arguments: `--db PATH`, `--output PATH`, `--sport football|hockey|basketball|volleyball`, `--name SUBSTRING` (console-only filter), and `--limit NUMBER`. Tennis uses individual player identities, so it is not part of this **team** audit.

## What the results mean

| Grade | Meaning | Action |
|---|---|---|
| `unverified_candidate` | Names (or conservative aliases like `Man Utd` / `Manchester United`) look alike, with no corroborating fixture. | Examine IDs, team category, country and competitions. |
| `matching_fixtures` | At least one same-opponent, same-home/away, compatible-competition fixture at nearly the same kickoff (±15 minutes). | Stronger candidate, **not proof**. Verify against an independent schedule before merging. |
| `schedule_conflict` | Two likely-identical team records have fixtures against different opponents within a sport-specific short interval. | Investigate individual fixtures and sources first; merging alone will preserve the bad fixture. |

The audit protects explicitly different women's and age-group teams from same-name merging and excludes explicit country conflicts. Missing gender/country stays a warning. Incomplete, erroneous, or vaguely named provider records can still yield false candidates or conceal true duplicates.

**Do not automatically merge every suggested candidate.** Use the existing `catalog.py teams --name "..."` and `catalog.py matches --team "..."` for more context, check actual competition and kickoff evidence, then use `catalog.py merge-teams --keep ID --remove ID --yes` only for verified identical clubs. Preserve a database backup before any manual merge.

The script's `summary.teams_with_multiple_providers` counts entries already carrying two or more distinct provider IDs; those identities are **already unified** in `team_external_ids`. The `candidate_groups` count refers to separate canonical team rows that may still be duplicates.
