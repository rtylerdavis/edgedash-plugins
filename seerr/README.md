# Seerr for Edge Dash

An Edge Dash widget plugin, one of four for the download and Plex stack
(with SABnzbd, qBittorrent and Tautulli).

Works with Seerr, Overseerr and Jellyseerr (one API). The latest requests
with poster, who asked and where each stands, including download progress.
Chips at the top switch between all requests and pending ones; every pending
request is fetched, not only those among the latest. Pending requests have
Approve (one tap) and decline (asks first). Polls every 30 seconds and again
right after approving or declining.

Settings: address (for example `http://192.168.1.10:5055`), API key (Seerr: Settings, General), how many requests to list. Per tile:
whether it starts on all or pending.

Posters load from TMDB's image CDN. Tapping a row opens the title's page in
Seerr in the desktop browser, at Seerr's Application URL unless the plugin's
"address to open in the browser" says otherwise.

## Development

Install from this folder and run its tests as the repository's README
describes (`tests/test_sabnzbd_seerr.py`).
