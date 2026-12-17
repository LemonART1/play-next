import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from playnext.core import (
    Filters,
    Game,
    GameDetails,
    SteamError,
    apply_filters,
    parse_appdetails,
    parse_library_json,
    parse_library_xml,
    parse_profile_input,
    score_game,
    vanity_from_xml,
    weighted_pick,
)
from playnext.steam import DiskCache, SteamClient, fallback_cover_png
from playnext.store import Config

LIBRARY_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<gamesList>
<steamID64>76561198000000001</steamID64>
<steamID><![CDATA[Demo Player]]></steamID>
<games>
<game><appID>4000</appID><name>Starforge Tactics</name><hoursOnRecord>12.5</hoursOnRecord></game>
<game><appID>4001</appID><name>Moonbrew Valley</name><hoursOnRecord>0</hoursOnRecord></game>
</games>
</gamesList>
"""

LIBRARY_JSON = b"""{"response":{"game_count":2,"games":[
{"appid":4000,"name":"Starforge Tactics","playtime_forever":750},
{"appid":4001,"name":"Moonbrew Valley","playtime_forever":0}
]}}"""

APPDETAILS = b"""{"4000":{"success":true,"data":{
"name":"Starforge Tactics","type":"game","is_free":false,
"short_description":"Paced tactics.","header_image":"https://cdn.cloudflare.steamstatic.com/steam/apps/4000/header.jpg",
"genres":[{"id":"2","description":"Strategy"},{"id":"9","description":"RPG"}],
"categories":[{"id":2,"description":"Single-player"},{"id":9,"description":"Co-op"}],
"metacritic":{"score":91},"recommendations":{"total":25000},
"release_date":{"date":"Mar 3, 2021"},"controller_support":"full"
}}}"""

PRIVATE_XML = b"""<?xml version="1.0"?><gamesList><steamID64>76561198000000001</steamID64><games></games></gamesList>"""


def game(appid, hours, genres=None, cats=None, meta=80, recs=1000, year=2021, controller="full", gtype="game"):
    details = GameDetails(
        genres=genres or ["RPG"],
        category_ids=cats or [2],
        metacritic=meta,
        recommendations=recs,
        release_year=year,
        controller_support=controller,
        game_type=gtype,
    )
    return Game(appid, f"Game {appid}", int(hours * 60), details)


class ParsingTests(unittest.TestCase):
    def test_parse_inputs(self):
        self.assertEqual(parse_profile_input("76561198000000001"), ("steamid64", "76561198000000001"))
        self.assertEqual(
            parse_profile_input("https://steamcommunity.com/profiles/76561198000000001/"),
            ("steamid64", "76561198000000001"),
        )
        self.assertEqual(parse_profile_input("steamcommunity.com/id/demo_player"), ("vanity", "demo_player"))
        self.assertEqual(parse_profile_input("demo_player-1"), ("vanity", "demo_player-1"))
        with self.assertRaises(SteamError):
            parse_profile_input("https://example.com/profiles/76561198000000001")
        with self.assertRaises(SteamError):
            parse_profile_input("???")

    def test_vanity_xml(self):
        body = b"<profile><steamID64>76561198000000001</steamID64></profile>"
        self.assertEqual(vanity_from_xml(body), "76561198000000001")
        with self.assertRaises(SteamError) as caught:
            vanity_from_xml(b"<profile></profile>")
        self.assertEqual(caught.exception.code, "vanity_not_found")

    def test_library_xml_and_json(self):
        xml_games = parse_library_xml(LIBRARY_XML)
        self.assertEqual([(g.appid, g.playtime_minutes) for g in xml_games], [(4000, 750), (4001, 0)])
        json_games = parse_library_json(LIBRARY_JSON)
        self.assertEqual([(g.appid, g.playtime_minutes) for g in json_games], [(4000, 750), (4001, 0)])

    def test_appdetails_parse(self):
        details = parse_appdetails(APPDETAILS, 4000)
        self.assertIsNotNone(details)
        self.assertEqual(details.genres, ["Strategy", "RPG"])
        self.assertEqual(details.category_ids, [2, 9])
        self.assertEqual(details.metacritic, 91)
        self.assertEqual(details.recommendations, 25000)
        self.assertEqual(details.release_year, 2021)
        self.assertEqual(details.controller_support, "full")
        self.assertIsNone(parse_appdetails(b'{"4000":{"success":false}}', 4000))


class ClientTests(unittest.TestCase):
    def test_private_profile_code(self):
        client = SteamClient(fetch=lambda url: (200, PRIVATE_XML, url), sleep=lambda s: None, monotonic=lambda: 0.0)
        with self.assertRaises(SteamError) as caught:
            client.library_without_key("76561198000000001")
        self.assertEqual(caught.exception.code, "library_private")

    def test_redirect_to_login_needs_key(self):
        client = SteamClient(
            fetch=lambda url: (302, b"", "https://steamcommunity.com/login/home/"),
            sleep=lambda s: None,
            monotonic=lambda: 0.0,
        )
        with self.assertRaises(SteamError) as caught:
            client.library_without_key("76561198000000001")
        self.assertEqual(caught.exception.code, "library_needs_key")

    def test_rate_limit_and_429_retry(self):
        clock = {"now": 0.0}
        sleeps = []
        calls = {"n": 0}

        def fetch(url):
            calls["n"] += 1
            if calls["n"] == 2:
                return 429, b"", url
            return 200, APPDETAILS, url

        def monotonic():
            return clock["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            clock["now"] += seconds

        client = SteamClient(fetch=fetch, sleep=sleep, monotonic=monotonic)
        first = client.appdetails(4000, "en")
        self.assertIsNotNone(first)
        self.assertEqual(sleeps, [], "the very first request does not wait")
        second = client.appdetails(4000, "en")
        self.assertIsNotNone(second)
        self.assertGreaterEqual(sleeps[0], 1.5, "second request must wait for the interval")
        self.assertTrue(any(s >= 6 for s in sleeps), f"expected a 429 backoff sleep, got {sleeps}")

    def test_disallowed_host_rejected(self):
        client = SteamClient(fetch=lambda url: (200, b"", url), sleep=lambda s: None, monotonic=lambda: 0.0)
        with self.assertRaises(SteamError):
            client.get("https://example.com/steal")

    def test_cache_expiry(self):
        folder = Path(tempfile.mkdtemp())
        clock = {"now": 1_000_000}
        cache = DiskCache(folder, now_parser=lambda: clock["now"])
        details = GameDetails(genres=["RPG"], metacritic=88)
        cache.put_details(4000, details)
        self.assertEqual(cache.get_details(4000).metacritic, 88)
        clock["now"] += 15 * 86400  # past the 14 day TTL
        self.assertIsNone(cache.get_details(4000))
        reloaded = DiskCache(folder, now_parser=lambda: clock["now"])
        self.assertIsNone(reloaded.get_details(4000))

    def test_fallback_cover_png_signature(self):
        data = fallback_cover_png("Starforge Tactics")
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))


class FilterScoreTests(unittest.TestCase):
    def test_filters(self):
        games = [
            game(1, 0, cats=[2]),
            game(2, 30, cats=[2, 9]),
            game(3, 1, cats=[1, 38], controller=""),
            game(4, 0, gtype="music"),
        ]
        self.assertEqual([g.appid for g in apply_filters(games, Filters(), set())], [1, 2, 3])
        self.assertEqual(
            [g.appid for g in apply_filters(games, Filters(not_played_only=True), set())], [1]
        )
        self.assertEqual(
            [g.appid for g in apply_filters(games, Filters(mode="coop"), set())], [2]
        )
        self.assertEqual(
            [g.appid for g in apply_filters(games, Filters(controller_only=True), set())], [1, 2]
        )
        self.assertEqual(
            [g.appid for g in apply_filters(games, Filters(hide_played_over_hours=10), set())], [1, 3]
        )
        self.assertEqual(
            [g.appid for g in apply_filters(games, Filters(started_max_hours=5), set())], [3]
        )
        self.assertEqual(
            [g.appid for g in apply_filters(games, Filters(), {1})], [2, 3]
        )

    def test_score_and_reasons(self):
        candidate = game(1, 0, genres=["RPG"], cats=[2, 9], meta=91, recs=25000)
        filters = Filters(mode="coop", genres=["RPG"])
        points, reasons = score_game(candidate, filters, {"RPG"})
        codes = [code for code, _vars in reasons]
        self.assertIn("reason_never_played", codes)
        self.assertIn("reason_top_rated", codes)
        self.assertIn("reason_genre_match", codes)
        self.assertIn("reason_mode_coop", codes)
        self.assertIn("reason_similar_favorite", codes)
        self.assertGreater(points, 60)

    def test_weighted_pick_deterministic(self):
        games = [game(i, 0, meta=50 + i * 5) for i in range(1, 8)]
        scored = [(g, score_game(g, Filters(), set())[0]) for g in games]
        first = weighted_pick(scored, seed=42)
        second = weighted_pick(scored, seed=42)
        self.assertEqual(first.appid, second.appid)
        other = weighted_pick(scored, seed=42, exclude_appid=first.appid)
        self.assertNotEqual(other.appid, first.appid)

    def test_game_without_details_does_not_break(self):
        bare = Game(9, "Bare", 0, None)
        points, reasons = score_game(bare, Filters(), set())
        self.assertIn("reason_no_data", [code for code, _ in reasons])
        picked = weighted_pick([(bare, points)], seed=1)
        self.assertEqual(picked.appid, 9)


class StoreAndServerTests(unittest.TestCase):
    def test_finished_and_snoozed_persist(self):
        folder = Path(tempfile.mkdtemp())
        config = Config(folder / "config.json")
        config.add_profile("76561198000000001", "Demo")
        config.mark_finished("76561198000000001", 4000)
        config.snooze("76561198000000001", 4001, now_ts=1000)
        reloaded = Config(folder / "config.json")
        hidden = reloaded.hidden_appids("76561198000000001", now_ts=2000)
        self.assertEqual(hidden, {4000, 4001})
        # Snooze of 30 days has expired by then.
        later = 1000 + 31 * 86400
        self.assertEqual(reloaded.hidden_appids("76561198000000001", now_ts=later), {4000})

    def test_api_key_not_in_errors_or_state(self):
        from playnext.app import AppState

        state = AppState(demo=True, data_dir=Path(tempfile.mkdtemp()))
        state.config.set_api_key("SECRETKEY123")
        payload = state.view({}, seed=1)
        self.assertNotIn("SECRETKEY123", str(payload))
        self.assertTrue(payload["has_key"])
        opened = []
        state.opener = opened.append
        from playnext.app import build_handlers

        handlers = build_handlers(state)
        result = handlers["play"]({"appid": 4000})
        self.assertEqual(opened, ["steam://run/4000"])
        with self.assertRaises(ValueError) as caught:
            handlers["play"]({"appid": "4000;evil"})
        self.assertNotIn("SECRETKEY123", str(caught.exception))
        with self.assertRaises(ValueError):
            handlers["play"]({"appid": 999999})
        self.assertEqual(result, {"ok": True})

    def test_strings_parity(self):
        import re

        text = (Path(__file__).resolve().parents[1] / "src" / "playnext" / "web" / "strings.js").read_text(encoding="utf-8")
        en_block = text.split("en: {", 1)[1].split("\n  },", 1)[0]
        ru_block = text.split("ru: {", 1)[1].split("\n  },", 1)[0]
        keys = lambda block: re.findall(r"^\s{4}(\w+):", block, re.M)
        values = lambda block: re.findall(r'^\s{4}\w+: "(.*)",?$', block, re.M)
        self.assertEqual(sorted(keys(en_block)), sorted(keys(ru_block)))
        self.assertGreater(len(keys(en_block)), 40)
        for value in values(en_block) + values(ru_block):
            self.assertTrue(value.strip())

    def test_server_without_token_is_403(self):
        from playnext import shell

        web = Path(__file__).resolve().parents[1] / "src" / "playnext" / "web"
        server = shell.make_server(web, {}, "tok")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/view",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(caught.exception.code, 403)
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()
