"""The Cider module against a fake Cider API (httpx.MockTransport).

    PYTHONPATH=~/.local/share/edge-dashboard/app \\
        ~/.local/share/edge-dashboard/app/.venv/bin/python tests/test_cider.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import time
import types
from pathlib import Path
from typing import Any

import httpx

PLUGIN = Path(__file__).resolve().parent.parent / "cider"
TOKEN = "cider-token"


def load() -> types.ModuleType:
    if "edge_plugins" not in sys.modules:
        namespace = types.ModuleType("edge_plugins")
        namespace.__path__ = []
        sys.modules["edge_plugins"] = namespace
    spec = importlib.util.spec_from_file_location(
        "edge_plugins.cider", PLUGIN / "module.py", submodule_search_locations=[str(PLUGIN)])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def track(name: str, artist: str) -> dict[str, Any]:
    return {"track": {"id": name, "type": "songs", "attributes": {
        "name": name, "artistName": artist, "artwork": {"url": "https://img/{w}x{h}bb.{f}"}}},
        "source": "user", "containerContext": {}}


class FakeCider:
    def __init__(self) -> None:
        self.state = "playing"
        self.shuffle = False
        self.repeat = "none"
        self.volume = 0.8
        self.rating = 0
        self.in_library = False
        self.has_lyrics = True
        self.calls: list[tuple[str, str, Any]] = []
        self.refuse_collection = False
        self.lyrics_asked = 0
        self.queue = [track("Before", "A"), track("Hell", "Mura Masa"), track("Next One", "B"), track("After That", "C")]
        self.queue_position = 1
        #: How many queue reads still show the old queue after play-collection.
        self.queue_lag = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("apptoken") != TOKEN:
            return httpx.Response(403, json={"error": "UNAUTHORIZED_APP_TOKEN"})
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else None
        if method != "GET":
            self.calls.append((method, path, body))
        if path == "/api/v2/queue":
            # As Cider 4.0.17 validates it: 1 to 200, else 400 INVALID_REQUEST.
            limit = int(request.url.params.get("limit", 50))
            if not 1 <= limit <= 200:
                return httpx.Response(400, json={"error": "INVALID_REQUEST"})
        ok = httpx.Response(200, json={"data": {}})
        if method == "GET":
            data = {
                "/api/v2/playback/state": {"state": self.state},
                "/api/v2/playback/time": {"currentTime": 61.5, "duration": 200.0, "remaining": 138.5},
                "/api/v2/playback/shuffle": {"enabled": self.shuffle},
                "/api/v2/playback/repeat": {"mode": self.repeat},
                "/api/v2/audio/volume": {"volume": self.volume},
                "/api/v2/library/now-playing/status": {"inLibrary": self.in_library, "rating": self.rating},
                "/api/v2/playback/now-playing": {
                    "name": "Hell", "artistName": "Mura Masa", "albumName": "Soundtrack To A Death",
                    "artwork": {"url": "https://img/600x600bb.png", "bgColor": "f7f7f7"},
                    "durationInMillis": 200000, "hasLyrics": self.has_lyrics, "hasTimeSyncedLyrics": True,
                    "playParams": {"id": "1391147457", "kind": "song"}},
                "/api/v2/queue": {"position": self.queue_position, "items": self.queue}
                if not self.queue_lag else {"position": 1, "items": [track("Old", "X")]},
                "/api/v2/library/playlists": {"items": [
                    {"id": "p.abc", "name": "Adventurin Tunes", "artwork": {"url": "https://img/gen/{w}x{h}AM.jpg"}},
                    {"id": "p.bare", "name": "Bangers", "artwork": {"url": ""}}]},
                "/api/v2/library/playlists/p.bare/songs": {"items": [
                    {"name": f"s{i}", "artwork": {"url": f"https://img/al{i % 5}/600x600bb.png"}} for i in range(12)]},
            }.get(path)
            if path == "/api/v2/queue" and self.queue_lag:
                self.queue_lag -= 1
            if path == "/api/v2/amapi/catalog/songs/1391147457":
                assert request.url.params.get("include") == "albums"
                data = {"data": [{"id": "1391147457", "type": "songs", "relationships": {
                    "albums": {"data": [{"id": "1391147440", "type": "albums"}]}}}]}
            if path == "/api/v2/amapi/catalog/albums/1391147440":
                assert request.url.params.get("include") == "tracks"
                song = lambda i, name, n, play=True: {"id": i, "type": "songs", "attributes": {
                    "name": name, "artistName": "Mura Masa", "trackNumber": n, "discNumber": 1,
                    "durationInMillis": 180500, **({"playParams": {"id": i, "kind": "song"}} if play else {})}}
                data = {"data": [{"id": "1391147440", "type": "albums", "attributes": {
                    "name": "Soundtrack To A Death", "artistName": "Mura Masa", "releaseDate": "2014-04-07",
                    "artwork": {"url": "https://img/al/{w}x{h}bb.{f}"}},
                    "relationships": {"tracks": {"data": [
                        song("s1", "Prelude", 1), song("1391147457", "Hell", 2),
                        song("s3", "Not Here", 3, play=False), song("s4", "Coda", 4)]}}}]}
            if path.startswith("/api/v2/lyrics/"):
                self.lyrics_asked += 1
                data = {"lines": [{"start": 0, "end": 21.3, "text": "", "empty": True},
                                  {"start": 21.3, "end": 24.2, "text": "Flying high", "empty": False},
                                  {"start": 24.2, "end": 26.7, "text": "Your force", "empty": False}]}
            return httpx.Response(200, json={"data": data}) if data is not None else httpx.Response(404)
        if path == "/api/v1/amapi/run-v3" and body["path"] == "/v1/me/storefront":
            return httpx.Response(200, json={"data": {"data": [{"id": "us", "type": "storefronts"}]}})
        if path == "/api/v1/amapi/run-v3" and body["path"].startswith("/v1/catalog/us/stations"):
            assert "filter[identity]=personal" in body["path"]
            return httpx.Response(200, json={"data": {"data": [{"id": "ra.u-abc", "type": "stations",
                "attributes": {"name": "Sam Rivera’s Station", "artwork": {"url": "https://img/me/{w}x{h}.jpg"}}}]}})
        if path == "/api/v1/amapi/run-v3":
            return httpx.Response(200, json={"data": {"data": [
                {"id": "1391147440", "type": "albums", "attributes": {"name": "Soundtrack To A Death",
                 "artistName": "Mura Masa", "artwork": {"url": "https://img/{w}x{h}.jpg"}}},
                {"id": "ra.123", "type": "stations", "attributes": {"name": "Chill Radio",
                 "artwork": {"url": "https://img/st/{w}x{h}.jpg"}}}]}})
        if path == "/api/v2/playback/play-collection" and self.refuse_collection:
            return httpx.Response(422, json={"error": "NO_PLAYABLE_TRACKS"})
        if path == "/api/v2/playback/play-collection" and body.get("type") == "albums":
            self.queue = [{"track": {"id": i, "type": "songs", "attributes": {"name": i}}}
                          for i in ("s1", "1391147457", "s4")]
            self.queue_position = 0
        if path == "/api/v2/queue/jump":
            self.queue_position = body["index"]
        if path == "/api/v2/playback/shuffle/toggle":
            self.shuffle = not self.shuffle
        if path == "/api/v2/playback/repeat/toggle":
            self.repeat = {"none": "all", "all": "one", "one": "none"}[self.repeat]
        if path == "/api/v2/playback/toggle":
            self.state = "paused" if self.state == "playing" else "playing"
        if path == "/api/v2/library/now-playing/rating":
            self.rating = body["rating"]
        if path == "/api/v2/library/now-playing/add":
            self.in_library = True
        return ok


async def main() -> None:
    plugin = load()
    fake = FakeCider()

    async def make(token: str = TOKEN) -> Any:
        mod = plugin.CiderModule({"token": token})
        mod.transport = httpx.MockTransport(fake.handler)
        await mod.setup()
        return mod

    assert (await plugin.CiderModule({}).poll())["reason"] == "not_configured"
    bad = await make("wrong")
    assert (await bad.poll())["reason"] == "auth"
    await bad.teardown()
    print("ok  cider: no token, wrong token")

    mod = await make()
    emitted: list[dict] = []

    async def emitter(name: str, data: dict) -> None:
        emitted.append(data)

    mod.bind(emitter)
    frame = await mod.poll()
    assert frame["available"] and frame["playing"] and frame["state"] == "playing"
    assert frame["song"]["name"] == "Hell" and frame["song"]["artist"] == "Mura Masa"
    assert frame["song"]["artwork"] == "https://img/600x600bb.png" and frame["song"]["bg"] == "#f7f7f7"
    assert frame["position"] == 61.5 and frame["duration"] == 200.0 and frame["volume"] == 0.8
    assert abs(frame["position_at"] - time.time()) < 2
    assert [q["name"] for q in frame["queue"]] == ["Next One", "After That"], "Up Next starts after the current song"
    assert frame["queue"][0]["index"] == 2 and frame["queue"][0]["artwork"] == "https://img/120x120bb.jpg"
    assert frame["lyrics"]["synced"] and [l["text"] for l in frame["lyrics"]["lines"]] == ["Flying high", "Your force"]
    assert frame["playlists"][0] == {"id": "p.abc", "type": "library-playlists", "name": "Adventurin Tunes",
                                     "artwork": "https://img/gen/300x300AM.jpg", "mosaic": []}
    assert frame["playlists"][1]["artwork"] == "" and frame["playlists"][1]["mosaic"] == [
        f"https://img/al{i}/150x150bb.png" for i in range(4)], "four distinct covers, small"
    assert [(r["type"], r["name"]) for r in frame["recent"]] == [("albums", "Soundtrack To A Death"), ("stations", "Chill Radio")]
    assert frame["station"] == {"id": "ra.u-abc", "type": "stations", "name": "Sam Rivera’s Station",
                                "artwork": "https://img/me/300x300.jpg"}, frame["station"]
    assert TOKEN not in json.dumps(frame)
    print("ok  cider: state, song, Up Next, lyrics, playlists, recently played, personal station")

    # Lyrics only for a song that has them, and once per song.
    asked = fake.lyrics_asked
    await mod._refresh_song()
    assert fake.lyrics_asked == asked, "the same song: lyrics kept"
    print("ok  cider: lyrics fetched once per song")

    # Commands.
    fake.calls.clear()
    assert await mod.command("seek", {"position": 90}) == {"ok": True}
    assert fake.calls[-1] == ("POST", "/api/v2/playback/seek", {"position": 90.0})
    assert await mod.command("seek", {"position": 999}) == {"ok": True}
    assert fake.calls[-1][2] == {"position": 200.0}, "clamped to the song"
    for bad_seek in ({"position": -1}, {"position": "x"}, {"position": True}, {}):
        assert (await mod.command("seek", bad_seek))["ok"] is False
    assert await mod.command("volume", {"volume": 1.7}) == {"ok": True}
    assert fake.calls[-1] == ("PATCH", "/api/v2/audio/volume", {"volume": 1.0})
    assert await mod.command("love", {}) == {"ok": True} and fake.rating == 1
    assert await mod.command("love", {}) == {"ok": True} and fake.rating == 0, "a second tap takes it back"
    assert await mod.command("dislike", {}) == {"ok": True} and fake.rating == -1
    assert await mod.command("shuffle", {}) == {"ok": True} and mod.shuffle is True
    assert await mod.command("repeat", {}) == {"ok": True} and mod.repeat == "all"
    assert await mod.command("add", {}) == {"ok": True} and mod.in_library is True
    assert await mod.command("jump", {"index": 3}) == {"ok": True}
    assert fake.calls[-1] == ("POST", "/api/v2/queue/jump", {"index": 3})
    calls = len(fake.calls)
    for bad_jump in ({"index": 0}, {"index": 1}, {"index": 99}, {"index": "2"}, {"index": True}):
        assert (await mod.command("jump", bad_jump))["ok"] is False, bad_jump
    assert len(fake.calls) == calls, "Up Next indexes only"
    assert await mod.command("play", {"type": "library-playlists", "id": "p.abc"}) == {"ok": True}
    assert fake.calls[-1] == ("POST", "/api/v2/playback/play-collection", {"type": "library-playlists", "id": "p.abc"})
    fake.refuse_collection = True
    assert await mod.command("play", {"type": "stations", "id": "ra.123"}) == {"ok": True}
    assert fake.calls[-2][1] == "/api/v2/playback/play-collection"
    assert fake.calls[-1] == ("POST", "/api/v2/playback/play-item", {"type": "stations", "id": "ra.123"}), "station falls back"
    assert (await mod.command("play", {"type": "albums", "id": "somewhere-else"}))["ok"] is False
    fake.refuse_collection = False
    assert await mod.command("play", {"type": "library-playlists", "id": "p.abc", "shuffle": True}) == {"ok": True}
    assert fake.calls[-1] == ("POST", "/api/v2/playback/play-collection",
                              {"type": "library-playlists", "id": "p.abc", "shuffle": True}), "quick play shuffles"
    assert await mod.command("play", {"type": "stations", "id": "ra.u-abc"}) == {"ok": True}
    assert fake.calls[-1] == ("POST", "/api/v2/playback/play-collection", {"type": "stations", "id": "ra.u-abc"})
    assert await mod.command("play", {"type": "library-playlists", "id": "p.abc", "shuffle": "yes"}) == {"ok": True}
    assert "shuffle" not in fake.calls[-1][2], "only a real true shuffles"
    try:
        await mod.command("delete_library", {})
        raise AssertionError("unknown command must raise")
    except NotImplementedError:
        pass
    print("ok  cider: seek, volume, rating, shuffle, repeat, add, jump, play with fallback; bad input refused")

    # Live events: ticks that agree send nothing; a jump or a pause does.
    for task in list(mod._tasks):
        task.cancel()
    await asyncio.sleep(0.15)
    emitted.clear()
    mod.playing, mod.position, mod.position_at, mod.duration = True, 50.0, time.time(), 200.0
    tick = lambda t, playing=True: '["API:Playback",' + json.dumps({"type": "playbackStatus.playbackTimeDidChange",
        "data": {"currentPlaybackTime": t, "currentPlaybackDuration": 200.0, "isPlaying": playing}}) + "]"
    mod._event(tick(50.3))
    await asyncio.sleep(0.2)
    assert emitted == [], "on time: nothing to send"
    mod._event(tick(120.0))
    await asyncio.sleep(0.2)
    assert len(emitted) == 1 and emitted[-1]["position"] == 120.0, "a seek elsewhere corrects the clock"
    mod._event(tick(120.4, playing=False))
    await asyncio.sleep(0.2)
    assert len(emitted) == 2 and emitted[-1]["playing"] is False and emitted[-1]["state"] == "paused"
    mod._event('["message","Hello from server"]')
    mod._event("not json")
    print("ok  cider: live events correct the clock only when it drifts")

    # The album of the playing song, and playing it from a track.
    plugin.QUEUE_WAIT = 2.0
    mod.song = None
    await mod._refresh_song()
    assert mod.song["catalog_id"] == "1391147457" and mod.song["album_id"] == ""
    answer = await mod.command("album", {})
    assert answer["ok"] and mod.song["album_id"] == "1391147440", answer
    album = answer["album"]
    assert (album["name"], album["artist"], album["year"]) == ("Soundtrack To A Death", "Mura Masa", "2014")
    assert album["artwork"] == "https://img/al/300x300bb.jpg" and album["discs"] == 1
    assert [(t["id"], t["number"], t["playable"]) for t in album["tracks"]] == [
        ("s1", 1, True), ("1391147457", 2, True), ("s3", 3, False), ("s4", 4, True)]
    assert album["tracks"][0]["duration"] == 180
    fake.calls.clear()
    fake.queue_lag = 2
    assert await mod.command("play_album", {"album": "1391147440", "track": "s4"}) == {"ok": True}
    assert [c[1] for c in fake.calls] == ["/api/v2/playback/play-collection", "/api/v2/queue/jump"]
    assert fake.calls[0][2] == {"type": "albums", "id": "1391147440"}
    assert fake.calls[1][2] == {"index": 2}, "the album's third playable track, once the queue holds it"
    fake.calls.clear()
    assert await mod.command("play_album", {"album": "1391147440", "track": "1391147457"}) == {"ok": True}
    assert fake.calls == [("POST", "/api/v2/queue/jump", {"index": 1})], "the album is the queue: only a jump"
    fake.calls.clear()
    assert await mod.command("play_album", {"album": "1391147440", "track": "1391147457"}) == {"ok": True}
    assert fake.calls == [], "already playing that track"
    for bad in ({"album": "1391147440", "track": "s3"}, {"album": "1391147440", "track": "elsewhere"},
                {"album": "999", "track": "s1"}, {}):
        assert (await mod.command("play_album", bad))["ok"] is False, bad
    assert fake.calls == [], "nothing sent for a track the album cannot play"
    library = dict(mod.song, catalog_id="", album_id="")
    mod.song = library
    assert (await mod.command("album", {}))["ok"] is False, "a song only in the library has no catalog album"
    print("ok  cider: the album with its tracks; played from a track by jumping, or started first")

    await mod.teardown()

    # Cider closed: the song goes, and the tile may open it.
    closed = plugin.CiderModule({"token": TOKEN})
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)
    closed.transport = httpx.MockTransport(refuse)
    await closed.setup()
    closed.song = {"id": "x", "name": "Gone"}
    closed.launch_argv = ["cider-for-the-test"]
    frame = await closed.poll()
    assert frame["available"] is False and frame["closed"] is True and frame["can_launch"] is True
    assert frame["launching"] is False and closed.song is None
    started: list[list[str]] = []
    plugin.host.detach = lambda argv: started.append(list(argv))
    plugin.WAKE_EVERY = 0.05
    assert await closed.command("launch", {}) == {"ok": True}
    assert started == [["cider-for-the-test"]] and (await closed.poll())["launching"] is True
    assert await closed.command("launch", {}) == {"ok": True} and len(started) == 1, "one start while waiting"
    closed.transport = httpx.MockTransport(fake.handler)
    closed.client._transport = closed.transport
    await asyncio.sleep(0.3)
    assert closed.closed is False and closed.launching_until == 0.0, "found once it answers"
    frame = await closed.poll()
    assert frame["available"] is True and frame["song"]["name"] == "Hell"
    closed.launch_argv = None
    closed.client._transport = httpx.MockTransport(refuse)
    await closed.poll()
    assert (await closed.command("launch", {}))["ok"] is False and len(started) == 1
    await closed.teardown()
    remote = plugin.CiderModule({"token": TOKEN, "url": "http://192.168.1.20:10767"})
    assert remote.launch_argv is None, "Cider on another computer cannot be opened from here"
    print("ok  cider: closed, opened from the tile, found again; not from another computer")

    # Desktop entries: the package, a Flatpak, a hidden one.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        apps = Path(tmp) / "applications"
        apps.mkdir()
        (apps / "Cider.desktop").write_text("[Desktop Entry]\nName=Cider\nExec=Cider %U\n")
        assert plugin.launch_command(("cider",), "Cider", [apps]) == ["Cider"]
        (apps / "Cider.desktop").write_text("[Desktop Entry]\nName=Cider\nExec=Cider %U\nHidden=true\n")
        assert plugin.launch_command(("cider",), "Cider", [apps]) is None
        (apps / "sh.cider.genten.desktop").write_text(
            "[Desktop Entry]\nName=Cider\nExec=/usr/bin/flatpak run --branch=stable --command=cider "
            "sh.cider.genten @@u %U @@\n[Desktop Action new]\nExec=other\n")
        assert plugin.launch_command(("sh.cider.genten",), "Cider", [apps]) == [
            "/usr/bin/flatpak", "run", "--branch=stable", "--command=cider", "sh.cider.genten"]
        assert plugin.launch_command(("nothing",), "Nothing", [apps]) is None
        assert plugin.launch_command(("cider",), "Cider", [Path(tmp) / "missing"]) is None
    print("ok  cider: the launch command from desktop entries")
    print("all passed")


if __name__ == "__main__":
    asyncio.run(main())
