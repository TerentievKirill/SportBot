import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from bookmakers import ZipRun, parse_olimpbet, parse_winline, parse_xbet, sr_tracker
from resolver import Ref


def save_runs(path, source, runs):
    with ZipFile(path, "w") as archive:
        for name, files in runs.items():
            for relative, payload in files.items():
                archive.writestr(f"{source}/research_raw/{source}/{name}/{relative}", json.dumps(payload))


class BookmakerAdaptersTest(unittest.TestCase):
    def test_larger_olimpbet_run_and_native_home_order(self):
        league = {"id": 2, "name": "Англия. Премьер-лига", "sportId": 100, "countryId": 1000, "kind": "GENERAL"}
        event = {
            "id": 8, "tournament": league, "kind": "GENERAL", "eventType": {"code": "Main"},
            "eventDate": "2026-12-03T20:00:00Z", "homeCompetitorIds": [4],
            "competitors": [{"id": 9, "name": "Вест Хэм", "type": "TEAM"}, {"id": 4, "name": "Арсенал", "type": "TEAM"}],
            "integrations": [{"type": "HeadToHeadIntegration", "headToHeadId": "sr:match:10101"}],
        }
        prop = {**event, "id": 10, "baseEventId": 8}
        card = {**event, "probabilities": {"markets": [{"probabilities": [{"parameters": [
            {"type": "PARAMETER_PLAYER_ID", "value": "011"},
            {"type": "PARAMETER_PLAYER_ID", "value": "12+13"},
            {"type": "PARAMETER_VALUE", "value": "81"},
        ]}]}]}}
        main = {
            "catalog.json": {"football": [league]},
            "dictionaries/sports.json": {"items": [{"id": 100, "code": "Football", "name": "Футбол"}]},
            "dictionaries/countries.json": {"items": [{"id": 1000, "name": "Англия"}]},
            "events.json": [event, prop], "matches/8.json": card,
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "olimpbet.zip"
            save_runs(path, "olimpbet", {"earlier": main, "later": {"catalog.json": {}}})
            feed = parse_olimpbet(path)
        self.assertEqual(feed.details["olimpbet"]["selected_run"], "earlier")
        self.assertEqual(len(feed.events), 1)
        normalized = feed.events[0]
        self.assertEqual(normalized.sides, ((Ref("olimpbet", "4"),), (Ref("olimpbet", "9"),)))
        self.assertEqual(normalized.starts.isoformat(), "2026-12-03T20:00:00+00:00")
        self.assertEqual(normalized.external_ids, ("sr:match:10101",))
        self.assertEqual([(row.ref.id, row.name) for row in feed.records if row.section == "players"], [("011", "")])

    def test_winline_roster_loses_parent_when_player_has_two_clubs(self):
        worker = {"id": 601, "name": "Player One"}
        unnamed = {"id": 602, "name": ""}
        catalog = {
            "sports": [{"id": 149, "name": "Футбол"}],
            "categories": [{"id": 1, "name": "Англия"}, {"id": 2, "name": "Кибер FIFA"}],
            "tournaments": [{"id": 11, "category_id": 1, "name": "Кубок"}, {"id": 12, "category_id": 2, "name": "Лига"}],
        }
        teams = [{"id": 100, "name": "Town"}, {"id": 101, "name": "City"}]
        offers = {
            "id": 8, "sport_id": 149, "tournament_id": 11, "category_id": 1,
            "scheduled": 1796328000000, "tracker_ref": "", "competitors": teams,
        }
        filtered = {**offers, "id": 9, "category_id": 2, "tournament_id": 12}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "winline.zip"
            save_runs(path, "winline", {"run": {
                "catalog.json": catalog, "events.json": [offers, filtered],
                "matches/8.json": [{**offers, "competitors": [
                    {**teams[0], "qualifier": "away", "players": [worker, unnamed]},
                    {**teams[1], "qualifier": "home", "players": [worker]},
                ]}],
            }})
            feed = parse_winline(path)
        self.assertEqual(len(feed.events), 1)
        self.assertEqual(feed.events[0].sides[0], (Ref("winline", "101"),))
        self.assertEqual(feed.events[0].starts.isoformat(), "2026-12-03T20:00:00+00:00")
        players = {row.ref.id: row for row in feed.records if row.section == "players"}
        self.assertIsNone(players["601"].parent)
        self.assertEqual(players["602"].parent, Ref("winline", "100"))
        self.assertEqual(players["602"].name, "")

    def test_unrelated_tracker_is_not_shared_external_identity(self):
        self.assertEqual(sr_tracker("https://fake.example/#matchId=4000"), ())
        self.assertEqual(sr_tracker("https://widgets.sir.sportradar.com/test#matchId=4&matchId=8"), ())
        self.assertEqual(sr_tracker("https://widgets.sir.sportradar.com/#matchId=4000"), ("sr:match:4000",))

    def test_xbet_player_market_uses_real_main_fixture_reference(self):
        league = {"id": 72, "nameEng": "Cup", "countryNameEng": "England"}
        event = {
            "id": 88, "mainGameId": 88, "startTs": 1796328000,
            "opponent1": {"fullNameEng": "Town", "opps": [{"id": 104, "name": "Таун"}]},
            "opponent2": {"fullNameEng": "City", "opps": [{"id": 105, "name": "Сити"}]},
        }
        menu = [{"menuSectionId": 2, "sports": [{"id": 1, "nameEng": "Football", "ligas": [{**league, "games": [event]}]}]}]
        player_market = {
            "gameTypeId": 52, "subGameName": "Статистика игроков",
            "eventGroups": [{"events": [[{
                "player": {"id": 601, "name": "Player One"}, "eventParams": {"playerNames": ["Player One"]},
            }]]}],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "xbet.zip"
            save_runs(path, "xbet", {"run": {
                "catalog.json": {"football": [league]}, "catalog-football.json": menu,
                "events/1-72.json": menu, "events.json": [event],
                "matches/88.json": {**event, "subGamesForMainGame": [player_market]},
            }})
            feed = parse_xbet(path)
        player = next(record for record in feed.records if record.section == "players")
        self.assertEqual(player.observed_events, (Ref("xbet", "88"),))
        self.assertIsNone(player.parent)
        self.assertEqual(feed.events[0].competition, Ref("xbet", "72"))

    def test_archive_with_no_catalog_fails_clearly(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "winline.zip"
            save_runs(path, "winline", {"run": {"events.json": []}})
            with self.assertRaisesRegex(ValueError, "collector run with catalog.json"):
                ZipRun(path, "winline")


if __name__ == "__main__":
    unittest.main()
