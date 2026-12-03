from struct import pack_into
import unittest

from winline_binary import decode_events


def single_event_snapshot():
    """Construct a fixture with one event, two participants and one outcome."""
    data = bytearray(336)

    def number(position, value, encoding="I"):
        pack_into("<" + encoding, data, position, value)

    def table(vtable, position, size, fields):
        number(position, position - vtable, "i")
        number(vtable, 4 + 2 * (max(fields) + 1), "H")
        number(vtable + 2, size, "H")
        for index, offset in fields.items():
            number(vtable + 4 + 2 * index, offset, "H")

    def pointer(position, destination):
        number(position, destination - position)

    def string(position, value):
        value = value.encode("utf-8")
        number(position, len(value))
        data[position + 4:position + 4 + len(value)] = value

    def vector(position, destinations):
        number(position, len(destinations))
        for index, destination in enumerate(destinations):
            pointer(position + 4 + 4 * index, destination)

    pointer(0, 16)
    table(4, 16, 8, {3: 4})
    pointer(20, 24)
    vector(24, [112])
    table(36, 112, 44, {0: 4, 8: 8, 9: 12, 10: 16, 11: 24, 14: 32, 15: 36, 33: 40})
    number(116, 123)
    number(120, 149)
    number(124, 1370)
    number(128, 92)
    number(136, 1796328000000, "Q")
    pointer(144, 156)
    vector(156, [176, 196])
    table(168, 176, 12, {0: 4, 1: 8})
    table(188, 196, 12, {0: 4, 1: 8})
    number(180, 11)
    number(200, 22)
    pointer(184, 208)
    pointer(204, 216)
    string(208, "Home")
    string(216, "Away")
    pointer(152, 224)
    string(224, "sr=1")
    pointer(148, 232)
    vector(232, [260])
    table(240, 260, 16, {0: 4, 1: 8, 7: 12})
    number(264, 18)
    pointer(268, 276)
    string(276, "total=2.5")
    pointer(272, 292)
    vector(292, [312])
    table(300, 312, 16, {0: 4, 1: 8, 3: 12})
    number(316, 12)
    number(320, 172)
    number(324, 1)
    return bytes(data)


class WinlineBinaryTest(unittest.TestCase):
    def test_event_identity_without_markets(self):
        self.assertEqual(list(decode_events(single_event_snapshot())), [
            {
                "id": 123,
                "sport_id": 149,
                "category_id": 1370,
                "tournament_id": 92,
                "scheduled": 1796328000000,
                "tracker_ref": "sr=1",
                "competitors": [{"id": 11, "name": "Home"}, {"id": 22, "name": "Away"}],
            },
        ])

    def test_markets_keep_id_specifiers_and_raw_flag(self):
        event, = decode_events(single_event_snapshot(), include_markets=True)
        self.assertEqual(event["markets"], [
            {
                "id": 18, "specifiers": "total=2.5",
                "outcomes": [{"id": 12, "odds": 1.72, "binary_field3_present": True}],
            },
        ])

    def test_truncated_vector_is_rejected(self):
        payload = single_event_snapshot()[:28]
        with self.assertRaisesRegex(ValueError, "vector outside"):
            list(decode_events(payload))

    def test_excluding_market_data_avoids_parsing_it(self):
        payload = single_event_snapshot()[:232]
        self.assertEqual(next(decode_events(payload))["id"], 123)
        with self.assertRaisesRegex(ValueError, "scalar outside"):
            list(decode_events(payload, include_markets=True))


if __name__ == "__main__":
    unittest.main()
