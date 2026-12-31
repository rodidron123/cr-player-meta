import datetime as dt
import unittest
from scripts.fetch_meta import (ApiError, aggregate, catalog_map, collect,
                                deck_from_side, ranking_tags, result_for, wilson_lower)

NOW = dt.datetime(2026, 12, 31, 12, tzinfo=dt.timezone.utc)
IDS = [26000000, 26000001, 26000010, 26000011, 26000013, 26000021, 27000000, 28000000]
OTHER = IDS[:-1] + [28000011]
CATALOG = {"items": [{"id": i, "name": f"Card {i}", "elixirCost": 3} for i in set(IDS+OTHER+[28000006])]}
CARDS = catalog_map(CATALOG)


def side(tag, ids, crowns=1, change=None, forms=None):
    value = {"tag": tag, "crowns": crowns, "cards": [
        {"id": i, "evolutionLevel": (forms or {}).get(i, 0)} for i in ids]}
    if change is not None:
        value["trophyChange"] = change
    return value


def battle(offset=0, type_="pathOfLegend", h=2, a=None, b=None):
    return {"type": type_, "battleTime": (NOW-dt.timedelta(hours=h, seconds=offset)).strftime("%Y%m%dT%H%M%S.%fZ"),
            "team": [a or side("#2PYLGR", IDS, 2, 20, {26000011: 2, 26000000: 1})],
            "opponent": [b or side("#2PYLGQ", OTHER, 1, -20)]}


class MetaCollectorTests(unittest.TestCase):
    def test_deduplicate_reversed_logs_filter_recent_ranked_and_forms(self):
        match = battle()
        rev = dict(match, team=match["opponent"], opponent=match["team"])
        same_variant_reordered = battle(1, a=side("#2PYLGR", list(reversed(IDS)), 2, 20,
                                                    {26000011: 2, 26000000: 1}))
        different_variant = battle(2, a=side("#2PYLGR", IDS, 1, -20, {26000011: 1}),
                                   b=side("#2PYLGQ", OTHER, 2, 20))
        decks, info = aggregate([[match, battle(3, type_="PvP"), battle(4, h=90)],
                                 [rev, same_variant_reordered, different_variant]], CARDS, {}, NOW)
        self.assertEqual(info, {"battle_count": 3, "observations": 6, "unique_variants": 3})
        hero = next(d for d in decks if d["hero_card_ids"])
        self.assertEqual(hero["games"], 2)
        self.assertEqual(hero["wins"], 2)
        self.assertEqual(hero["hero_card_ids"], [26000011])
        self.assertEqual(hero["evolution_card_ids"], [26000000])
        self.assertEqual(hero["winrate"], 100.0)
        self.assertEqual(hero["deckLink"].split("deck=")[1], ";".join(map(str, hero["card_ids"])))
        self.assertEqual(hero["avg_elixir"], 3.0)

    def test_results_and_malformed_decks(self):
        self.assertEqual(result_for({"crowns":1,"trophyChange":25},{"crowns":1,"trophyChange":-25}), 1)
        self.assertEqual(result_for({"crowns":3,"trophyChange":-15},{"crowns":3,"trophyChange":-14}), 0)
        self.assertEqual(result_for({"crowns":1},{"crowns":2}), -1)
        self.assertIsNone(result_for({}, {}))
        self.assertIsNone(deck_from_side(side("#2PYLGQ", IDS[:-1]+[IDS[0]]),CARDS))
        self.assertIsNone(deck_from_side(side("#2PYLGQ", IDS, forms={26000000:3}),CARDS))
        mir = deck_from_side(side("#2PYLGQ", IDS[:-1]+[28000006]),CARDS)
        self.assertIsNone(mir[3])
        self.assertLess(wilson_lower(1,1), wilson_lower(45,100))

    def test_leaderboard_fallback(self):
        called = []
        def fetch(path):
            called.append(path)
            if path.startswith("/locations/global/pathoflegend/players"):
                raise ApiError(404, "not found")
            return {"items":[{"tag":"#2PYLGQ"},{"tag":"#2PYLGQ"},{"tag":"bad"}]}
        tags, season = ranking_tags(fetch, NOW, 20)
        self.assertEqual(tags, ["#2PYLGQ"])
        self.assertEqual(season, "2026-12")
        self.assertEqual(len(called), 2)

    def test_valid_collection_and_insufficient_sample(self):
        # Ten valid, distinct leaderboard tags; mock battlelogs provide 35 unique matches.
        tags = ["#2PYLGR" + x for x in "0289PYLQGR"]
        def fetch(path):
            if path.startswith("/locations/"):
                return {"items":[{"tag":t} for t in tags]}
            if path == "/cards":
                return CATALOG
            return [battle(i) for i in range(35)]
        result = collect(fetch, {"26000000":"Рыцарь"}, NOW, limit=10, delay=0)
        self.assertEqual(result["source"], "official_ranked_battlelogs")
        self.assertEqual(result["sample"]["battle_count"], 35)
        self.assertEqual(result["sample"]["observations"], 70)
        self.assertEqual(result["sample"]["players_fetched"], 10)
        self.assertEqual(len(result["decks"]), 2)
        self.assertIn("Рыцарь", result["decks"][0]["cards"])
        def empty_fetch(path):
            return fetch(path) if path.startswith("/locations/") or path == "/cards" else []
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            collect(empty_fetch, {}, NOW, limit=10, delay=0)
        def denied(path):
            if path.startswith("/players/"):
                raise ApiError(403, "denied")
            return fetch(path)
        with self.assertRaises(ApiError):
            collect(denied, {}, NOW, limit=10, delay=0)


if __name__ == "__main__":
    unittest.main()
