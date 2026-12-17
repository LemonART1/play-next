# -*- coding: utf-8 -*-
"""Play Next server: profiles, library loading, picking and covers."""
from __future__ import annotations

import argparse
import os
import random
import tempfile
import threading
import time
from pathlib import Path

from . import shell
from .core import (
    CAT_COOP,
    CAT_MULTIPLAYER,
    CAT_ONLINE_COOP,
    CAT_ONLINE_PVP,
    CAT_SINGLEPLAYER,
    CAT_SPLIT_SCREEN,
    Filters,
    Game,
    GameDetails,
    SteamError,
    apply_filters,
    favorite_genres,
    score_game,
    weighted_pick,
)
from .steam import DiskCache, SteamClient, fallback_cover_png
from .store import Config, app_dir

APP_TITLE = "Play Next"
DEMO_NAMES = [
    "Starforge Tactics", "Moonbrew Valley", "Ironpetal", "The Clockwork Ear",
    "Paper Lanterns", "Deep Signal", "Cinder Reef", "The Ninth Orchard",
    "Velvet Meridian", "Hollow Circuit", "Ashen Courier", "Little Comets",
    "The Salt Archive", "Gloaming Post", "Quartz Breaker", "Fernway",
    "The Undertone", "Copper Mirage", "Winter Cartographer", "Briar Atlas",
    "The Hollow Tide", "Magnet Bloom", "Static Bloom", "The Amber Relay",
    "Low Orbit Lark", "The Glass Apiary", "Rookery Nine", "Pale Machinery",
    "The Sable Forecast", "Umbra Cartel", "The Fringe Harmonic", "Cobalt",
    "The Quiet Engine", "Marigold Protocol", "The Dune Listener", "Vaporline",
    "The Seventh Meadow", "Onyx Tide", "The Paper Observatory", "Slow Aurora",
]
DEMO_GENRES = ["Action", "RPG", "Strategy", "Indie", "Adventure", "Simulation", "Racing", "Horror", "Puzzle", "Sports"]
CATEGORY_BY_MODE = {
    "solo": [CAT_SINGLEPLAYER],
    "coop": [CAT_SINGLEPLAYER, CAT_COOP],
    "split": [CAT_MULTIPLAYER, CAT_SPLIT_SCREEN],
    "online": [CAT_MULTIPLAYER, CAT_ONLINE_PVP, CAT_ONLINE_COOP],
    "all": [CAT_SINGLEPLAYER, CAT_MULTIPLAYER],
}


def make_demo_games() -> list[Game]:
    games = []
    for index, name in enumerate(DEMO_NAMES):
        genre = DEMO_GENRES[index % len(DEMO_GENRES)]
        second = DEMO_GENRES[(index * 3 + 2) % len(DEMO_GENRES)]
        if index % 5 == 0:
            minutes = 0
        elif index % 5 == 1:
            minutes = 40 + index * 7
        elif index % 5 == 2:
            minutes = 300 + index * 23
        elif index % 5 == 3:
            minutes = 1500 + index * 61
        else:
            minutes = 8000 + index * 137
        modes = ["solo", "coop", "split", "online", "all"]
        mode = modes[index % len(modes)]
        details = GameDetails(
            genres=[genre] if genre == second else [genre, second],
            category_ids=list(CATEGORY_BY_MODE[mode]),
            metacritic=(55 + (index * 37) % 46) if index % 4 else None,
            recommendations=300 * ((index * 7919) % 400 + 1),
            release_year=2009 + (index * 3) % 17,
            short_description=(
                f"A hand-made demo entry about {name.lower()}: paced {genre.lower()} sessions, "
                "built from generated data for this preview."
            ),
            is_free=index % 9 == 0,
            game_type="game",
            controller_support=("full", "partial", "")[index % 3],
            header_image="",
        )
        games.append(Game(appid=4000 + index, name=name, playtime_minutes=minutes, details=details))
    games.append(
        Game(
            appid=4999,
            name="Starforge Tactics Soundtrack",
            playtime_minutes=0,
            details=GameDetails(genres=["Indie"], game_type="music", short_description="Demo soundtrack entry."),
        )
    )
    return games


