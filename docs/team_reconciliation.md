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
```

The report is mounted on the host at `outputs/identity/reconciliation.json` by default. It contains:

- `summary`: team count, candidate pairs, teams with stored rosters, proposed links and unresolved categories;
- `passes`: how many **virtual** links were proposed at each iteration;
- `proposed_groups`: canonical team IDs, spellings and mapped source IDs that the local graph suggests belong together;
- `proposed_links`: match evidence and the inference pass;
- `review_examples`: up to 100 unresolved pairs by default, prioritized by calendar conflict and matching fixtures;
- `limitations`: assumptions and review cautions.

Options: `--db`, `--output`, `--sport`, `--name` (console-only filter), `--max-passes` (default 5), `--limit` (console rows), `--detail-limit` (unresolved examples in JSON; increase only if needed).

## How proposals are formed

1. Block candidate names by sport, conservative spelling variants, gender and team category (main / U19 / reserve). Placeholder participants like `TBD` and `Winner of ...` are excluded.
2. For each pair, compare canonical match time (within 15 minutes), home/away position, competition and opponent. Already unified opponent IDs provide stronger evidence than similar opponent names.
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

### Important limits

The script does not guarantee that the existing multi-provider team mappings are correct. Several provider IDs may have been previously linked using incomplete schedule evidence. If source data is wrong, graph propagation can amplify a mistake; the resulting proposals **must not** be sent to `catalog.py merge-teams` en masse.

In particular, Manchester United has an observed inconsistent Brighton fixture in one source. A verified *club identity* does not automatically validate every imported *fixture*. Keep those checks separate.
