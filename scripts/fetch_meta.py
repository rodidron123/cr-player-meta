#!/usr/bin/env python3
"""Build a ranked-deck sample from recent official Clash Royale battle logs.

No third-party scraping or client-side credentials. Publishes only compact public leaderboard fields,
aggregated deck statistics, and no battle logs. Run with CR_API_TOKEN in the environment.
"""
import argparse
import collections
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

BASE_URL = "https://proxy.royaleapi.dev/v1"
ROOT = Path(__file__).resolve().parents[1]
TAG_RE = re.compile(r"#[0289PYLQGRJCUV]{3,}$")
BATTLE_FORMAT = "%Y%m%dT%H%M%S.%fZ"

# Common win conditions, classified by stable card ID (not localized display text).
ARCHETYPES = [
    ("Осада", (27000002, 27000008)),  # Mortar, X-Bow
    ("Свиньи", (26000059,)),
    ("Хог", (26000021,)),
    ("Лавалун", (26000029,)),
    ("Шар", (26000006,)),
    ("Бейт", (28000004, 26000056)),
    ("Кладбище", (28000010,)),
    ("Голем", (26000009, 26000067)),
    ("Гигант", (26000003, 26000024, 26000020, 26000060)),
    ("Таран", (26000036, 26000051)),
    ("Контроль", (26000032,)),
    ("Стенобои", (26000058,)),
]


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def get_json(token, path):
    request = Request(BASE_URL + path, headers={"Authorization": "Bearer " + token,
                                                "Accept": "application/json",
                                                "User-Agent": "cr-player-meta/2"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=25) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                retry = exc.headers.get("Retry-After", "")
                time.sleep(min(20, int(retry)) if retry.isdigit() else 2 ** (attempt + 1))
                continue
            raise ApiError(exc.code, "Clash Royale API HTTP " + str(exc.code)) from None
        except (URLError, TimeoutError, ValueError):
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
                continue
            raise ApiError(None, "Clash Royale API unavailable or returned invalid JSON") from None


def ranking_data(fetch, now, limit):
    def entries(path):
        found, seen, cursors = [], set(), set()
        cursor = ""
        for _ in range(10):
            page = path + (("&after=" + quote(cursor, safe="")) if cursor else "")
            result = fetch(page)
            if not isinstance(result, dict) or not isinstance(result.get("items"), list):
                raise ApiError(None, "Invalid ranked leaderboard response")
            for item in result["items"]:
                if not isinstance(item, dict):
                    continue
                tag = item.get("tag")
                if isinstance(tag, str) and TAG_RE.fullmatch(tag) and tag not in seen:
                    found.append(item)
                    seen.add(tag)
                    if len(found) == limit:
                        return found
            paging = result.get("paging") or {}
            cursor = (paging.get("cursors") or {}).get("after") if isinstance(paging, dict) else None
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                break
            cursors.add(cursor)
        return found

    def public_players(items):
        players = []
        for position, item in enumerate(items, 1):
            tag = item.get("tag")
            if not isinstance(tag, str) or not TAG_RE.fullmatch(tag):
                continue
            name = item.get("name")
            clan = item.get("clan")
            score = item.get("score")
            if type(score) is not int:
                score = item.get("trophies")
            players.append({
                "rank": item.get("rank") if type(item.get("rank")) is int and item["rank"] > 0 else position,
                "name": name.strip()[:80] if isinstance(name, str) and name.strip() else "Игрок",
                "tag": tag,
                "score": score if type(score) is int and score >= 0 else None,
                "clan": clan.get("name", "")[:80] if isinstance(clan, dict) and isinstance(clan.get("name"), str) else "",
            })
        return players

    path = f"/locations/global/pathoflegend/players?limit={limit}"
    try:
        found = entries(path)
        if found:
            return [item["tag"] for item in found], "current", public_players(found)
    except ApiError as exc:
        if exc.status not in (400, 404):
            raise
    # Some API versions expose the seasonal global leaderboard instead.
    # Previous-season leaders are only seed players: all counted matches must still be recent Ranked.
    current_month = now.strftime("%Y-%m")
    previous_month = (now.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    for season in (current_month, previous_month):
        try:
            found = entries(f"/locations/global/pathoflegend/{season}/rankings/players?limit={limit}")
            if found:
                return [item["tag"] for item in found], season, public_players(found)
        except ApiError as exc:
            if exc.status not in (400, 404):
                raise
    raise ApiError(None, "No ranked leaderboard players were returned")


def ranking_tags(fetch, now, limit):
    """Compatibility wrapper used by callers that need only seed tags."""
    tags, seed, _ = ranking_data(fetch, now, limit)
    return tags, seed


def catalog_map(payload, image_keys=None):
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ValueError("Invalid card catalogue")
    cards = {}
    for card in payload["items"]:
        if not isinstance(card, dict):
            continue
        card_id, name, cost = card.get("id"), card.get("name"), card.get("elixirCost")
        if type(card_id) is int and 26000000 <= card_id < 29000000 and isinstance(name, str) and name:
            cards[card_id] = {"name": name, "key": card.get("key") or (image_keys or {}).get(str(card_id)), "cost": cost if type(cost) is int and 0 <= cost <= 10 else None}
    if not cards:
        raise ValueError("Empty card catalogue")
    return cards


def parse_battle_time(value):
    try:
        return dt.datetime.strptime(value, BATTLE_FORMAT).replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def result_for(team, opponent):
    """Return 1 win, 0 draw, -1 loss, None unresolved, from a single 1v1 side."""
    a, b = team.get("trophyChange"), opponent.get("trophyChange")
    if type(a) is int and type(b) is int and a * b < 0:
        return 1 if a > 0 else -1
    ac, bc = team.get("crowns"), opponent.get("crowns")
    if type(ac) is int and type(bc) is int and 0 <= ac <= 3 and 0 <= bc <= 3:
        return (ac > bc) - (ac < bc)
    return None


def deck_from_side(side, cards):
    raw = side.get("cards")
    if not isinstance(raw, list) or len(raw) != 8:
        return None
    ids, forms, costs = [], {}, []
    for c in raw:
        if not isinstance(c, dict) or type(c.get("id")) is not int:
            return None
        card_id = c["id"]
        if card_id not in cards or card_id in forms:
            return None
        # Battle log flags are forms actually played (1=evolution, 2=hero).
        # A collection-only combined flag is not an unambiguous played form.
        form = c.get("evolutionLevel", 0)
        if type(form) is not int or form not in (0, 1, 2):
            return None
        cost = cards[card_id]["cost"]
        # Mirror/variable-cost cards sometimes omit the catalogue cost.
        # The API's battle card may provide a usable value; otherwise omit avg_elixir.
        if cost is None:
            v = c.get("elixirCost")
            cost = v if type(v) is int and 0 <= v <= 10 else None
        ids.append(card_id)
        forms[card_id] = form
        costs.append(cost)
    # Mirror is conventionally treated as variable cost rather than assigning a made-up value.
    avg_elixir = None if 28000006 in ids or None in costs else round(sum(costs) / 8 + 1e-10, 1)
    key = tuple(sorted(forms.items()))  # deck order is not a new archetype/variant
    return key, ids, forms, avg_elixir


def wilson_lower(wins, games):
    """Conservative estimate, 95% Wilson lower bound. Raw win rate is published separately."""
    if games <= 0:
        return 0.0
    z = 1.96
    p = wins / games
    return round(100 * (p + z*z/(2*games) - z*math.sqrt((p*(1-p)+z*z/(4*games))/games))
                 / (1 + z*z/games), 2)


def archetype(ids):
    for group, key_ids in ARCHETYPES:
        for i in key_ids:
            if i in ids:
                return group, i
    return "Другие", None


def aggregate(logs, cards, labels, now, window_hours=72, max_decks=250):
    seen = set()
    variants = {}
    cutoff = now - dt.timedelta(hours=window_hours)
    battle_count = 0
    observations = 0
    for log in logs:
        if not isinstance(log, list):
            continue
        for battle in log:
            if not isinstance(battle, dict) or battle.get("type") != "pathOfLegend":
                continue
            stamp = parse_battle_time(battle.get("battleTime"))
            if stamp is None or not cutoff <= stamp <= now + dt.timedelta(minutes=5):
                continue
            team, opponent = battle.get("team"), battle.get("opponent")
            if not isinstance(team, list) or not isinstance(opponent, list) or len(team) != 1 or len(opponent) != 1:
                continue
            a, b = team[0], opponent[0]
            if not isinstance(a, dict) or not isinstance(b, dict):
                continue
            ta, tb = a.get("tag"), b.get("tag")
            if not isinstance(ta, str) or not isinstance(tb, str) or not TAG_RE.fullmatch(ta) or not TAG_RE.fullmatch(tb) or ta == tb:
                continue
            match_key = (stamp, *sorted((ta, tb)))
            if match_key in seen:
                continue
            result = result_for(a, b)
            if result is None:
                continue
            da, db = deck_from_side(a, cards), deck_from_side(b, cards)
            if da is None and db is None:
                continue
            seen.add(match_key)
            battle_count += 1
            for deck, outcome in ((da, result), (db, -result)):
                if deck is None:
                    continue
                key, ids, forms, avg = deck
                d = variants.setdefault(key, {"ids": ids, "forms": forms, "avg": avg, "wins": 0, "losses": 0, "draws": 0})
                d[{1:"wins", -1:"losses", 0:"draws"}[outcome]] += 1
                observations += 1

    def label(card_id):
        v = labels.get(str(card_id))
        return v if isinstance(v, str) and v.strip() else cards[card_id]["name"]

    decks = []
    for d in variants.values():
        ids, forms = d["ids"], d["forms"]
        wins, losses, draws = d["wins"], d["losses"], d["draws"]
        games = wins + losses + draws
        heroes = [i for i in ids if forms[i] == 2]
        evos = [i for i in ids if forms[i] == 1]
        group, primary = archetype(ids)
        title_ids = list(dict.fromkeys(([primary] if primary else []) + heroes + evos + ids))[:3]
        titles = [label(i) + (" (герой)" if forms[i] == 2 else " (эво)" if forms[i] == 1 else "") for i in title_ids]
        names = [label(i) for i in ids]
        # Distinguish variants even if Russian names are unavailable; retain English names for searching.
        decks.append({
            "name": " + ".join(titles),
            "archetype": group,
            "winrate": round(100 * wins / games, 1),
            "meta_score": wilson_lower(wins, games),
            "wins": wins, "losses": losses, "draws": draws, "games": games,
            "avg_elixir": d["avg"],
            "source": "Рейтинговые бои",
            "cards": names,
            "card_names_en": [cards[i]["name"] for i in ids],
            "card_keys": [cards[i]["key"] for i in ids],
            "card_ids": ids,
            "hero_card_ids": heroes,
            "evolution_card_ids": evos,
            "deckLink": "https://link.clashroyale.com/deck/ru?deck=" + ";".join(map(str, ids)),
        })
    # Rank by confidence-aware performance, then sample size. Keep rare variants too;
    # small samples are explicitly labeled in the UI and never shown as certain.
    decks.sort(key=lambda d: (-d["meta_score"], -d["games"], d["card_ids"], d["hero_card_ids"], d["evolution_card_ids"]))
    return decks[:max_decks], {"battle_count": battle_count, "observations": observations, "unique_variants": len(variants)}


def collect(fetch, labels, now, limit=100, window_hours=72, max_decks=250, delay=0.15):
    tags, seed, top_players = ranking_data(fetch, now, limit)
    image_keys = json.loads((ROOT / "data/card_keys.json").read_text(encoding="utf-8"))
    cards = catalog_map(fetch("/cards"), image_keys)
    logs = []
    for tag in tags:
        try:
            log = fetch("/players/" + quote(tag, safe="") + "/battlelog")
            if isinstance(log, list):
                logs.append(log)
        except ApiError as exc:
            if exc.status in (401, 403, 429):
                raise  # do not publish partial data after authentication/rate-limit failures
            print("A battle-log request failed; continuing with remaining players.", file=sys.stderr)
        if delay:
            time.sleep(delay)
    decks, counts = aggregate(logs, cards, labels, now, window_hours, max_decks)
    if len(logs) < min(10, len(tags)) or counts["battle_count"] < 30 or not decks:
        raise ValueError("Insufficient recent Ranked battles; previous meta remains unchanged")
    return {
        "schema_version": 2,
        "season": now.strftime("%Y-%m"),  # UTC snapshot month, not an asserted game season ID
        "updated_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "source": "official_ranked_battlelogs",
        "sample": {"mode": "ranked", "window_hours": window_hours, "seed_leaderboard": seed,
                   "players_requested": len(tags), "players_fetched": len(logs), **counts},
        "leaderboard_season": seed,
        "top_players": top_players,
        "decks": decks,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--players", type=int, default=100, choices=range(10, 201), metavar="10..200")
    parser.add_argument("--window-hours", type=int, default=72, choices=range(24, 169), metavar="24..168")
    parser.add_argument("--max-decks", type=int, default=250, choices=range(10, 501), metavar="10..500")
    parser.add_argument("--output", type=Path, default=ROOT / "data/meta_decks.json")
    args = parser.parse_args()
    token = os.environ.get("CR_API_TOKEN", "").strip()
    if not token:
        parser.exit(1, "Missing CR_API_TOKEN\n")
    labels = json.loads((ROOT / "data/card_names_ru.json").read_text(encoding="utf-8"))
    try:
        data = collect(lambda path: get_json(token, path), labels, dt.datetime.now(dt.timezone.utc),
                       args.players, args.window_hours, args.max_decks)
        target = args.output
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        print(f"Collected {data['sample']['battle_count']} Ranked battles; published {len(data['decks'])} deck variants.")
    except (ApiError, ValueError, OSError) as exc:
        parser.exit(1, f"Meta update failed: {exc}\n")


if __name__ == "__main__":
    main()

