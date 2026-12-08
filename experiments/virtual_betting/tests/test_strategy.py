import unittest

from strategy import stake_for_probability


class StakeLadderTests(unittest.TestCase):
    def test_ladder_boundaries(self):
        expected = {
            0.49: 0, 0.50: 500, 0.5499: 500, 0.55: 1_000,
            0.5999: 1_000, 0.60: 1_500, 0.65: 2_000,
            0.70: 2_500, 0.75: 3_000, 0.80: 3_500,
            0.85: 4_000, 0.99: 4_000,
        }
        for probability, stake in expected.items():
            with self.subTest(probability=probability):
                self.assertEqual(stake_for_probability(probability), stake)


if __name__ == "__main__":
    unittest.main()
