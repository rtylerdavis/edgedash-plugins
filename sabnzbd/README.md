# SABnzbd for Edge Dash

An Edge Dash widget plugin, one of four for the download and Plex stack
(with qBittorrent, Seerr and Tautulli).

Speed with a curve, every download with progress, size and time left, jobs
being verified, repaired or extracted, and the last few finished or failed.
One button pauses and resumes the queue. Tapping a download slides it over to
show a Delete button (it removes the job and its partial files; the button
ignores taps for its first 350 ms, and the row slides back after 5 s).

It asks SABnzbd every 2 seconds while something moves. While idle it skips
every other 2-second tick (the idle wait is 3 seconds), so it asks every 4
seconds and a new download shows up within about 4 seconds.

Settings: address (for example `http://192.168.1.10:8080`, with SABnzbd's URL
base if it uses one), API key (SABnzbd: Config, General), how many finished
jobs to show.

## Development

Install from this folder and run its tests as the repository's README
describes (`tests/test_sabnzbd_seerr.py`).
