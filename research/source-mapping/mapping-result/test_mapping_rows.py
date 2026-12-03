import unittest

from resolver import Ref, mapping_rows


class MappingRowsTest(unittest.TestCase):
    def test_previous_id_survives_adding_lexicographically_earlier_provider(self):
        xbet = Ref("xbet", "100")
        flash = Ref("flashscore", "NativeID")
        previous_id = mapping_rows("participants", "football", [frozenset({xbet})])[0]["id"]
        row, = mapping_rows("participants", "football", [frozenset({flash, xbet})], {xbet: previous_id})
        self.assertEqual(row["id"], previous_id)
        self.assertEqual(row["flashscore"], ["NativeID"])
        self.assertEqual(row["xbet"], ["100"])

    def test_previous_ids_prevent_implicit_merge(self):
        xbet = Ref("xbet", "100")
        flash = Ref("flashscore", "NativeID")
        with self.assertRaisesRegex(ValueError, "merge existing"):
            mapping_rows("matches", "football", [frozenset({flash, xbet})],
                         {flash: "internal-first", xbet: "internal-second"})

    def test_previous_id_prevents_implicit_split(self):
        xbet = Ref("xbet", "100")
        flash = Ref("flashscore", "NativeID")
        with self.assertRaisesRegex(ValueError, "split existing"):
            mapping_rows("matches", "football", [frozenset({flash}), frozenset({xbet})],
                         {flash: "internal-only", xbet: "internal-only"})

    def test_generated_ids_and_rows_independent_of_group_order(self):
        groups = [
            frozenset({Ref("olimpbet", "1"), Ref("flashscore", "NativeID")}),
            frozenset({Ref("winline", "1"), Ref("xbet", "1")}),
        ]
        forward = mapping_rows("competitions", "football", groups)
        backward = mapping_rows("competitions", "football", reversed(groups))
        self.assertEqual(forward, backward)
        self.assertEqual(len({row["id"] for row in forward}), 2)
