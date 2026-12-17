# Play Next DONE

## What was built

A Windows desktop app (Python standard library only, local web UI in Edge via the ui-kit shell) that loads one public Steam profile entered by the user, fetches library entries and store details at most once per 1.5 seconds with retries on 429, caches details and covers for 14 days in `%LOCALAPPDATA%\play-next\cache`, and picks a game by transparent mood filters with a visible scoring explanation. The interface is English by default with an `EN / RU` switcher above the promo plate, all strings in `web/strings.js`.

Screens: profile list and add form plus the optional Web API key field in the sidebar, stats on top (games in library, never played, total hours, details loaded), a big card for the picked game with cover, genres, hours, year, Metacritic or recommendations, short description, a "Why this one" list and the Play, Another, Not today and Finished buttons, mood filters below it (who with, genre chips, never played, started up to N hours, not older than N years, controller only, hide played over N hours), and a grid of the other matching games. The first run without profiles shows an `.empty` state. A private or empty library shows a steps card (open profile privacy, set profile and game details public, or add an API key) instead of a raw error.

## Commands run and their output

Tests (fixtures and a fake fetcher with a fake clock, no network):

```
$env:PYTHONPATH="src"
python -m unittest discover -s tests -v
...
Ran 18 tests in 0.676s
OK
```

The 18 tests cover: SteamID64, profile URL and vanity name parsing, vanity XML answer, library XML and JSON parsing from fixtures, appdetails parsing, a private profile producing `library_private`, a login redirect producing `library_needs_key`, the 1.5 second rate limit and the 429 backoff with substituted clocks, disallowed hosts being rejected, cache expiry after 14 days, the generated fallback cover being a valid PNG, every mood filter, scoring points and reason codes, the weighted pick being deterministic for a fixed seed and excluding the current game, a game without details not breaking the pick, "Finished" and "Not today" persisting across config reloads with snooze expiry, the API key never appearing in the state payload or in errors, `steam://run` only for a numeric appid from the loaded library, server 403 without a token, and `en` and `ru` string parity with no empty values.

Build:

```
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
...
Built G:\Projects\GitHub\play-next\dist\PlayNext and G:\Projects\GitHub\play-next\dist\PlayNext-v1.0-win64.zip
BUILD_EXIT=0
```

The archive is 12573766 bytes. The built exe was verified headless:

```
.\dist\PlayNext\PlayNext.exe --serve-only --demo
http://127.0.0.1:57721/?t=...
page_status=200
```

Screenshots were taken with the hidden headless Edge (`--serve-only --demo`) at 1200x780 in English and Russian. What I saw and fixed:

- The sidebar had a large empty band between the profile list and the language switcher because the list area grows. The list no longer grows and the language switcher is pinned above the promo plate.
- The fourth stat showed the loaded count twice ("41/41" over "Loading game details: 41 of 41"). The caption is now a plain "details loaded" label.
- Russian strings fit: the pick button, filter chips and reason lines wrap or stay inside their cards, and the horizontal scroll check stayed clean.
- The demo fallback covers (gradient plus the first letter, drawn by a tiny stdlib PNG encoder) render monospace-crisp and do not look like real Steam art, as required for the demo and screenshots.

## Decisions made along the way

- Scoring formula (also in both READMEs and in the card): quality up to 40 points from Metacritic or log-scaled recommendations, +20 never launched, +12 started and at most 5 hours, +6 per matched picked genre, +10 for a matching mode, +8 for sharing a genre with a 20+ hour favourite while this game has under 1 hour, +4 for full controller support. The pick rolls weighted by relative score squared among the top ten.
- Mode matching uses numeric Steam category ids (single-player 2, co-op 9, online co-op 37, split screen 38, multiplayer 1, online PvP 36) because category descriptions are localized and fragile.
- Details load in the background after the library arrives, never-played games first, and the header counter shows progress. The library grid works with the games whose details already arrived; games without details get a generated fallback cover and a "details have not loaded yet" reason instead of breaking the pick.
- An empty games list from the XML endpoint is treated as `library_private` (a genuinely empty public library is indistinguishable from that answer). A login redirect or non-200 answer becomes `library_needs_key`, and the steps card covers both cases.
- The "not older than N years" filter excludes games with unknown release year, because the age cannot be confirmed for them.
- "Not today" hides a game for 30 days, "Finished" forever; both live in `config.json` under the profile and expired snoozes are dropped from the hidden set on read.
- The API key is stored per install (one key field), not per profile, and "Forget profile" removes that profile's config bucket and its cached details and covers unless another loaded profile still uses the same games.
- `TASK.md` is gitignored: it is the work order for this build, not part of the product.

## What was NOT verified on live Steam

Everything below needs a real profile and real network, which were intentionally not used in this pass. The live check is left for the reviewer:

- Resolving a real vanity name through `steamcommunity.com/id/<name>?xml=1`.
- Reading a real library through the XML endpoint, including what a real private profile returns.
- Reading a real library through `IPlayerService/GetOwnedGames` with a real user Web API key.
- Fetching real `appdetails` answers, including real 429 behaviour, real category ids and localized genre and category descriptions in Russian.
- Downloading real covers from the two steamstatic hosts and their redirects.
- The Play button really opening the Steam client (`steam://run/<appid>`); the handler logic and appid validation are tested, the actual launch was not triggered.
- How long a real library of several hundred games takes to enrich in the background at one request per 1.5 seconds, and whether the counter and grid stay responsive throughout.

## Known limitations

- Public profiles only (or a profile readable with the user's own API key). No other people's data is collected.
- No completion times, no Steam tags, no price or discount filters, no wishlist or achievements. Both READMEs say this in a "What it cannot do" section.
- Steam response formats may change; a missing field degrades points or details for that game instead of crashing the pick.
- The window mode itself was not opened on screen, per the no-window rule; the same page was verified through `--serve-only` in headless Edge, from source and from the built exe.
