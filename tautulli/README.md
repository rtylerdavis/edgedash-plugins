# Tautulli for Edge Dash

An Edge Dash widget plugin, one of four for the download and Plex stack
(with SABnzbd, qBittorrent and Seerr).

Top half: every stream with poster, title (show and episode for TV), user
and player, progress and state, direct play, direct stream or transcode (with
source and stream resolution, and HW when the encode is in hardware), LAN or
WAN or relay with the address, and bandwidth. The header sums the streams,
transcodes and bandwidth with the WAN/LAN split. Bottom half: the last 10
plays with who, where, when, how and how much was watched. Wide tiles use two
columns; with nothing playing the history takes the room; compact shows only
the streams.

Activity is asked every 5 seconds, history once a minute and at once when a
stream ends. The API key goes in the `X-Api-Key` header. Posters come from
Tautulli's image proxy, which needs the key, so the module downloads each one
once into `~/.cache/edge-dashboard/tautulli-posters/` (newest 300 kept) and
the tile gets a `file://` address; the key never reaches the tile.

Tapping a stream or a recent play opens the title's page in Tautulli
(`/info?rating_key=...`) in the desktop browser.

Settings: address (for example `http://192.168.1.10:8181`), API key
(Tautulli: Settings, Web Interface), how many recent plays, and an optional
address to open in the browser.

## Development

Install from this folder and run its tests as the repository's README
describes (`tests/test_tautulli.py`).