class AppState:
    def __init__(self, demo: bool = False, data_dir: Path | None = None, opener=None):
        self.demo = demo
        self.dir = Path(data_dir) if data_dir else app_dir()
        self.config = Config(self.dir / "config.json")
        self.cache = DiskCache(self.dir / "cache")
        self.client = SteamClient()
        self.opener = opener or self._open_steam_url
        self.work_dir = Path(tempfile.mkdtemp(prefix="play-next-"))
        self.covers_dir = self.work_dir / "fallback-covers"
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        self.libraries: dict[str, list[Game]] = {}
        self.selected_appid: int | None = None
        self.last_error = ""
        self.job = {"running": False, "progress": 0, "error_code": "", "done": True}
        self.generation = 0
        self.lock = threading.Lock()
        if demo:
            self._install_demo()

    @staticmethod
    def _open_steam_url(url: str) -> None:
        if os.name == "nt":
            os.startfile(url)  # noqa: S606 - url is built from a validated numeric appid
        else:
            import webbrowser

            webbrowser.open(url)

    # -- demo -------------------------------------------------------------------
    def _install_demo(self) -> None:
        demo_id = "76561198000000001"
        self.config.data["profiles"] = [{"id": demo_id, "label": "Demo Player"}]
        self.config.data["active"] = demo_id
        self.libraries[demo_id] = make_demo_games()
        self.selected_appid = None

    # -- library loading ----------------------------------------------------------
    def _run_job(self, fn) -> None:
        with self.lock:
            if self.job["running"]:
                raise ValueError("job_busy")
            self.job = {"running": False, "progress": 0, "error_code": "", "done": False}

        def target() -> None:
            with self.lock:
                self.job["running"] = True
            try:
                fn(self.job)
                with self.lock:
                    self.job.update({"running": False, "done": True, "progress": 100})
            except SteamError as error:
                with self.lock:
                    self.job.update({"running": False, "done": True, "error_code": error.code})
                    self.last_error = error.code
            except Exception:
                with self.lock:
                    self.job.update({"running": False, "done": True, "error_code": "job_failed"})
                    self.last_error = "job_failed"

        threading.Thread(target=target, daemon=True).start()

    def start_load(self, steamid: str) -> None:
        self.generation += 1
        generation = self.generation

        def work(job) -> None:
            api_key = self.config.api_key
            library = self.client.library(steamid, api_key)
            games: list[Game] = []
            for entry in library:
                cached = self.cache.get_details(entry.appid)
                games.append(Game(entry.appid, entry.name, entry.playtime_minutes, cached))
            with self.lock:
                self.libraries[steamid] = games
                self.last_error = ""
                self.selected_appid = None
            job["progress"] = 30
            self._start_details_worker(steamid, generation, games)

        self._run_job(work)

    def _start_details_worker(self, steamid: str, generation: int, games: list[Game]) -> None:
        def work() -> None:
            language = self._ui_language
            ordered = sorted(
                games,
                key=lambda g: (0 if g.playtime_minutes == 0 else 1, -g.playtime_minutes, g.name),
            )
            total = max(1, len(ordered))
            for index, game in enumerate(ordered):
                if generation != self.generation:
                    return
                if game.details is None:
                    details = self.client.appdetails(game.appid, language)
                    if details is not None:
                        with self.lock:
                            game.details = details
                        self.cache.put_details(game.appid, details)
                        if details.header_image:
                            cover = self.client.download_cover(details.header_image)
                            if cover:
                                suffix = ".jpg"
                                self.cache.put_cover(game.appid, cover, suffix)
                with self.lock:
                    self.job["progress"] = 30 + int(70 * (index + 1) / total)

        threading.Thread(target=work, daemon=True).start()

    _ui_language = "en"

    # -- view ---------------------------------------------------------------------
    def _active_games(self) -> list[Game]:
        steamid = self.config.active_id()
        return self.libraries.get(steamid, [])

    def _game_payload(self, game: Game, filters: Filters, favorites: set[str]) -> dict:
        details = game.details
        score, reasons = score_game(game, filters, favorites)
        return {
            "appid": game.appid,
            "name": game.name,
            "hours": round(game.hours, 1),
            "has_details": details is not None,
            "genres": list(details.genres) if details else [],
            "year": details.release_year if details else None,
            "metacritic": details.metacritic if details else None,
            "recommendations": details.recommendations if details else 0,
            "description": details.short_description if details else "",
            "controller": details.controller_support if details else "",
            "score": score,
            "reasons": [{"code": code, "vars": vars_} for code, vars_ in reasons],
            "cover": f"cover{game.appid}",
        }

    def view(self, raw_filters: dict, seed: int | None = None, exclude: int | None = None, force: int | None = None) -> dict:
        with self.lock:
            steamid = self.config.active_id()
            games = list(self._active_games())
            hidden = self.config.hidden_appids(steamid, int(time.time())) if steamid else set()
            self._ui_language = str(raw_filters.get("lang") or "en")
        filters = self._parse_filters(raw_filters)
        favorites = favorite_genres(games)
        eligible = apply_filters(games, filters, hidden)
        scored = [(game, score_game(game, filters, favorites)[0]) for game in eligible]
        selected_game = None
        if force is not None:
            forced = next((g for g in eligible if g.appid == force), None)
            if forced is not None:
                selected_game = forced
                self.selected_appid = forced.appid
        if selected_game is None and seed is not None:
            picked = weighted_pick(scored, seed, exclude_appid=exclude)
            if picked is not None:
                selected_game = picked
                self.selected_appid = picked.appid
        if selected_game is None and self.selected_appid is not None:
            selected_game = next((g for g in eligible if g.appid == self.selected_appid), None)
        if selected_game is None and scored:
            picked = weighted_pick(scored, seed if seed is not None else 7)
            if picked is not None:
                selected_game = picked
                self.selected_appid = picked.appid
        grid = [
            self._game_payload(game, filters, favorites)
            for game in eligible
            if selected_game is None or game.appid != selected_game.appid
        ]
        grid.sort(key=lambda item: (-item["score"], item["name"]))
        known = [g for g in games if g.details is None or g.details.is_game]
        return {
            "profiles": self.config.profiles(),
            "active": steamid,
            "has_key": bool(self.config.api_key),
            "is_demo": self.demo,
            "load_error": self.last_error,
            "job": dict(self.job),
            "stats": {
                "total": len(known),
                "never_played": sum(1 for g in known if g.playtime_minutes == 0),
                "total_hours": round(sum(g.hours for g in known)),
                "details_loaded": sum(1 for g in games if g.details is not None),
                "details_total": len(games),
            },
            "genres": sorted({genre for game in games if game.details for genre in game.details.genres}),
            "selected": self._game_payload(selected_game, filters, favorites) if selected_game else None,
            "grid": grid[:120],
            "filtered_count": len(eligible),
        }

    @staticmethod
    def _parse_filters(raw: dict) -> Filters:
        genres = raw.get("genres") if isinstance(raw.get("genres"), list) else []
        return Filters(
            mode=str(raw.get("mode") or "any"),
            genres=[str(g) for g in genres],
            not_played_only=bool(raw.get("not_played_only")),
            started_max_hours=float(raw.get("started_max_hours") or 0),
            newer_than_years=int(raw.get("newer_than_years") or 0),
            controller_only=bool(raw.get("controller_only")),
            hide_played_over_hours=float(raw.get("hide_played_over_hours") or 0),
            current_year=int(time.strftime("%Y")),
        )

    # -- covers ---------------------------------------------------------------------
    def cover_path(self, appid: int) -> Path:
        cached = self.cache.cover_path(appid)
        if cached is not None:
            return cached
        fallback = self.covers_dir / f"cover_{appid}.png"
        if not fallback.is_file():
            game = next((g for g in self._active_games() if g.appid == appid), None)
            name = game.name if game else f"App {appid}"
            fallback.write_bytes(fallback_cover_png(name))
        return fallback


