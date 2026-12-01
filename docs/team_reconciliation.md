# Experimental multi-pass team reconciliation

This experiment operates **only on existing SQLite data**. It makes **zero** sports API calls, **zero** Groq calls, and **zero** database changes. It does not call `merge_teams`, even for high-confidence candidates. All outcomes are proposals for human review.

It complements the broader [team identity audit](team_identity_audit.md): the audit surfaces duplicates and calendar anomalies, whereas this script tries to infer **which records may be the same entity** using known opponent identities and multiple fixtures.

## On the VPS

```bash
cd /opt/SportBot
git pull --ff-only origin main
docker compose build sportbot

# All four team sports, up to five successive inference passes.
docker compose run --rm sportbot python scripts/reconcile_teams.py

# Focus console output on one club (the underlying graph still processes all clubs).
docker compose run --rm sportbot python scripts/reconcile_teams.py \
  --sport football --name "Manchester United" \
  --output outputs/identity/manchester_reconciliation.json

# Inspect gender labels inferred from team names and existing tournaments:
docker compose run --rm sportbot python scripts/mark_team_genders.py

# Only after reviewing the list, persist safe women's labels to teams.gender:
docker compose run --rm sportbot python scripts/mark_team_genders.py --apply
```

The report is mounted on the host at `outputs/identity/reconciliation.json` by default. It contains:

- `summary`: team count, candidate pairs, teams with stored rosters, proposed links and unresolved categories;
- `passes`: how many **virtual** links were proposed at each iteration;
- `proposed_groups`: canonical team IDs, spellings and mapped source IDs that the local graph suggests belong together;
- `proposed_links`: match evidence and the inference pass;
- `summary.gender_labels`: inferred `women`, `men`, `unknown`, `ambiguous`, `conflict` counts;
- `gender_review_examples`: teams with inconsistent or insufficient gender evidence;
- `review_examples`: up to 100 unresolved pairs by default, prioritized by calendar conflict and matching fixtures;
- `limitations`: assumptions and review cautions.

Options: `--db`, `--output`, `--sport`, `--name` (console-only filter), `--max-passes` (default 5), `--limit` (console rows), `--detail-limit` (unresolved examples in JSON; increase only if needed).

## How proposals are formed

1. Block candidate names by sport, conservative spelling variants, gender and team category (main / U19 / reserve). Placeholder participants like `TBD` and `Winner of ...` are excluded.
2. For each pair, compare canonical match time (within 15 minutes), home/away position, competition and opponent. Already unified opponent IDs provide stronger evidence than similar opponent names.
   Known alternative club spellings (e.g. `Willem II` / `Willem II Tilburg`, `Slavia Prague` / `SK Slavia Praha`) and limited exact competition aliases are recognized locally. Unknown opponent aliases are **not** automatically counted as a hard schedule contradiction.
3. Require at least **two matching games from disjoint provider source sets**, including a previously linked opponent, or **three** such matches without a known opponent. These thresholds are conservative heuristics, not calibrated statistical probabilities.
4. Stop virtual linking if calendar conflicts, explicit country/gender incompatibility, or an incompatibility with another member of the proposed group appears.
5. Repeat until no new virtual identities appear or the pass budget is reached. Newly proposed identities become opponent anchors only **inside this run**.

Report grades:

| Grade | Meaning |
|---|---|
| `high_evidence` | Would satisfy match evidence thresholds, but is not automatically stored or merged. |
| `needs_review` | Some fixtures align, but evidence is not sufficient for a virtual link. |
| `schedule_conflict` | Likely duplicate records have contradictory close-together fixtures. Could indicate wrong source data, not a different club. |
| `name_only` | Spelling-compatible but no compatible matches in the imported schedule. |

The current roster collection is incomplete, so player overlaps **are not used as identity evidence yet**; the report states how many team records have a stored roster. League/season detail, location, player birth dates and official sites could strengthen later passes but must be validated per sport/provider.

### Women's teams: safe tagging

The `teams.gender` column already exists. `mark_team_genders.py` scans **stored data only**. It identifies explicit women's team names (`Women`, `W`, `Frauen`, etc.) or records whose **entire saved fixture history** is in explicitly women's tournaments (`Women's Super League`, `Liga F Moeve`, etc.). Generic tournaments like `Premier League` do not imply men's football.

Without `--apply` the marker is completely read-only. With `--apply`, it changes only `teams.gender='unknown'` into `women` for unambiguous records. Existing `men` or `women` labels are never overwritten. Teams with conflicting men's/women's competition evidence, or a mixture of women's and unlabeled competitions, remain unmodified and cannot be virtually linked by the reconciliation script until reviewed. No fixture, news, provider mapping or team row is merged or deleted. Repeat the command after importing new fixtures if you want persistent tags for newly discovered teams.

The demo Telegram bot displays `♀ женская команда` when the label is stored. It does not pretend an unlabeled team is men's.

### Important limits

The script does not guarantee that the existing multi-provider team mappings are correct. Several provider IDs may have been previously linked using incomplete schedule evidence. If source data is wrong, graph propagation can amplify a mistake; the resulting proposals **must not** be sent to `catalog.py merge-teams` en masse.

In particular, Manchester United has an observed inconsistent Brighton fixture in one source. A verified *club identity* does not automatically validate every imported *fixture*. Keep those checks separate.
