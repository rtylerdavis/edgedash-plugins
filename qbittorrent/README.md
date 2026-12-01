# qBittorrent for Edge Dash

An Edge Dash widget plugin, one of four for the download and Plex stack
(with SABnzbd, Seerr and Tautulli).

Built like the sabnzbd tile: down and up speed with curves, one row per
torrent with progress, size, time left, seeds or ratio. Chips filter the rows:

| Chip | qBittorrent states |
|---|---|
| Downloading | downloading, forcedDL, metaDL, forcedMetaDL, queuedDL, checkingDL, allocating |
| Seeding | uploading, forcedUP, stalledUP, queuedUP, checkingUP |
| Stalled / errored | stalledDL, error, missingFiles, unknown |
| All | everything, stopped torrents included |

Up to 100 rows per filter go to the tile; past that it says how many more.
The gauge button switches qBittorrent's alternative speed limits (pausing
everything would also stop seeding). Uses `sync/maindata`, so after the first
answer only changes cross the network. Polls every 2 seconds.

Settings: address (for example `http://192.168.1.10:8080`), and a username
and password, which can stay empty when qBittorrent's Web UI lets this
machine in without a login (its localhost or whitelisted subnet bypass). A refused login is not retried for 10 minutes, because
qBittorrent bans an address after a few failures. Per tile: which filter it
opens on.

## Development

Install from this folder and run its tests as the repository's README
describes (`tests/test_qbittorrent.py`).
