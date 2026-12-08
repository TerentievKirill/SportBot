import tempfile
import unittest
from pathlib import Path

from storage import connect, create_bet, record_skip, settle_bet, summary, get_state, set_state


class VirtualLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.temp.name) / "ledger.sqlite3")

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def test_reserve_and_win(self):
        bet_id = create_bet(
            self.db, match_key="match-1", match_name="Home — Away",
            kickoff_utc="2026-12-09T18:00:00Z", selection="П1",
            probability=0.61, odds=1.8, bookmaker="Olimpbet",
            stake=2000,
        )
        self.assertIsNotNone(bet_id)
        self.assertEqual(summary(self.db)["balance"], 98000)
        self.assertIsNone(create_bet(
            self.db, match_key="match-1", match_name="Home — Away",
            kickoff_utc=None, selection="П1", probability=0.61,
            odds=1.8, bookmaker="Olimpbet", stake=2000,
        ))
        settled = settle_bet(self.db, bet_id, won=True, result="2:0")
        self.assertEqual(settled["payout"], 3600)
        self.assertEqual(settled["profit"], 1600)
        self.assertEqual(summary(self.db)["balance"], 101600)
        self.assertIsNone(settle_bet(self.db, bet_id, won=True, result="2:0"))

    def test_loss_and_skip(self):
        bet_id = create_bet(
            self.db, match_key="match-2", match_name="A — B",
            kickoff_utc=None, selection="П2", probability=0.55,
            odds=2.1, bookmaker="Winline", stake=1500,
        )
        settled = settle_bet(self.db, bet_id, won=False, result="1:1")
        self.assertEqual(settled["profit"], -1500)
        self.assertEqual(summary(self.db)["balance"], 98500)
        self.assertEqual(summary(self.db)["net_profit"], -1500)
        self.assertTrue(record_skip(
            self.db, match_key="match-3", match_name="C — D",
            kickoff_utc=None, probability=0.49, reason="probability_below_threshold",
        ))
        self.assertEqual(summary(self.db)["skipped"], 1)

    def test_persistent_app_state(self):
        set_state(self.db, "telegram_update_offset", "123")
        self.assertEqual(get_state(self.db, "telegram_update_offset"), "123")
        self.assertEqual(get_state(self.db, "missing", "fallback"), "fallback")


if __name__ == "__main__":
    unittest.main()
