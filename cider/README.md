# Cider for Edge Dash

An Edge Dash widget plugin for Cider 4 (Apple Music).

- **Player:** artwork, the song, a bar to drag and seek, shuffle, back,
  play/pause, next, repeat, love, dislike, add to library, Cider's volume.
  Tall tiles stack the artwork over the song; short ones put it beside.
- **The album:** tap the artwork to see the song's album over the tabs (over
  the whole tile when there are none): its tracks with their lengths, the one
  playing marked, the ones Apple will not play here dimmed. Tap a track to
  play the album from there; the x goes back to where you were.
- **Cider closed:** the tile says so and offers **Open Cider**, which starts
  it from its desktop entry (the package, an AppImage or the Flatpak) and
  picks it up as soon as its API answers. Only when the address is this
  computer.
- **Tabs** (wide tiles): Up Next (tap to jump), Playlists (tap to play;
  playlists without a cover get a 2x2 mosaic of the covers inside, as Apple
  Music draws them), Recently played (Apple Music's shelf: albums, playlists,
  stations; tap to play), Lyrics (only when the song has them; timed ones
  follow the song, tap a line to jump there).
- **Compact**, or tiles under 760 px wide: the player alone.
- **Quick play** (the bolt in the tile's top-right corner, in every layout): a
  pop-out with big cards for your personal station ("Sam Rivera's Station",
  found through Apple Music's `stations?filter[identity]=personal` in your
  storefront) and the playlists named in the tile's options, shuffled
  (default: Favorite Songs). One tap starts it and closes the pop-out. Per
  tile: `quick_station` (on/off) and `quick_playlists` (names).

## How it talks to Cider

Cider listens on `127.0.0.1:10767`:

- REST under `/api/v2`, token in the `apptoken` header. The official docs
  page has moved; the routes were mapped from Cider 4.0.17's own bundle.
- A Socket.IO emitter (`/socket.io`, no token), spoken by hand over a
  WebSocket: `API:Playback` events for song changes, play state and position.
- Recently played comes from Apple Music through Cider's passthrough,
  `POST /api/v1/amapi/run-v3` with `{"path": "/v1/me/recent/played"}`.
- Lyrics are asked by song id (`/api/v2/lyrics/<id>`) and only when Apple says
  the song has some: `/api/v2/lyrics/current` waits forever on a song without.
- The album comes from Apple's catalog through
  `/api/v2/amapi/catalog/songs/<id>?include=albums` and
  `/api/v2/amapi/catalog/albums/<id>?include=tracks`. A song only in your
  library (an upload) has no catalog album to show.
- Playing an album from a track: Cider's `play-collection` always starts at
  the top, so when the album is not already the queue it is started, and once
  the queue holds it, `/api/v2/queue/jump` moves to the track. The first
  track may be heard for a moment.

The position is not sent every tick: frames carry the position and when it
was true, and the tile runs its own clock; the module sends a correction when
the clock would be more than 2 seconds off.

Token permissions used: playback, Up Next, library, sound, Apple Music
sign-in, lyrics. Plugin management and app settings are not needed.

## Development

Install from this folder and run its tests as the repository's README
describes (`tests/test_cider.py`).
