# -*- coding: utf-8 -*-
"""Steam profile parsing, library parsing, mood filters and scoring. Pure logic."""
from __future__ import annotations

import html
import json
import math
import random
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

# Steam category ids used by the store API (categories[].id).
CAT_MULTIPLAYER = 1
CAT_SINGLEPLAYER = 2
CAT_COOP = 9
CAT_ONLINE_PVP = 36
CAT_ONLINE_COOP = 37
CAT_SPLIT_SCREEN = 38


class SteamError(ValueError):
    """ValueError with a machine code, the page maps codes to localized text."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------
# Profile input parsing
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"^\d{17}$")
_PROFILE_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?steamcommunity\.com/(?:profiles/(\d{17})|id/([\w\-]+))/?(?:[?#].*)?$",
    re.IGNORECASE,
)
_VANITY_RE = re.compile(r"^[\w\-]{2,32}$")


def parse_profile_input(text: str) -> tuple[str, str]:
    """Return (kind, value). Kind is steamid64 or vanity. Raises SteamError."""
    value = (text or "").strip()
    if _ID_RE.match(value):
        return "steamid64", value
    match = _PROFILE_URL_RE.match(value)
    if match:
        if match.group(1):
            return "steamid64", match.group(1)
        return "vanity", match.group(2)
    if value.lower().startswith(("http://", "https://")) or "steamcommunity.com" in value.lower():
        raise SteamError("profile_url_unsupported")
    if _VANITY_RE.match(value):
        return "vanity", value
    raise SteamError("profile_input_invalid")


def vanity_from_xml(body: bytes) -> str:
    """steamID64 out of https://steamcommunity.com/id/<name>?xml=1"""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise SteamError("vanity_not_found")
    node = root.find("steamID64")
    if node is None or not (node.text or "").strip():
        raise SteamError("vanity_not_found")
    steamid = node.text.strip()
    if not _ID_RE.match(steamid):
        raise SteamError("vanity_not_found")
    return steamid


# ---------------------------------------------------------------------------
# Library parsing
# ---------------------------------------------------------------------------


@dataclass
class LibraryGame:
    appid: int
    name: str
    playtime_minutes: int


