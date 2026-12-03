import unittest

from xbet_context import iter_xbet_card_players, read_xbet_event_contexts, read_xbet_players


class InMemoryRun:
    def __init__(self, files):
        self.files = files

    def names(self):
        return self.files

    def load(self, path):
        return self.files[path]


def event(identifier, **fields):
    return {
        "id": identifier,
        "mainGameId": identifier,
        "opponent1": {"opps": [{"id": 1}]},
        "opponent2": {"opps": [{"id": 2}]},
        **fields,
    }


def menu(league, games):
    return [{"menuSectionId": 2, "sports": [{"id": 1, "ligas": [
        {"id": 9, "subLigas": [{"id": league, "games": games}]},
    ]}]}]


def player_block(role, title, players):
    return {"gameTypeId": role, "subGameName": title, "eventGroups": [{"events": [[
        {"player": {"id": identifier, "name": name}, "eventParams": {"playerNames": names}}
        for identifier, name, names in players
    ]]}]}


class XbetContextTest(unittest.TestCase):
    def test_only_ordinary_games_in_expanded_league_or_matching_list(self):
        run = InMemoryRun({
            "catalog.json": {"football": [
                {"id": 19, "nameEng": "Regular league"},
                {"id": 20, "nameEng": "Regular league. Team vs Player"},
            ]},
            "events/1-19.json": menu(19, [event(701), event(702, homeAwayFlag=True), event(703, mainGameId=701)]),
            "events/1-19-list.json": [event(704, liga={"id": 19}), event(705, liga={"id": 21})],
            "events/1-20.json": menu(20, [event(706)]),
            "matches/701.json": {"id": 701, "mainGameId": 701},
        })
        contexts = read_xbet_event_contexts(run)
        self.assertEqual(set(contexts), {"701", "704"})
        self.assertEqual(contexts["701"][:2], ("football", "19"))

    def test_duplicate_game_in_two_leagues_has_no_safe_context(self):
        run = InMemoryRun({
            "catalog.json": {"football": [{"id": 19}, {"id": 20}]},
            "events/1-19.json": menu(19, [event(701)]),
            "events/1-20.json": menu(20, [event(701)]),
        })
        self.assertEqual(read_xbet_event_contexts(run), {})

    def test_player_field_requires_single_explicit_person_in_supported_block(self):
        card = {"subGamesForMainGame": [
            player_block(52, "Статистика игроков", [(123, "Имя", ["Имя"]), (124, "Два", ["Один", "Два"])]),
            player_block(41, "Экспресс исходы", [(125, "Название команды", ["Название команды"])]),
        ]}
        self.assertEqual(list(iter_xbet_card_players(card)), [("123", "Имя")])

    def test_inconsistent_names_for_same_id_remain_unresolved(self):
        run = InMemoryRun({
            "matches/701.json": {"id": 701, "mainGameId": 701, "subGamesForMainGame": [
                player_block(52, "Статистика игроков", [(123, "Имя", ["Имя"])]),
            ]},
            "matches/702.json": {"id": 702, "mainGameId": 702, "subGamesForMainGame": [
                player_block(52, "Статистика игроков", [(123, "Другое", ["Другое"]), (124, "Верно", ["Верно"])]),
            ]},
        })
        contexts = {str(i): ("football", "19", event(i)) for i in (701, 702)}
        self.assertEqual(read_xbet_players(run, contexts), {("football", "124"): ("Верно", ("702",))})


if __name__ == "__main__":
    unittest.main()
