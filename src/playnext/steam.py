# -*- coding: utf-8 -*-
"""Steam HTTP client: whitelisted hosts, rate limiting, retries, disk cache.

Only the Python standard library. The fetch function is injectable so tests
never touch the network: fetch(url) -> (status, body_bytes, final_url).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlparse

from .core import (
    GameDetails,
    LibraryGame,
    SteamError,
    parse_appdetails,
    parse_library_json,
    parse_library_xml,
    vanity_from_xml,
)

ALLOWED_HOSTS = {
    "steamcommunity.com",
    "api.steampowered.com",
    "store.steampowered.com",
    "cdn.cloudflare.steamstatic.com",
    "shared.cloudflare.steamstatic.com",
}
CACHE_DAYS = 14
MIN_INTERVAL_SECONDS = 1.5


def host_allowed(host: str, allowed: set[str] | None = None) -> bool:
    host = (host or "").lower()
    if allowed is not None:
        return host in allowed
    return host in ALLOWED_HOSTS or host.endswith(".steamstatic.com")


def check_url(url: str) -> None:
    if not host_allowed(urlparse(url).hostname or ""):
        raise SteamError("host_not_allowed")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Redirects may only lead to allowed hosts, so keys never travel elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SafeRedirect)


def default_fetch(url: str):
    check_url(url)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "PlayNext/1.0", "Accept": "application/json, text/xml, text/html"},
    )
    try:
        with _OPENER.open(request, timeout=20) as response:
            return response.status, response.read(), response.geturl()
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.geturl()
    except urllib.error.URLError as error:
        raise SteamError("network_error") from error


class SteamClient:
    def __init__(self, fetch=default_fetch, now_parser=None, sleep=time.sleep, monotonic=time.monotonic):
        self._fetch = fetch
        self._sleep = sleep
        self._monotonic = monotonic
        self._now_parser = now_parser or (lambda: int(time.time()))
        self._last_request_at = 0.0
        self.request_count = 0

    def _throttle(self) -> None:
        if self.request_count == 0:
            return
        wait = MIN_INTERVAL_SECONDS - (self._monotonic() - self._last_request_at)
        if wait > 0:
            self._sleep(wait)

    def get(self, url: str, throttle: bool = True, retries: int = 3) -> tuple[int, bytes, str]:
        check_url(url)
        for attempt in range(retries + 1):
            if throttle:
                self._throttle()
            self._last_request_at = self._monotonic()
            self.request_count += 1
            status, body, final_url = self._fetch(url)
            if status == 429 and attempt < retries:
                self._sleep(MIN_INTERVAL_SECONDS * (attempt + 1) * 4)
                continue
            return status, body, final_url
        return 429, b"", url  # pragma: no cover, loop always returns earlier

    # -- profile and library ---------------------------------------------------
    def resolve(self, text: str) -> str:
        from .core import parse_profile_input

        kind, value = parse_profile_input(text)
        if kind == "steamid64":
            return value
        _status, body, _final = self.get(
            f"https://steamcommunity.com/id/{quote(value)}?xml=1", throttle=False
        )
        return vanity_from_xml(body)

    def library_with_key(self, steamid: str, api_key: str) -> list[LibraryGame]:
        url = (
            "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
            f"?key={quote(api_key)}&steamid={quote(steamid)}"
            "&include_appinfo=true&include_played_free_games=true&format=json"
        )
        status, body, _final = self.get(url, throttle=False)
        if status != 200:
            if status in (401, 403):
                raise SteamError("library_private")
            raise SteamError("network_error")
        return parse_library_json(body)

    def library_without_key(self, steamid: str) -> list[LibraryGame]:
        url = f"https://steamcommunity.com/profiles/{steamid}/games?tab=all&xml=1"
        status, body, final_url = self.get(url, throttle=False)
        if "login" in final_url or status in (301, 302, 303):
            raise SteamError("library_needs_key")
        if status != 200:
            raise SteamError("library_needs_key")
        games = parse_library_xml(body)
        if not games:
            raise SteamError("library_private")
        return games

    def library(self, steamid: str, api_key: str = "") -> list[LibraryGame]:
        if api_key:
            return self.library_with_key(steamid, api_key)
        try:
            return self.library_without_key(steamid)
        except SteamError as error:
            if error.code == "library_needs_key" and api_key:
                return self.library_with_key(steamid, api_key)
            raise

    # -- game details ----------------------------------------------------------
    def appdetails(self, appid: int, language: str) -> GameDetails | None:
        lang = "russian" if language == "ru" else "english"
        url = f"https://store.steampowered.com/api/appdetails?appids={appid}&cc=us&l={lang}"
        status, body, _final = self.get(url, throttle=True)
        if status != 200:
            return None
        return parse_appdetails(body, appid)

    def download_cover(self, url: str) -> bytes | None:
        if not url:
            return None
        try:
            check_url(url)
        except SteamError:
            return None
        status, body, _final = self.get(url, throttle=True, retries=1)
        if status != 200 or not body:
            return None
        return body


# ---------------------------------------------------------------------------
# Disk cache: details JSON plus cover files
# ---------------------------------------------------------------------------


class DiskCache:
    def __init__(self, cache_dir: Path, now_parser=None):
        self.dir = Path(cache_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._now = now_parser or (lambda: int(time.time()))
        self.path = self.dir / "cache.json"
        self.covers_dir = self.dir / "covers"
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        self.data: dict[str, dict] = {}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except (ValueError, OSError):
                self.data = {}

    def _fresh(self, entry: dict) -> bool:
        fetched = entry.get("fetched_at", 0)
        return (self._now() - int(fetched)) < CACHE_DAYS * 86400

    def get_details(self, appid: int) -> GameDetails | None:
        entry = self.data.get(str(appid))
        if not entry or not self._fresh(entry):
            return None
        raw = entry.get("data")
        if not isinstance(raw, dict):
            return None
        return GameDetails(
            genres=list(raw.get("genres") or []),
            category_ids=list(raw.get("category_ids") or []),
            metacritic=raw.get("metacritic"),
            recommendations=int(raw.get("recommendations") or 0),
            release_year=raw.get("release_year"),
            short_description=str(raw.get("short_description") or ""),
            is_free=bool(raw.get("is_free")),
            game_type=str(raw.get("game_type") or "game"),
            controller_support=str(raw.get("controller_support") or ""),
            header_image=str(raw.get("header_image") or ""),
        )

    def put_details(self, appid: int, details: GameDetails) -> None:
        self.data[str(appid)] = {
            "fetched_at": self._now(),
            "data": {
                "genres": details.genres,
                "category_ids": details.category_ids,
                "metacritic": details.metacritic,
                "recommendations": details.recommendations,
                "release_year": details.release_year,
                "short_description": details.short_description,
                "is_free": details.is_free,
                "game_type": details.game_type,
                "controller_support": details.controller_support,
                "header_image": details.header_image,
            },
        }
        self.save()

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def cover_path(self, appid: int) -> Path | None:
        for candidate in sorted(self.covers_dir.glob(f"cover_{appid}.*")):
            if candidate.is_file():
                return candidate
        return None

    def put_cover(self, appid: int, data: bytes, suffix: str = ".jpg") -> Path:
        target = self.covers_dir / f"cover_{appid}{suffix}"
        target.write_bytes(data)
        return target


# ---------------------------------------------------------------------------
# Fallback cover: generated PNG with stdlib only (gradient plus first letter)
# ---------------------------------------------------------------------------

_FONT_3x5 = {
    "A": (".#.", "#.#", "###", "#.#", "#.#"),
    "B": ("##.", "#.#", "##.", "#.#", "##."),
    "C": (".##", "#..", "#..", "#..", ".##"),
    "D": ("##.", "#.#", "#.#", "#.#", "##."),
    "E": ("###", "#..", "##.", "#..", "###"),
    "F": ("###", "#..", "##.", "#..", "#.."),
    "G": (".##", "#..", "#.#", "#.#", ".##"),
    "H": ("#.#", "#.#", "###", "#.#", "#.#"),
    "I": ("###", ".#.", ".#.", ".#.", "###"),
    "J": ("..#", "..#", "..#", "#.#", ".#."),
    "K": ("#.#", "#.#", "##.", "#.#", "#.#"),
    "L": ("#..", "#..", "#..", "#..", "###"),
    "M": ("#.#", "###", "###", "#.#", "#.#"),
    "N": ("#.#", "##.#", "#.##", "#.#", "#.#"),
    "O": (".#.", "#.#", "#.#", "#.#", ".#."),
    "P": ("##.", "#.#", "##.", "#..", "#.."),
    "Q": (".#.", "#.#", "#.#", "##.", "..#"),
    "R": ("##.", "#.#", "##.", "#.#", "#.#"),
    "S": (".##", "#..", ".#.", "..#", "##."),
    "T": ("###", ".#.", ".#.", ".#.", ".#."),
    "U": ("#.#", "#.#", "#.#", "#.#", "###"),
    "V": ("#.#", "#.#", "#.#", "#.#", ".#."),
    "W": ("#.#", "#.#", "#.#", "###", "#.#"),
    "X": ("#.#", "#.#", ".#.", "#.#", "#.#"),
    "Y": ("#.#", "#.#", ".#.", ".#.", ".#."),
    "Z": ("###", "..#", ".#.", "#..", "###"),
    "0": ("###", "#.#", "#.#", "#.#", "###"),
    "1": (".#.", "##.", ".#.", ".#.", "###"),
    "2": ("##.", "..#", ".#.", "#..", "###"),
    "3": ("##.", "..#", ".#.", "..#", "##."),
    "4": ("#.#", "#.#", "###", "..#", "..#"),
    "5": ("###", "#..", "##.", "..#", "##."),
    "6": (".##", "#..", "##.", "#.#", ".#."),
    "7": ("###", "..#", ".#.", ".#.", ".#."),
    "8": (".#.", "#.#", ".#.", "#.#", ".#."),
    "9": (".#.", "#.#", ".##", "..#", "##."),
}


def png_rgb(width: int, height: int, rows: list[bytes]) -> bytes:
    """Encode raw RGB rows (without filter bytes) as PNG."""
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + row for row in rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def fallback_cover_png(name: str, width: int = 460, height: int = 215) -> bytes:
    digest = 0
    for char in name:
        digest = (digest * 31 + ord(char)) & 0xFFFFFFFF
    hue = digest % 360
    import colorsys

    r1, g1, b1 = colorsys.hsv_to_rgb(hue / 360, 0.55, 0.55)
    r2, g2, b2 = colorsys.hsv_to_rgb(((hue + 60) % 360) / 360, 0.65, 0.35)
    letter = (name.strip()[:1] or "?").upper()
    glyph = _FONT_3x5.get(letter, _FONT_3x5["?"] if "?" in _FONT_3x5 else _FONT_3x5["A"])
    scale = 22
    glyph_w = 3 * scale
    glyph_h = 5 * scale
    start_x = (width - glyph_w) // 2
    start_y = (height - glyph_h) // 2
    rows: list[bytes] = []
    for y in range(height):
        row = bytearray()
        t = y / max(1, height - 1)
        for x in range(width):
            u = x / max(1, width - 1)
            blend = (t + u) / 2
            r = int(255 * (r1 + (r2 - r1) * blend))
            g = int(255 * (g1 + (g2 - g1) * blend))
            b = int(255 * (b1 + (b2 - b1) * blend))
            gx = (x - start_x) // scale if start_x <= x < start_x + glyph_w else -1
            gy = (y - start_y) // scale if start_y <= y < start_y + glyph_h else -1
            if 0 <= gx < 3 and 0 <= gy < 5 and glyph[gy][gx] == "#":
                r, g, b = 245, 242, 235
            row += bytes((r, g, b))
        rows.append(bytes(row))
    return png_rgb(width, height, rows)
