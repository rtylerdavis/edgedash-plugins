"""Cider: Apple Music on the display, played, steered and browsed.

Cider 4 answers on 127.0.0.1:10767: a REST API (`/api/v2`, the app token in
the `apptoken` header) and a Socket.IO emitter that needs no token. The
module listens on the emitter for what changes by itself (the song, play and
pause, the position) and asks the REST API for the rest:

* every POLL seconds: state, position, shuffle, repeat, volume, rating
* on a new song: the song, its rating, Up Next, its lyrics (by song id, and
  only when Apple says it has some: Cider's "current lyrics" waits forever
  on a song without), and soon after, Recently played
* now and then: the library playlists (every PLAYLISTS_EVERY seconds)
* when the tile asks: the playing song's album with its tracks, through
  `/api/v2/amapi/catalog` (Apple's catalog, the listener's storefront)

Recently played comes from Apple Music itself, through Cider's passthrough
(`/api/v1/amapi/run-v3`, path `/v1/me/recent/played`): albums, playlists and
stations, the shelf Apple Music shows.

The position is not sent with every tick: a frame carries the position and
the moment it was true, and the tile runs its own clock from there. A frame
goes out when the song, the state or something the tile shows changes, or
when the clock would be more than DRIFT seconds off.

When Cider is closed, the tile offers to open it: `launch` starts the app
from its desktop entry, outside the dashboard's service (see host.detach),
and the module looks for it every two seconds until it answers.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import Any, ClassVar

import httpx
from loguru import logger
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from backend import host
from backend.modules.base import Module, SettingField, register_module

NAME = "cider"
DEFAULT_URL = "http://127.0.0.1:10767"
TIMEOUT = 6.0
#: Seconds the tile's own clock may drift before a correction goes out.
DRIFT = 2.0
PLAYLISTS_EVERY = 600.0
RECENT_EVERY = 300.0
#: The personal station's id does not change; asked again now and then.
STATION_EVERY = 6 * 3600.0
#: Up Next entries sent to the tile.
QUEUE_MAX = 40
#: Queue entries asked for at once: Cider refuses more than 200 (HTTP 400).
QUEUE_LIMIT = 200
ART = 300
#: Seconds to keep looking for Cider after the tile asked to open it.
LAUNCH_WAIT = 60.0
#: How often to look for Cider while it starts.
WAKE_EVERY = 2.0
#: Seconds play_album waits for Cider's queue to hold the album.
QUEUE_WAIT = 5.0
#: Albums kept for play_album, the newest last.
ALBUMS_KEPT = 8
#: Desktop entries that start Cider, by file name: the package, and Flatpaks.
CIDER_ENTRIES = ("cider", "sh.cider.cider", "sh.cider.genten")
#: Exec field codes (desktop entry spec), left out of the command.
FIELD_CODES = {"%f", "%F", "%u", "%U", "%d", "%D", "%n", "%N", "%i", "%c", "%k", "%v", "%m"}


def art(artwork: Any, size: int = ART) -> str:
    """Apple's artwork address at a size: `{w}x{h}` and `{f}` filled in."""
    url = str((artwork or {}).get("url") or "") if isinstance(artwork, dict) else ""
    return url.replace("{w}", str(size)).replace("{h}", str(size)).replace("{f}", "jpg")


def resized(url: str, size: int) -> str:
    """An Apple artwork address that already has a size, at another size."""
    return re.sub(r"/\d+x\d+bb\.", f"/{size}x{size}bb.", url)


def _app_dirs() -> list[Path]:
    """Where desktop entries live. The dashboard's service does not always get
    the session's XDG_DATA_DIRS, so Flatpak's exports are added by hand."""
    home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    roots = [home, *(os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":"),
             str(Path(home) / "flatpak" / "exports" / "share"), "/var/lib/flatpak/exports/share"]
    out: list[Path] = []
    for root in roots:
        folder = Path(root) / "applications"
        if root and folder not in out:
            out.append(folder)
    return out


def _desktop_fields(text: str) -> dict[str, str]:
    """The keys of a desktop file's [Desktop Entry] group, the first of each."""
    fields: dict[str, str] = {}
    group = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            group = line
        elif group == "[Desktop Entry]" and "=" in line:
            key, value = line.split("=", 1)
            fields.setdefault(key.strip(), value.strip())
    return fields


