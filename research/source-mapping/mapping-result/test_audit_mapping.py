import unittest

from audit_mapping import SECTIONS, compare_edges, inspect_mapping


def mapping(section, *rows):
    result = {name: [] for name in SECTIONS}
    result[section] = list(rows)
    return result


def row(internal_id, sport, olimpbet=(), winline=(), xbet=(), flashscore=()):
    return {
        "id": internal_id,
        "sport": sport,
        "olimpbet": list(olimpbet),
        "winline": list(winline),
        "xbet": list(xbet),
        "flashscore": list(flashscore),
    }


class AuditMappingTest(unittest.TestCase):
    def test_same_source_id_is_scoped_by_sport_and_section(self):
        source = mapping(
            "participants",
            row("team", "football", xbet=["10"]),
            row("athlete", "tennis", xbet=["10"]),
        )
        source["competitions"] = [row("league", "football", xbet=["10"])]
        findings, owners, _ = inspect_mapping(source)
        self.assertEqual(findings["errors"], [])
        self.assertEqual(len(owners), 3)
        self.assertEqual(findings["cross_section_id_reuse"], [
            {"provider": "xbet", "source_id": "10", "sections": ["competitions", "participants"]},
        ])

    def test_duplicate_same_sport_has_two_owners(self):
        source = mapping(
            "participants",
            row("first", "football", xbet=["10"]),
            row("second", "football", winline=["21"], xbet=["10"]),
        )
        findings, owners, edges = inspect_mapping(source)
        self.assertIn("duplicate source identifier", findings["errors"][0])
        self.assertEqual(owners[("participants", "football", "xbet", "10")], "first")
        self.assertEqual(edges, set())

    def test_sport_identifiers_are_unique_across_all_sport_rows(self):
        first = row("football", "football", xbet=["1"])
        second = row("hockey", "hockey", xbet=["1"])
        del first["sport"], second["sport"]
        findings, owners, _ = inspect_mapping(mapping("sports", first, second))
        self.assertIn("duplicate source identifier", findings["errors"][0])
        self.assertEqual(owners[("sports", "", "xbet", "1")], "football")

    def test_ids_remain_opaque(self):
        source = mapping("matches", row("event", "football", xbet=["001", "1", "A", "a"]))
        findings, owners, _ = inspect_mapping(source)
        self.assertEqual(findings["errors"], [])
        self.assertEqual(len(owners), 4)

    def test_edges_ignore_internal_id_and_report_coverage(self):
        example = mapping(
            "matches",
            row("shared", "football", olimpbet=["a"], winline=["b"], xbet=["c"], flashscore=["d"]),
            row("absent", "football", xbet=["e"], flashscore=["f"]),
        )
        generated = mapping(
            "matches",
            row("generated_1", "football", olimpbet=["a"], winline=["b"]),
            row("generated_2", "football", xbet=["c"], flashscore=["g"]),
        )
        _, _, example_edges = inspect_mapping(example)
        _, generated_owners, generated_edges = inspect_mapping(generated)
        report = compare_edges(example_edges, generated_owners, generated_edges)
        self.assertEqual(report["matches"], {
            "example_edges_by_status": {
                "no_endpoint_observed": 1,
                "one_endpoint_observed": 3,
                "same_generated_row": 1,
                "separate_generated_rows": 2,
            },
            "generated_edges_outside_example": 1,
        })


if __name__ == "__main__":
    unittest.main()