def build_handlers(state: AppState) -> dict:
    def view(body: dict) -> dict:
        return state.view(
            body.get("filters") or {},
            seed=body.get("seed"),
            exclude=body.get("exclude"),
            force=body.get("force"),
        )

    def add_profile(body: dict) -> dict:
        text = str(body.get("input") or "")
        if state.demo:
            raise ValueError("job_failed")
        steamid = state.client.resolve(text)
        label = str(body.get("label") or "").strip() or text
        state.config.add_profile(steamid, label)
        state.start_load(steamid)
        return {}

    def select_profile(body: dict) -> dict:
        steamid = str(body.get("id") or "")
        state.config.set_active(steamid)
        with state.lock:
            loaded = steamid in state.libraries
        if not loaded and not state.demo:
            state.start_load(steamid)
        return {}

    def remove_profile(body: dict) -> dict:
        steamid = str(body.get("id") or "")
        with state.lock:
            games = state.libraries.pop(steamid, [])
        # Forget this profile's games from the disk cache when no other
        # loaded library still references them.
        others = {g.appid for lib in state.libraries.values() for g in lib}
        for game in games:
            if game.appid not in others:
                state.cache.data.pop(str(game.appid), None)
                for cover in state.cache.covers_dir.glob(f"cover_{game.appid}.*"):
                    cover.unlink(missing_ok=True)
        state.cache.save()
        state.config.remove_profile(steamid)
        state.selected_appid = None
        state.last_error = ""
        return {}

    def set_api_key(body: dict) -> dict:
        state.config.set_api_key(str(body.get("key") or ""))
        return {"has_key": bool(state.config.api_key)}

    def clear_api_key(body: dict) -> dict:
        state.config.set_api_key("")
        return {"has_key": False}

    def play(body: dict) -> dict:
        raw = body.get("appid")
        if not isinstance(raw, int) or isinstance(raw, bool):
            raise ValueError("bad_appid")
        if raw not in {g.appid for g in state._active_games()}:
            raise ValueError("bad_appid")
        state.opener(f"steam://run/{raw}")
        return {"ok": True}

    def snooze(body: dict) -> dict:
        steamid = state.config.active_id()
        state.config.snooze(steamid, int(body.get("appid")), int(time.time()))
        return {}

    def finish(body: dict) -> dict:
        steamid = state.config.active_id()
        state.config.mark_finished(steamid, int(body.get("appid")))
        return {}

    def media(body: dict) -> dict:
        media_id = str(body.get("id") or "")
        if not media_id.startswith("cover"):
            raise ValueError("media_not_found")
        suffix = media_id.removeprefix("cover")
        if not suffix.isdigit():
            raise ValueError("media_not_found")
        return {"path": str(state.cover_path(int(suffix)))}

    return {
        "view": view,
        "add_profile": add_profile,
        "select_profile": select_profile,
        "remove_profile": remove_profile,
        "set_api_key": set_api_key,
        "clear_api_key": clear_api_key,
        "play": play,
        "snooze": snooze,
        "finish": finish,
        "media": media,
    }


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="playnext")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--serve-only", action="store_true")
    args = parser.parse_args(argv)

    state = AppState(demo=args.demo)
    handlers = build_handlers(state)
    web_dir = Path(__file__).resolve().parent / "web"

    if args.serve_only:
        import secrets
        import threading

        settings_path = app_dir() / "lang.txt"
        full_handlers = {"lang": shell.language_handler(settings_path), **handlers}
        token = secrets.token_urlsafe(24)
        server = shell.make_server(web_dir, full_handlers, token)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"http://127.0.0.1:{server.server_port}/?t={token}", flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
    else:
        shell.run(web_dir, handlers, title=APP_TITLE)


if __name__ == "__main__":
    main()
