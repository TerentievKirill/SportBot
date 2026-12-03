"""Inspect a mapping example and optionally compare it with generated mappings."""

import argparse
from collections import Counter, defaultdict
from itertools import combinations, product
import json
from pathlib import Path


SECTIONS = (
    "sports", "competitions", "participants", "matches", "players", "venues",
    "cities", "markets", "outcomes",
)
PROVIDERS = ("olimpbet", "winline", "xbet", "flashscore")


def nonempty_string(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def inspect_mapping(mapping):
    """Return structural findings and index source identifiers in their typed scopes."""
    if not isinstance(mapping, dict):
        return {"errors": ["Expected a JSON object at the top level"]}, {}, set()

    errors = []
    summary = {}
    owners = {}
    edges = set()
    id_sections = defaultdict(set)
    for section in SECTIONS:
        rows = mapping.get(section)
        if not isinstance(rows, list):
            errors.append(f"{section}: expected an array")
            continue
        counts_by_provider = Counter({name: 0 for name in PROVIDERS})
        counts_by_overlap = Counter()
        counts_by_sport = Counter()
        internal_ids = set()
        for position, row in enumerate(rows, start=1):
            path = f"{section}[{position}]"
            if not isinstance(row, dict) or not nonempty_string(row.get("id")):
                errors.append(f"{path}: expected an object with a nonempty string id")
                continue
            internal_id = row["id"]
            if internal_id in internal_ids:
                errors.append(f"{path}: duplicate internal identifier {internal_id!r}")
            internal_ids.add(internal_id)
            sport = row.get("sport")
            if "sport" in row and not nonempty_string(sport):
                errors.append(f"{path}: expected a nonempty string sport")
                continue
            counts_by_sport[internal_id if section == "sports" else (sport or "")] += 1
            scope = (section, "" if section == "sports" else (sport or ""))
            source_keys = []
            for provider in PROVIDERS:
                identifiers = row.get(provider)
                if not isinstance(identifiers, list) or not all(map(nonempty_string, identifiers)):
                    errors.append(f"{path}.{provider}: expected an array of nonempty strings")
                    continue
                keys = []
                for identifier in identifiers:
                    key = (*scope, provider, identifier)
                    if key in owners:
                        errors.append(
                            f"{path}.{provider}: duplicate source identifier {identifier!r} "
                            f"in scope {scope!r}, first used by {owners[key]!r}"
                        )
                        continue
                    owners[key] = internal_id
                    keys.append(key)
                    id_sections[(provider, identifier)].add(section)
                if keys:
                    counts_by_provider[provider] += len(keys)
                    source_keys.append(keys)
            counts_by_overlap[len(source_keys)] += 1
            if not source_keys:
                errors.append(f"{path}: expected at least one source identifier")
            for left, right in combinations(source_keys, 2):
                edges.update(product(left, right))
        summary[section] = {
            "rows": len(rows),
            "rows_by_sport": dict(sorted(counts_by_sport.items())),
            "rows_by_provider_count": dict(sorted(counts_by_overlap.items())),
            "identifiers_by_provider": dict(counts_by_provider),
        }

    cross_section_reuse = [
        {"provider": provider, "source_id": identifier, "sections": sorted(sections)}
        for (provider, identifier), sections in sorted(id_sections.items())
        if len(sections) > 1
    ]
    findings = {
        "errors": errors,
        "sections": summary,
        "cross_provider_edges": len(edges),
        "cross_section_id_reuse": cross_section_reuse,
    }
    return findings, owners, edges


def compare_edges(example_edges, generated_owners, generated_edges):
    """Classify sample links by overlap with independently generated identifiers."""
    statuses = defaultdict(Counter)
    for edge in sorted(example_edges):
        left, right = edge
        if edge in generated_edges:
            status = "same_generated_row"
        else:
            observed = sum(key in generated_owners for key in edge)
            status = ("no_endpoint_observed", "one_endpoint_observed", "separate_generated_rows")[observed]
        statuses[left[0]][status] += 1
    generated_only = Counter(left[0] for left, _ in generated_edges - example_edges)
    return {
        section: {
            "example_edges_by_status": dict(sorted(statuses[section].items())),
            "generated_edges_outside_example": generated_only[section],
        }
        for section in SECTIONS
    }


def read_mapping(path):
    with path.open(encoding="utf-8-sig") as source:
        return json.load(source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("example", type=Path)
    parser.add_argument("--generated", type=Path)
    args = parser.parse_args()
    example_summary, _, example_edges = inspect_mapping(read_mapping(args.example))
    report = {"example": example_summary}
    if args.generated:
        generated_summary, generated_owners, generated_edges = inspect_mapping(read_mapping(args.generated))
        report["generated"] = generated_summary
        if not (example_summary["errors"] or generated_summary["errors"]):
            report["comparison"] = compare_edges(example_edges, generated_owners, generated_edges)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(any(findings["errors"] for key, findings in report.items() if key != "comparison"))


if __name__ == "__main__":
    raise SystemExit(main())
