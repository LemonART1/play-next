[Русская версия](README.ru.md)

# Play Next

Play Next picks a game from your public Steam library for your mood tonight and explains why that game in plain words. No neural networks: transparent rules you can see in the window.

![Play Next main window](docs/screenshot.png)

## Run

Download the archive from the releases page, unpack it and run `PlayNext.exe`. The window opens in English, the `EN / RU` switcher in the sidebar switches immediately. Add your profile (SteamID64, a profile link or a profile name), set the mood filters and press "Pick for me".

From source, with Python 3.11 or newer, no dependencies to install:

```powershell
$env:PYTHONPATH = "src"
python -m playnext
```

Useful flags: `--demo` opens the window with an invented 40 game library and no network, `--serve-only` prints the local address and serves without a window.

## Make your library visible

Play Next can only read a public library. If Steam returns nothing, the program shows these steps on screen:

1. Open steamcommunity.com and go to your profile.
2. Choose "Edit profile", then "Privacy settings".
3. Set "Profile" to Public and "Game details" to Public.

Alternatively, add your own Steam Web API key in the sidebar: the library is then read through `IPlayerService/GetOwnedGames` and also works with a partly private profile. The key is stored only in `%LOCALAPPDATA%\play-next\config.json`, is shown as dots in the window and never appears in error texts, logs or screenshots. "Forget profile" removes the profile, its hidden games and its cached data from this computer.

## Where the data comes from

The Python side talks to Steam only, the page itself never goes to the internet. Allowed hosts: `steamcommunity.com`, `api.steampowered.com`, `store.steampowered.com`, `cdn.cloudflare.steamstatic.com` and `shared.cloudflare.steamstatic.com`.

- Profile name to SteamID64: `steamcommunity.com/id/<name>?xml=1`.
- Library without a key: `steamcommunity.com/profiles/<id>/games?tab=all&xml=1`.
- Library with your key: `IPlayerService/GetOwnedGames/v1` with appinfo and free games included.
- Game details: `store.steampowered.com/api/appdetails` in the interface language (`english` or `russian`), at most one request per 1.5 seconds, with pauses and retries on 429. Details and covers are cached in `%LOCALAPPDATA%\play-next\cache` for 14 days. Entries that are not games (tools, soundtracks, demos) are hidden.
- The "Play" button opens `steam://run/<appid>` for a numeric appid from your own loaded library only.

Steam can change its response formats at any time. If a field disappears, the game simply gets fewer points or no details card section, the rest of the library keeps working.

## Scoring

Each game that passes the mood filters gets points, shown in the "Why this one" card:

- Quality, up to 40 points: Metacritic score scaled to 40, or, without a score, recommendation count on a log scale capped at 40.
- Never launched: +20. Started and played at most 5 hours: +12.
- Each picked genre the game has: +6.
- Mode matches the pick (alone, co-op, split screen, online): +10.
- Shares a genre with a game you played 20 or more hours and you played this one under 1 hour: +8.
- Full controller support: +4.

"Pick for me" takes the ten best scoring games and rolls a weighted pick among them, weighted by relative score squared. The card lists the reasons that earned points. "Another" rolls again excluding the current game, "Not today" hides a game for 30 days, "Finished" hides it for good; both are stored locally per profile.

## What it cannot do

- No completion time estimates: there is no data source in the program for how long a game takes.
- No Steam tags: only the official genres and categories from the store page are used.
- Public profiles (or a profile readable with your API key) only. Private profiles of other people are never touched: the program loads exactly the one profile its owner entered.
- No filtering by store price, discounts or hardware requirements, and no wishlist or achievement data.

## Build

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
```

The script creates a virtual environment, builds `dist\PlayNext\PlayNext.exe` with PyInstaller and packs `dist\PlayNext-v1.0-win64.zip` with `LICENSE`, `THIRD_PARTY.md` and the license texts inside.

## Tests

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

Tests use hand written fixtures and a fake fetcher with a fake clock, so they never touch the network.
