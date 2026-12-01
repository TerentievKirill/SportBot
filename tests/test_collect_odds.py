"""Offline coverage for full-line odds persistence and batching.

Run: python -m unittest discover -s tests -p 'test_collect_odds.py'
"""
from __future__ import annotations

import sqlite3
import sys
import unittest
import io
import os
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/"scripts"))

from catalog_db import import_fixture, init_catalog
from collect_odds import collect_api_sports, collect_odds_api_io, collect_the_odds_api, main
from odds_store import init_odds, link_verified_event, save_event


class FakeApi:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []
        self.used = 0
        self.max_requests = 100

    def get(self,sport,path,params):
        self.used += 1
        self.calls.append((sport,path,params))
        return next(self.replies)


class OddsTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        init_catalog(self.db)
        init_odds(self.db)

    def tearDown(self):
        self.db.close()

    def test_api_sports_saves_every_market_with_time_history(self):
        canonical = import_fixture(self.db,provider="api-sports",sport="football",
            fixture_id="42",kickoff="2026-12-04T12:00:00Z",status="NS",
            league_id="39",league_name="Premier League",
            home_id="1",home_name="Home",away_id="2",away_name="Away")
        event={"fixture":{"id":42,"date":"2026-12-04T12:00:00Z"},
               "league":{"id":39,"name":"Premier League"},
               "bookmakers":[{"id":6,"name":"Book A","bets":[
                   {"id":1,"name":"Match Winner","values":[
                       {"value":"Home","odd":"1.95"},{"value":"Away","odd":"2.10"}]},
                   {"id":5,"name":"Total - 1st Half","values":[
                       {"value":"Over 1.5","odd":"2.22"}]}]}],
               "strange_provider_field":{"preserve":"yes"}}
        api=FakeApi([{"response":[event],"paging":{"total":2}},
                     {"response":[dict(event,fixture={"id":43})],"paging":{"total":2}}])
        self.assertEqual((2,6),collect_api_sports(self.db,api,"football",None,None,None,"2026-12-04"))
        self.assertEqual([1,2],[call[2]["page"] for call in api.calls])
        row=self.db.execute("SELECT match_id FROM odds_events WHERE external_id='42'").fetchone()
        self.assertEqual(canonical,row["match_id"])
        self.assertEqual(2,self.db.execute(
            "SELECT COUNT(*) FROM odds_snapshots WHERE raw_event LIKE '%strange_provider_field%'").fetchone()[0])
        changed=dict(event)
        changed["bookmakers"]=[{"id":6,"name":"Book A","bets":[
            {"id":1,"name":"Match Winner","values":[{"value":"Home","odd":"2.00"}]}]}]
        save_event(self.db,"api-sports","football",changed,fetched_at="2026-12-03T12:00:00Z")
        self.db.commit()
        history=self.db.execute("""
            SELECT q.price FROM odds_quotes q JOIN odds_snapshots s ON s.id=q.snapshot_id
            WHERE s.external_id='42' AND q.market_name='Match Winner'
              AND q.outcome_name='Home' ORDER BY s.id
        """).fetchall()
        self.assertEqual([1.95,2.0],[row[0] for row in history])

    def test_the_odds_api_fetches_league_in_one_call(self):
        sample={"id":"event123","sport_key":"soccer_epl","sport_title":"EPL",
                "commence_time":"2026-12-05T12:30:00Z","home_team":"Chelsea",
                "away_team":"Liverpool","bookmakers":[{"key":"betfair","title":"Betfair",
                    "markets":[{"key":"h2h","last_update":"2026-12-01T12:00:00Z",
                      "outcomes":[{"name":"Chelsea","price":2.3},
                                  {"name":"Draw","price":3.2}]},
                     {"key":"totals","outcomes":[{"name":"Over","point":2.5,"price":1.9}]}]}]}
        api=FakeApi([[sample]])
        self.assertEqual((1,3),collect_the_odds_api(self.db,api,"football","soccer_epl",
                                                     None,"h2h,spreads,totals","eu"))
        self.assertEqual(1,len(api.calls))
        self.assertEqual(None,self.db.execute(
            "SELECT match_id FROM odds_events").fetchone()["match_id"])
        self.assertEqual("2.5",self.db.execute(
            "SELECT line FROM odds_quotes WHERE market_name='totals'").fetchone()[0])

    def test_api_sports_pagination_can_resume_at_page_two(self):
        api=FakeApi([{"response":[{"fixture":{"id":123}}],"paging":{"total":3}}])
        api.max_requests=1
        self.assertEqual((1,0),collect_api_sports(self.db,api,"football",None,None,None,
                                                  "2026-12-01",start_page=2))
        self.assertEqual([2],[call[2]["page"] for call in api.calls])

    def test_the_odds_api_can_discover_every_market_of_one_event(self):
        market_list={"bookmakers":[{"markets":[{"key":"h2h"},{"key":"team_totals"}]},
                                  {"markets":[{"key":"h2h"},{"key":"spreads"}]}]}
        event={"id":"abc","home_team":"A","away_team":"B",
               "bookmakers":[{"key":"book","title":"Book","markets":[
                   {"key":"team_totals","outcomes":[
                       {"name":"Over","description":"A","point":1.5,"price":1.85}]}]}]}
        api=FakeApi([market_list,event])
        self.assertEqual((1,1),collect_the_odds_api(self.db,api,"football","soccer_epl",
                                                     "abc","h2h","eu",True))
        self.assertEqual(2,len(api.calls))
        self.assertEqual("h2h,spreads,team_totals",api.calls[1][2]["markets"])
        self.assertEqual("A: Over",self.db.execute(
            "SELECT outcome_name FROM odds_quotes").fetchone()[0])

    def test_odds_api_io_batches_ten_and_keeps_other_fields(self):
        ids=list(range(21))
        def event(n):
            return {"id":n,"home":"Club A","away":"Club B",
                    "bookmakers":{"Bet365":[{"name":"Totals 1st Set","updatedAt":"2026-12-01T10:00:00Z",
                       "odds":[{"hdp":"25.5","over":"1.92","under":"1.84"}]}]},
                    "extra":{"should_be_saved":True}}
        api=FakeApi([[event(n) for n in ids[:10]],
                     [event(n) for n in ids[10:20]],[event(20)]])
        result=collect_odds_api_io(self.db,api,"volleyball",None,
                                   ",".join(map(str,ids)),"Bet365",None)
        self.assertEqual((21,42),result)
        self.assertEqual(3,len(api.calls))
        self.assertTrue(all(len(call[2]["eventIds"].split(",")) <= 10 for call in api.calls))
        self.assertTrue(all("markets" not in call[2] for call in api.calls))
        self.assertEqual(21,self.db.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0])

    def test_verified_manual_link_and_reject_wrong_sport(self):
        match=import_fixture(self.db,provider="sportapi",sport="football",
            fixture_id="orig",kickoff="2026-12-05T12:30:00Z",status="NS",
            league_id="24",league_name="Premier League",
            home_id="1",home_name="Chelsea",away_id="2",away_name="Liverpool")
        save_event(self.db,"the-odds-api","football",{
            "id":"odds123","home_team":"Chelsea","away_team":"Liverpool"})
        with self.assertRaises(ValueError):
            link_verified_event(self.db,"the-odds-api","hockey","odds123",match)
        link_verified_event(self.db,"the-odds-api","football","odds123",match)
        self.assertEqual(match,self.db.execute("""
            SELECT match_id FROM odds_events WHERE provider='the-odds-api'
        """).fetchone()[0])


class MissingOddsApiIoKeyTests(unittest.TestCase):
    def test_unconfigured_odds_api_io_is_skipped_without_requests_or_db_access(self):
        for key in ("", "your_odds_api_io_key_here", "   "):
            with self.subTest(key=key), \
                 patch.dict(os.environ, {"ODDS_API_IO_KEY": key}, clear=True), \
                 patch("collect_odds.load_local_env"), \
                 patch("collect_odds.open_db") as open_db, \
                 patch("collect_odds.ApiClient") as client, \
                 patch.object(sys,"argv",["collect_odds.py","--provider","odds-api-io",
                                          "--sport","football"]), \
                 redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, main())
                self.assertIn("SKIP: Odds-API.io disabled", output.getvalue())
                open_db.assert_not_called()
                client.assert_not_called()


if __name__=="__main__":
    unittest.main()