def launch_command(entries: tuple[str, ...], name: str, dirs: list[Path] | None = None) -> list[str] | None:
    """The command of the first desktop entry for an app, by file name or Name,
    without field codes and Flatpak's file-forwarding marks. None: not installed."""
    for folder in dirs if dirs is not None else _app_dirs():
        if not folder.is_dir():
            continue
        for entry in sorted(folder.glob("*.desktop")):
            try:
                fields = _desktop_fields(entry.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            if entry.stem.lower() not in entries and fields.get("Name", "").lower() != name.lower():
                continue
            if fields.get("Hidden", "").lower() == "true":
                continue
            try:
                argv = shlex.split(fields.get("Exec", ""))
            except ValueError:
                continue
            argv = [a for a in argv if a not in FIELD_CODES and not a.startswith("@@")]
            if argv:
                return argv
    return None


def _local(url: str) -> bool:
    """Whether the API address is this computer: only then can the tile open Cider."""
    return re.match(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)", url) is not None


def _reason(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ConnectError):
        return "Cider is not running"
    return type(exc).__name__


@register_module
class CiderModule(Module):
    name = NAME
    default_interval = 10.0
    settings_schema: ClassVar[list[SettingField]] = [
        SettingField(key="url", type="text", label_key=f"settings.mod.{NAME}.url", default=DEFAULT_URL),
        SettingField(key="token", type="text", secret=True, default="",
                     label_key=f"settings.mod.{NAME}.token", help_key=f"settings.mod.{NAME}.token_help"),
        SettingField(key="recent", type="int", default=12, min=0, max=30,
                     label_key=f"settings.mod.{NAME}.recent"),
        SettingField(key="playlists", type="int", default=60, min=0, max=200,
                     label_key=f"settings.mod.{NAME}.playlists"),
    ]

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.url = str(config.get("url") or DEFAULT_URL).strip().rstrip("/")
        self.token = str(config.get("token") or "").strip()
        self.recent_len = max(0, min(30, int(config.get("recent", 12) or 0)))
        self.playlists_len = max(0, min(200, int(config.get("playlists", 60) or 0)))
        self.client: httpx.AsyncClient | None = None
        #: Tests hand in a fake transport here.
        self.transport: httpx.AsyncBaseTransport | None = None

        self.error = ""
        self.auth_failed = False
        #: Cider is not running here: nothing answers on its port.
        self.closed = False
        #: How to start Cider here, None when it is not installed or the API is elsewhere.
        self.launch_argv: list[str] | None = (
            launch_command(CIDER_ENTRIES, "Cider") if _local(self.url) else None)
        #: Until when a launch is being waited for (epoch seconds).
        self.launching_until = 0.0
        #: Albums the tile opened, by id, for play_album.
        self.albums: dict[str, dict[str, Any]] = {}
        self.song: dict[str, Any] | None = None
        self.playing = False
        self.state = "stopped"
        self.position = 0.0
        self.position_at = 0.0          # epoch seconds when `position` was true
        self.duration = 0.0
        self.shuffle = False
        self.repeat = "none"
        self.volume = 1.0
        self.rating = 0
        self.in_library = False
        self.queue: list[dict[str, Any]] = []
        self.queue_position = 0
        self.playlists: list[dict[str, Any]] = []
        self.playlists_at = 0.0
        self.recent: list[dict[str, Any]] = []
        self.recent_at = 0.0
        #: The listener's own station ("Sam Rivera's Station"), for quick play.
        self.station: dict[str, Any] | None = None
        self.station_at = 0.0
        self.lyrics: dict[str, Any] | None = None
        self.last: dict[str, Any] | None = None

        self._socket_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._emit_task: asyncio.Task | None = None
        self._song_lock = asyncio.Lock()
        self._closing = False

    # ------------------------------------------------------------- lifecycle

    async def setup(self) -> None:
        if not self.token:
            return
        self.client = httpx.AsyncClient(base_url=self.url, timeout=TIMEOUT,
                                        headers={"apptoken": self.token}, transport=self.transport)
        if self.transport is None:
            self._socket_task = asyncio.create_task(self._listen(), name="cider-socket")

    async def teardown(self) -> None:
        self._closing = True
        for task in [self._socket_task, self._emit_task, *self._tasks]:
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _changed(self) -> None:
        """Send a frame soon; changes close together go out once."""
        if self._closing or (self._emit_task is not None and not self._emit_task.done()):
            return

        async def later() -> None:
            await asyncio.sleep(0.1)
            self.last = self.payload()
            await self.emit(self.last)

        self._emit_task = asyncio.create_task(later())

    # ------------------------------------------------------------- REST

    async def _get(self, path: str, **kwargs: Any) -> Any:
        assert self.client is not None
        response = await self.client.get(path, **kwargs)
        if response.status_code == 403:
            self.auth_failed = True
        response.raise_for_status()
        self.auth_failed = False
        return response.json()

    async def _send(self, method: str, path: str, body: dict[str, Any] | None = None) -> httpx.Response:
        assert self.client is not None
        response = await self.client.request(method, path, json=body if body is not None else {})
        response.raise_for_status()
        return response

    async def _data(self, path: str, **kwargs: Any) -> dict[str, Any]:
        body = await self._get(path, **kwargs)
        return (body or {}).get("data") or {}

    # ------------------------------------------------------------- reading

    async def poll(self) -> dict[str, Any]:
        if not self.token:
            return {"available": False, "reason": "not_configured"}
        try:
            await self._refresh_state()
            if self.song is None and self.state != "stopped":
                await self._refresh_song()
            now = time.time()
            if now - self.playlists_at >= PLAYLISTS_EVERY:
                await self._refresh_playlists()
            if now - self.recent_at >= RECENT_EVERY:
                await self._refresh_recent()
            if now - self.station_at >= STATION_EVERY:
                await self._refresh_station()
            self.error = ""
            self.closed = False
        except (httpx.HTTPError, ValueError) as exc:
            self.error = _reason(exc)
            self.closed = isinstance(exc, httpx.ConnectError)
            if self.closed:
                # Cider was quit: the last song is gone with it.
                self.song, self.queue, self.lyrics, self.playing = None, [], None, False
            logger.debug(f"cider: {self.error}")
        self.last = self.payload()
        return self.last

    async def _refresh_state(self) -> None:
        state, clock, shuffle, repeat, volume = await asyncio.gather(
            self._data("/api/v2/playback/state"), self._data("/api/v2/playback/time"),
            self._data("/api/v2/playback/shuffle"), self._data("/api/v2/playback/repeat"),
            self._data("/api/v2/audio/volume"))
        self.state = str(state.get("state") or "stopped")
        self.playing = self.state == "playing"
        self._set_position(float(clock.get("currentTime") or 0), float(clock.get("duration") or 0))
        self.shuffle = bool(shuffle.get("enabled"))
        self.repeat = str(repeat.get("mode") or "none")
        self.volume = float(volume.get("volume") if volume.get("volume") is not None else 1)
        if self.song is not None:
            status = await self._data("/api/v2/library/now-playing/status")
            self.rating = int(status.get("rating") or 0)
            self.in_library = bool(status.get("inLibrary"))

    def _set_position(self, position: float, duration: float | None = None) -> None:
        self.position = max(0.0, position)
        self.position_at = time.time()
        if duration:
            self.duration = duration

    async def _refresh_song(self) -> None:
        """The song, its rating, Up Next and its lyrics; one refresh at a time."""
        async with self._song_lock:
            now = await self._data("/api/v2/playback/now-playing")
            if not now:
                self.song, self.lyrics = None, None
                return
            colours = now.get("artwork") or {}
            params = now.get("playParams") or {}
            song_id = str(params.get("id") or "")
            # A library song ("i.…") has its catalog id beside it, if Apple has one.
            catalog = str(params.get("catalogId") or "")
            if not catalog and not song_id.startswith("i.") and not params.get("isLibrary"):
                catalog = song_id
            album = re.search(r"/album/[^/?]+/(\d+)", str(now.get("url") or ""))
            changed = self.song is None or self.song.get("id") != song_id
            self.song = {
                "id": song_id,
                "catalog_id": catalog if catalog.isdigit() else "",
                "album_id": album.group(1) if album else "",
                "name": str(now.get("name") or ""),
                "artist": str(now.get("artistName") or ""),
                "album": str(now.get("albumName") or ""),
                "artwork": art(colours, 600),
                "bg": f"#{colours['bgColor']}" if colours.get("bgColor") else "",
                "has_lyrics": bool(now.get("hasLyrics")),
                "synced": bool(now.get("hasTimeSyncedLyrics")),
            }
            self.duration = float(now.get("durationInMillis") or 0) / 1000 or self.duration
            status = await self._data("/api/v2/library/now-playing/status")
            self.rating = int(status.get("rating") or 0)
            self.in_library = bool(status.get("inLibrary"))
            await self._refresh_queue()
            if changed:
                self.lyrics = None
                if self.song["has_lyrics"] and song_id:
                    await self._refresh_lyrics(song_id)

    async def _refresh_queue(self) -> None:
        data = await self._data("/api/v2/queue", params={"limit": QUEUE_LIMIT})
        self.queue_position = int(data.get("position") or 0)
        items = []
        for index, item in enumerate(data.get("items") or []):
            if index <= self.queue_position or not isinstance(item, dict):
                continue
            attrs = (item.get("track") or {}).get("attributes") or {}
            items.append({"index": index, "name": str(attrs.get("name") or ""),
                          "artist": str(attrs.get("artistName") or ""), "artwork": art(attrs.get("artwork"), 120)})
            if len(items) >= QUEUE_MAX:
                break
        self.queue = items

    async def _refresh_lyrics(self, song_id: str) -> None:
        try:
            assert self.client is not None
            response = await self.client.get(f"/api/v2/lyrics/{song_id}", timeout=5)
            response.raise_for_status()
            data = (response.json() or {}).get("data") or {}
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug(f"cider: no lyrics for {song_id}: {_reason(exc)}")
            return
        lines = [{"start": round(float(line.get("start") or 0), 2), "end": round(float(line.get("end") or 0), 2),
                  "text": str(line.get("text") or "")}
                 for line in data.get("lines") or [] if isinstance(line, dict) and not line.get("empty")]
        if self.song and self.song.get("id") == song_id:
            self.lyrics = {"song": song_id, "synced": any(line["end"] > 0 for line in lines), "lines": lines}

    async def _refresh_playlists(self) -> None:
        self.playlists_at = time.time()
        if not self.playlists_len:
            self.playlists = []
            return
        data = await self._data("/api/v2/library/playlists", params={"limit": self.playlists_len})
        playlists = [{"id": str(p.get("id")), "type": "library-playlists", "name": str(p.get("name") or ""),
                      "artwork": art(p.get("artwork"), ART), "mosaic": []}
                     for p in data.get("items") or [] if isinstance(p, dict) and p.get("id")]
        # A playlist without a cover of its own: Apple Music draws one from
        # the covers inside, and so does the tile, two by two.
        gate = asyncio.Semaphore(4)

        async def mosaic(playlist: dict[str, Any]) -> None:
            async with gate:
                with contextlib.suppress(httpx.HTTPError, ValueError):
                    songs = await self._data(f"/api/v2/library/playlists/{playlist['id']}/songs",
                                             params={"limit": 12})
                    covers: list[str] = []
                    for song in songs.get("items") or []:
                        url = resized(art((song or {}).get("artwork"), 150), 150)
                        if url and url not in covers:
                            covers.append(url)
                        if len(covers) == 4:
                            break
                    playlist["mosaic"] = covers

        await asyncio.gather(*(mosaic(p) for p in playlists if not p["artwork"]))
        self.playlists = playlists

    async def _amapi(self, path: str) -> list[dict[str, Any]]:
        """An Apple Music API request through Cider's sign-in; the `data` list."""
        assert self.client is not None
        response = await self.client.post("/api/v1/amapi/run-v3", json={"path": path}, timeout=10)
        response.raise_for_status()
        outer = (response.json() or {}).get("data") or {}
        rows = outer.get("data") if isinstance(outer, dict) else outer
        return [r for r in rows or [] if isinstance(r, dict)]

    async def _refresh_station(self) -> None:
        """The listener's personal station, which lives in their storefront's catalog."""
        self.station_at = time.time()
        storefronts = await self._amapi("/v1/me/storefront")
        storefront = str(storefronts[0].get("id") or "us") if storefronts else "us"
        stations = await self._amapi(f"/v1/catalog/{storefront}/stations?filter[identity]=personal")
        if stations and stations[0].get("id"):
            attrs = stations[0].get("attributes") or {}
            self.station = {"id": str(stations[0]["id"]), "type": "stations",
                            "name": str(attrs.get("name") or ""), "artwork": art(attrs.get("artwork"), ART)}

    async def _refresh_recent(self) -> None:
        self.recent_at = time.time()
        if not self.recent_len:
            self.recent = []
            return
        assert self.client is not None
        response = await self.client.post("/api/v1/amapi/run-v3", json={
            "path": f"/v1/me/recent/played?limit={min(self.recent_len, 30)}"}, timeout=10)
        response.raise_for_status()
        outer = (response.json() or {}).get("data") or {}
        rows = outer.get("data") if isinstance(outer, dict) else outer
        recent = []
        for row in rows or []:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            attrs = row.get("attributes") or {}
            recent.append({"id": str(row["id"]), "type": str(row.get("type") or "albums"),
                           "name": str(attrs.get("name") or ""),
                           "artist": str(attrs.get("artistName") or attrs.get("curatorName") or ""),
                           "artwork": art(attrs.get("artwork"), ART)})
        self.recent = recent

    # ------------------------------------------------------------- live events

    async def _listen(self) -> None:
        """Cider's Socket.IO emitter, spoken by hand: Engine.IO 4 over a WebSocket."""
        socket_url = self.url.replace("http://", "ws://").replace("https://", "wss://")
        delay = 2.0
        while not self._closing:
            try:
                async with connect(f"{socket_url}/socket.io/?EIO=4&transport=websocket",
                                   max_size=None, open_timeout=5) as ws:
                    await ws.recv()                  # "0{...}": the session is open
                    await ws.send("40")              # join the default namespace
                    delay = 2.0
                    self._spawn(self._song_changed())
                    async for message in ws:
                        if message == "2":           # ping
                            await ws.send("3")
                        elif isinstance(message, str) and message.startswith("42"):
                            self._event(message[2:])
            except asyncio.CancelledError:
                raise
            except (OSError, WebSocketException, asyncio.TimeoutError) as exc:
                logger.debug(f"cider: event socket: {type(exc).__name__}")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)

    def _event(self, raw: str) -> None:
        try:
            name, body = json.loads(raw)[:2]
        except (ValueError, TypeError):
            return
        if name != "API:Playback" or not isinstance(body, dict):
            return
        kind, data = body.get("type"), body.get("data") or {}
        if kind == "playbackStatus.playbackTimeDidChange" and isinstance(data, dict):
            playing = bool(data.get("isPlaying"))
            reported = float(data.get("currentPlaybackTime") or 0)
            predicted = self.predicted()
            self.duration = float(data.get("currentPlaybackDuration") or self.duration or 0)
            if playing != self.playing or abs(reported - predicted) > DRIFT:
                self.playing = playing
                self.state = "playing" if playing else "paused"
                self._set_position(reported)
                self._changed()
            else:
                self._set_position(reported)
        elif kind == "playbackStatus.nowPlayingItemDidChange":
            self._spawn(self._song_changed())
        elif kind == "playbackStatus.playbackStateDidChange" and isinstance(data, dict):
            state = str(data.get("state") or "")
            if state:
                self.state = state
                self.playing = state == "playing"
                self._changed()

    async def _song_changed(self) -> None:
        try:
            await self._refresh_song()
            # Apple's Recently played catches up a moment after a song starts.
            await asyncio.sleep(8)
            await self._refresh_recent()
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug(f"cider: song refresh: {_reason(exc)}")
        self._changed()

    def predicted(self) -> float:
        if not self.playing:
            return self.position
        return min(self.duration or 1e9, self.position + time.time() - self.position_at)

    # ------------------------------------------------------------- the frame

    def payload(self) -> dict[str, Any]:
        if not self.token:
            return {"available": False, "reason": "not_configured"}
        if self.auth_failed:
            return {"available": False, "reason": "auth"}
        if self.closed or (self.error and self.song is None and not self.playlists):
            return {"available": False, "reason": "error", "error": self.error,
                    "closed": self.closed, "can_launch": self.launch_argv is not None,
                    "launching": time.time() < self.launching_until}
        return {
            "available": True,
            "stale": bool(self.error),
            "error": self.error,
            "song": self.song,
            "state": self.state,
            "playing": self.playing,
            "position": round(self.position, 2),
            "position_at": round(self.position_at, 3),
            "duration": round(self.duration, 2),
            "shuffle": self.shuffle,
            "repeat": self.repeat,
            "volume": round(self.volume, 3),
            "rating": self.rating,
            "in_library": self.in_library,
            "queue": self.queue,
            "playlists": self.playlists,
            "recent": self.recent,
            "station": self.station,
            "lyrics": self.lyrics,
        }

    # ------------------------------------------------------------- commands

    async def command(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        simple = {"toggle": "/api/v2/playback/toggle", "next": "/api/v2/playback/next",
                  "previous": "/api/v2/playback/previous", "shuffle": "/api/v2/playback/shuffle/toggle",
                  "repeat": "/api/v2/playback/repeat/toggle", "add": "/api/v2/library/now-playing/add"}
        known = {*simple, "seek", "volume", "love", "dislike", "jump", "play", "launch", "album", "play_album"}
        if action not in known:
            raise NotImplementedError
        if self.client is None:
            return {"ok": False, "error": "Cider is not set up"}
        if action == "launch":
            return await self._launch()
        if action in ("album", "play_album"):
            try:
                return await (self._album() if action == "album" else self._play_album(args))
            except (httpx.HTTPError, ValueError) as exc:
                return {"ok": False, "error": _reason(exc)}
        try:
            if action in simple:
                await self._send("POST", simple[action])
            elif action == "seek":
                position = args.get("position")
                if isinstance(position, bool) or not isinstance(position, (int, float)) or position < 0:
                    return {"ok": False, "error": "position must be a number of seconds"}
                position = min(float(position), self.duration or float(position))
                await self._send("POST", "/api/v2/playback/seek", {"position": position})
                self._set_position(position)
            elif action == "volume":
                volume = args.get("volume")
                if isinstance(volume, bool) or not isinstance(volume, (int, float)):
                    return {"ok": False, "error": "volume must be a number"}
                self.volume = max(0.0, min(1.0, float(volume)))
                await self._send("PATCH", "/api/v2/audio/volume", {"volume": self.volume})
            elif action in ("love", "dislike"):
                wanted = 1 if action == "love" else -1
                # A second tap takes the rating back.
                rating = 0 if self.rating == wanted else wanted
                await self._send("PUT", "/api/v2/library/now-playing/rating", {"rating": rating})
                self.rating = rating
            elif action == "jump":
                index = args.get("index")
                if not isinstance(index, int) or isinstance(index, bool) or \
                        index not in {item["index"] for item in self.queue}:
                    return {"ok": False, "error": "not in Up Next"}
                await self._send("POST", "/api/v2/queue/jump", {"index": index})
            elif action == "play":
                kind, ident = str(args.get("type") or ""), str(args.get("id") or "")
                offered = {(i["type"], i["id"]) for i in self.playlists + self.recent + [self.station or {}] if i}
                if (kind, ident) not in offered:
                    return {"ok": False, "error": "not on the tile"}
                collection: dict[str, Any] = {"type": kind, "id": ident}
                if args.get("shuffle") is True:
                    collection["shuffle"] = True
                try:
                    await self._send("POST", "/api/v2/playback/play-collection", collection)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in (400, 422):
                        raise
                    # Stations and the like are not collections: play them as an item.
                    await self._send("POST", "/api/v2/playback/play-item", {"type": kind, "id": ident})
        except httpx.HTTPError as exc:
            return {"ok": False, "error": _reason(exc)}
        if action in ("add",):
            self.in_library = True
        if action in ("shuffle", "repeat", "toggle", "add"):
            with contextlib.suppress(httpx.HTTPError, ValueError):
                await self._refresh_state()
        if action in ("jump", "play", "next", "previous"):
            self._spawn(self._song_changed())
        self._changed()
        return {"ok": True}

    # ------------------------------------------------------------- opening Cider

    async def _launch(self) -> dict[str, Any]:
        if self.launch_argv is None:
            return {"ok": False, "error": "Cider is not installed on this computer"}
        if time.time() < self.launching_until:
            return {"ok": True}
        try:
            host.detach(self.launch_argv)
        except OSError as exc:
            return {"ok": False, "error": f"Cider did not start: {exc}"}
        logger.info(f"cider: starting {self.launch_argv[0]}")
        self.launching_until = time.time() + LAUNCH_WAIT
        self._spawn(self._wake())
        self._changed()
        return {"ok": True}

    async def _wake(self) -> None:
        """Look for Cider every two seconds after a launch, rather than waiting
        for the next poll and the event socket's back-off."""
        while time.time() < self.launching_until and not self._closing:
            await asyncio.sleep(WAKE_EVERY)
            try:
                await self._refresh_state()
            except (httpx.HTTPError, ValueError):
                continue
            self.error, self.closed, self.launching_until = "", False, 0.0
            if self._socket_task is not None:
                self._socket_task.cancel()
                self._socket_task = asyncio.create_task(self._listen(), name="cider-socket")
            with contextlib.suppress(httpx.HTTPError, ValueError):
                await self._refresh_song()
            self._changed()
            return
        self._changed()

    # ------------------------------------------------------------- the album

    async def _album_id(self) -> str:
        """The playing song's album in Apple's catalog, or "" for a song only in the library."""
        song = self.song or {}
        if song.get("album_id") or not song.get("catalog_id"):
            return str(song.get("album_id") or "")
        apple = await self._data(f"/api/v2/amapi/catalog/songs/{song['catalog_id']}", params={"include": "albums"})
        for item in apple.get("data") or []:
            for album in ((item.get("relationships") or {}).get("albums") or {}).get("data") or []:
                if str(album.get("id") or "").isdigit():
                    song["album_id"] = str(album["id"])
                    return song["album_id"]
        return ""

    async def _album(self) -> dict[str, Any]:
        """The playing song's album and its tracks, for the tile's album view."""
        if self.song is None:
            return {"ok": False, "error": "nothing is playing"}
        album_id = await self._album_id()
        if not album_id:
            return {"ok": False, "error": "this song's album is not in Apple Music's catalog"}
        if album_id not in self.albums:
            apple = await self._data(f"/api/v2/amapi/catalog/albums/{album_id}", params={"include": "tracks"})
            items = apple.get("data") or []
            if not items:
                return {"ok": False, "error": "Apple Music has no such album"}
            attrs = items[0].get("attributes") or {}
            tracks = []
            for track in ((items[0].get("relationships") or {}).get("tracks") or {}).get("data") or []:
                t = track.get("attributes") or {}
                if not track.get("id"):
                    continue
                tracks.append({
                    "id": str(track["id"]),
                    "name": str(t.get("name") or ""),
                    "artist": str(t.get("artistName") or ""),
                    "number": int(t.get("trackNumber") or 0),
                    "disc": int(t.get("discNumber") or 1),
                    "duration": round(float(t.get("durationInMillis") or 0) / 1000),
                    # Without playParams Apple will not play it here (not released, region).
                    "playable": bool(t.get("playParams")),
                })
            self.albums[album_id] = {
                "id": album_id,
                "name": str(attrs.get("name") or ""),
                "artist": str(attrs.get("artistName") or ""),
                "year": str(attrs.get("releaseDate") or "")[:4],
                "artwork": art(attrs.get("artwork"), ART),
                "discs": max([t["disc"] for t in tracks] or [1]),
                "tracks": tracks,
            }
            while len(self.albums) > ALBUMS_KEPT:
                self.albums.pop(next(iter(self.albums)))
        return {"ok": True, "album": self.albums[album_id]}

    async def _queue_ids(self) -> tuple[list[str], int]:
        """The ids in Cider's queue, and where in it the playing song is."""
        data = await self._data("/api/v2/queue", params={"limit": QUEUE_LIMIT})
        ids = [str(((item or {}).get("track") or {}).get("id") or "") for item in data.get("items") or []]
        return ids, int(data.get("position") or 0)

    async def _play_album(self, args: dict[str, Any]) -> dict[str, Any]:
        """Play an opened album from one of its tracks.

        When the queue is that album already (it is playing), this only jumps.
        Otherwise the album is played from the top, and once Cider's queue
        holds it, playback jumps to the track: Cider's API has no way to start
        an album further in.
        """
        album = self.albums.get(str(args.get("album") or ""))
        track = str(args.get("track") or "")
        if album is None:
            return {"ok": False, "error": "that album is not open"}
        playable = [t["id"] for t in album["tracks"] if t["playable"]]
        if track not in playable:
            return {"ok": False, "error": "not a playable track of this album"}
        ids, position = await self._queue_ids()
        if ids[:len(playable)] != playable:
            await self._send("POST", "/api/v2/playback/play-collection", {"type": "albums", "id": album["id"]})
            deadline = time.monotonic() + QUEUE_WAIT
            while True:
                await asyncio.sleep(0.25)
                ids, position = await self._queue_ids()
                if ids[:len(playable)] == playable:
                    break
                if time.monotonic() > deadline:
                    logger.debug("cider: the album's queue did not arrive; it plays from the top")
                    self._spawn(self._song_changed())
                    return {"ok": True}
        index = ids.index(track)
        if index != position:
            await self._send("POST", "/api/v2/queue/jump", {"index": index})
        self._spawn(self._song_changed())
        return {"ok": True}