def parse_library_xml(body: bytes) -> list[LibraryGame]:
    """Games out of /profiles/<id>/games?tab=all&xml=1. Empty list means private."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise SteamError("library_private")
    games: list[LibraryGame] = []
    for node in root.iter("game"):
        appid = node.findtext("appID")
        if not appid or not appid.strip().isdigit():
            continue
        name = (node.findtext("name") or "").strip() or f"App {appid}"
        hours = node.findtext("hoursOnRecord") or "0"
        try:
            minutes = int(round(float(hours) * 60))
        except ValueError:
            minutes = 0
        games.append(LibraryGame(int(appid), name, minutes))
    return games


def parse_library_json(body: bytes) -> list[LibraryGame]:
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        raise SteamError("library_private")
    response = payload.get("response") or {}
    raw = response.get("games")
    if not raw:
        raise SteamError("library_private")
    games = []
    for entry in raw:
        appid = entry.get("appid")
        if not isinstance(appid, int):
            continue
        games.append(
            LibraryGame(
                appid,
                str(entry.get("name") or f"App {appid}"),
                int(entry.get("playtime_forever") or 0),
            )
        )
    return games


# ---------------------------------------------------------------------------
# Game details
# ---------------------------------------------------------------------------


@dataclass
class GameDetails:
    genres: list[str] = field(default_factory=list)
    category_ids: list[int] = field(default_factory=list)
    metacritic: int | None = None
    recommendations: int = 0
    release_year: int | None = None
    short_description: str = ""
    is_free: bool = False
    game_type: str = "game"
    controller_support: str = ""
    header_image: str = ""

    @property
    def is_game(self) -> bool:
        return self.game_type == "game"


def parse_appdetails(body: bytes, appid: int) -> GameDetails | None:
    """One entry of the appdetails response. None when success is false."""
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        return None
    entry = payload.get(str(appid))
    if not entry or not entry.get("success"):
        return None
    data = entry.get("data") or {}
    genres = [html.unescape(str(g.get("description"))) for g in data.get("genres") or [] if g.get("description")]
    category_ids = []
    for cat in data.get("categories") or []:
        cid = cat.get("id")
        if isinstance(cid, int):
            category_ids.append(cid)
    metacritic = None
    meta = data.get("metacritic") or {}
    if isinstance(meta.get("score"), (int, float)):
        metacritic = int(meta["score"])
    recommendations = 0
    recs = data.get("recommendations") or {}
    if isinstance(recs.get("total"), int):
        recommendations = recs["total"]
    year = None
    match = re.search(r"\b(19\d{2}|20\d{2})\b", str((data.get("release_date") or {}).get("date") or ""))
    if match:
        year = int(match.group(1))
    return GameDetails(
        genres=genres,
        category_ids=category_ids,
        metacritic=metacritic,
        recommendations=recommendations,
        release_year=year,
        short_description=html.unescape(str(data.get("short_description") or "")),
        is_free=bool(data.get("is_free")),
        game_type=str(data.get("type") or "game"),
        controller_support=str(data.get("controller_support") or ""),
        header_image=str(data.get("header_image") or ""),
    )


# ---------------------------------------------------------------------------
# Mood filters and scoring
# ---------------------------------------------------------------------------


@dataclass
class Game:
    appid: int
    name: str
    playtime_minutes: int
    details: GameDetails | None = None

    @property
    def hours(self) -> float:
        return self.playtime_minutes / 60.0


@dataclass
class Filters:
    mode: str = "any"  # any, solo, coop, split, online
    genres: list[str] = field(default_factory=list)
    not_played_only: bool = False
    started_max_hours: float = 0.0  # >0: only started games up to this many hours
    newer_than_years: int = 0  # >0: release year not older than this
    controller_only: bool = False
    hide_played_over_hours: float = 0.0  # >0: hide games played more than this
    current_year: int = 2026


def mode_matches(game: Game, mode: str) -> bool:
    if mode == "any":
        return True
    details = game.details
    if details is None:
        return False
    ids = set(details.category_ids)
    if mode == "solo":
        return CAT_SINGLEPLAYER in ids
    if mode == "coop":
        return bool(ids & {CAT_COOP, CAT_ONLINE_COOP})
    if mode == "split":
        return CAT_SPLIT_SCREEN in ids
    if mode == "online":
        return bool(ids & {CAT_MULTIPLAYER, CAT_ONLINE_PVP, CAT_ONLINE_COOP})
    return True


def has_controller(game: Game) -> bool:
    details = game.details
    return bool(details and details.controller_support in ("full", "partial"))


def apply_filters(games: list[Game], filters: Filters, hidden: set[int]) -> list[Game]:
    out = []
    for game in games:
        if game.appid in hidden:
            continue
        if game.details is not None and not game.details.is_game:
            continue
        if filters.not_played_only and game.playtime_minutes > 0:
            continue
        if filters.started_max_hours > 0:
            if game.playtime_minutes == 0 or game.hours > filters.started_max_hours:
                continue
        if filters.hide_played_over_hours > 0 and game.hours > filters.hide_played_over_hours:
            continue
        if filters.newer_than_years > 0:
            year = game.details.release_year if game.details else None
            if year is None or year < filters.current_year - filters.newer_than_years:
                continue
        if filters.controller_only and not has_controller(game):
            continue
        if filters.genres:
            owned = set(game.details.genres) if game.details else set()
            if not owned.intersection(filters.genres):
                continue
        if not mode_matches(game, filters.mode):
            continue
        out.append(game)
    return out


def score_game(game: Game, filters: Filters, favorite_genres: set[str]) -> tuple[int, list[tuple[str, dict]]]:
    """Return (points, reason codes). Formula is documented in the README."""
    reasons: list[tuple[str, dict]] = []
    points = 0
    details = game.details
    if details is not None and details.metacritic is not None:
        quality = round(details.metacritic / 100 * 40)
        points += quality
        if details.metacritic >= 85:
            reasons.append(("reason_top_rated", {"score": details.metacritic}))
    elif details is not None and details.recommendations > 0:
        quality = round(min(1.0, math.log10(details.recommendations + 1) / 6) * 40)
        points += quality
        if details.recommendations >= 10000:
            reasons.append(("reason_popular", {"count": details.recommendations}))
    if game.playtime_minutes == 0:
        points += 20
        reasons.append(("reason_never_played", {}))
    elif game.hours <= 5:
        points += 12
        reasons.append(("reason_started_abandoned", {"hours": round(game.hours, 1)}))
    if details is not None and filters.genres:
        matched = [g for g in filters.genres if g in details.genres]
        if matched:
            points += 6 * len(matched)
            reasons.append(("reason_genre_match", {"genres": ", ".join(matched)}))
    if filters.mode != "any" and mode_matches(game, filters.mode):
        points += 10
        reasons.append((f"reason_mode_{filters.mode}", {}))
    if details is not None:
        shared = set(details.genres) & favorite_genres
        if shared and game.playtime_minutes < 3600:
            points += 8
            reasons.append(("reason_similar_favorite", {"genres": ", ".join(sorted(shared))}))
        if details.controller_support == "full":
            points += 4
            reasons.append(("reason_controller", {}))
    if details is None:
        reasons.append(("reason_no_data", {}))
    return points, reasons


def favorite_genres(games: list[Game]) -> set[str]:
    genres: set[str] = set()
    for game in games:
        if game.hours >= 20 and game.details:
            genres.update(game.details.genres)
    return genres


def weighted_pick(scored: list[tuple[Game, int]], seed: int, exclude_appid: int | None = None) -> Game | None:
    """Weighted random pick among the best scoring games. Deterministic per seed."""
    pool = [(game, score) for game, score in scored if game.appid != exclude_appid]
    if not pool:
        return None
    pool.sort(key=lambda item: (-item[1], item[0].name))
    top = pool[:10]
    best = top[0][1]
    weights = [max(1.0, (score / max(1, best)) ** 2 * 100) if best > 0 else 1.0 for _game, score in top]
    rng = random.Random(seed)
    return rng.choices([game for game, _score in top], weights=weights, k=1)[0]
