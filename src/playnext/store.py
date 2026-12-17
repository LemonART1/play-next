# -*- coding: utf-8 -*-
"""Local config: profiles, API key and per-profile hidden games.

Everything lives in %LOCALAPPDATA%\\play-next\\config.json. The API key is
stored there only and is never included in state payloads or error messages.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def app_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "play-next" if base else Path.home() / ".play-next"
    root.mkdir(parents=True, exist_ok=True)
    return root


class Config:
    def __init__(self, path: Path | None = None, snooze_days: int = 30):
        self.path = Path(path) if path else app_dir() / "config.json"
        self.snooze_days = snooze_days
        self.data: dict = {"api_key": "", "profiles": [], "active": "", "hidden": {}}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = {**self.data, **loaded}
            except (ValueError, OSError):
                pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    @property
    def api_key(self) -> str:
        return str(self.data.get("api_key") or "")

    def set_api_key(self, key: str) -> None:
        self.data["api_key"] = (key or "").strip()
        self.save()

    def profiles(self) -> list[dict]:
        return list(self.data.get("profiles") or [])

    def add_profile(self, steamid: str, label: str) -> dict:
        profiles = self.profiles()
        for profile in profiles:
            if profile.get("id") == steamid:
                self.data["active"] = steamid
                self.save()
                return profile
        entry = {"id": steamid, "label": label or steamid}
        profiles.append(entry)
        self.data["profiles"] = profiles
        self.data["active"] = steamid
        self.save()
        return entry

    def remove_profile(self, steamid: str) -> None:
        self.data["profiles"] = [p for p in self.profiles() if p.get("id") != steamid]
        hidden = self.data.get("hidden") or {}
        hidden.pop(steamid, None)
        self.data["hidden"] = hidden
        if self.data.get("active") == steamid:
            rest = self.data["profiles"]
            self.data["active"] = rest[0]["id"] if rest else ""
        self.save()

    def active_id(self) -> str:
        active = str(self.data.get("active") or "")
        if active and any(p.get("id") == active for p in self.profiles()):
            return active
        profiles = self.profiles()
        return profiles[0]["id"] if profiles else ""

    def set_active(self, steamid: str) -> None:
        if any(p.get("id") == steamid for p in self.profiles()):
            self.data["active"] = steamid
            self.save()

    def _bucket(self, steamid: str) -> dict:
        hidden = self.data.setdefault("hidden", {})
        return hidden.setdefault(steamid, {"finished": [], "snoozed": {}})

    def mark_finished(self, steamid: str, appid: int) -> None:
        bucket = self._bucket(steamid)
        if appid not in bucket["finished"]:
            bucket["finished"].append(appid)
        bucket["snoozed"].pop(str(appid), None)
        self.save()

    def snooze(self, steamid: str, appid: int, now_ts: int) -> None:
        bucket = self._bucket(steamid)
        bucket["snoozed"][str(appid)] = now_ts + self.snooze_days * 86400
        self.save()

    def hidden_appids(self, steamid: str, now_ts: int) -> set[int]:
        bucket = (self.data.get("hidden") or {}).get(steamid) or {}
        hidden = {int(a) for a in bucket.get("finished") or []}
        for appid, until in (bucket.get("snoozed") or {}).items():
            if int(until) > now_ts:
                hidden.add(int(appid))
            else:
                # Expired snooze is dropped lazily on the next write.
                pass
        return hidden
