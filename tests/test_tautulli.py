"""The Tautulli module against a fake API (httpx.MockTransport).

    PYTHONPATH=~/.local/share/edge-dashboard/app \\
        ~/.local/share/edge-dashboard/app/.venv/bin/python tests/test_tautulli.py

Posters go to a temporary XDG_CACHE_HOME, not the real cache.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import types
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="tautulli-test-")


def load() -> types.ModuleType:
    if "edge_plugins" not in sys.modules:
        namespace = types.ModuleType("edge_plugins")
        namespace.__path__ = []
        sys.modules["edge_plugins"] = namespace
    spec = importlib.util.spec_from_file_location(
        "edge_plugins.tautulli", ROOT / "tautulli" / "module.py",
        submodule_search_locations=[str(ROOT / "tautulli")])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


KEY = "tautulli-secret-key"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200 + b"\xff\xd9"


class FakeTautulli:
    def __init__(self) -> None:
        self.sessions = [
            {"session_key": "41", "media_type": "movie", "title": "Dune: Part Two", "year": "2024",
             "thumb": "/library/metadata/10/thumb/1", "friendly_name": "Alex", "player": "Living Room TV",
             "product": "Plex for LG", "state": "playing", "progress_percent": "37", "view_offset": "3735000",
             "duration": "9960000", "transcode_decision": "direct play", "stream_video_decision": "direct play",
             "video_full_resolution": "4k", "stream_video_full_resolution": "4k", "location": "lan",
             "ip_address": "192.168.1.20", "relayed": 0, "bandwidth": "48200", "transcode_hw_encoding": 0,
             "rating_key": "777"},
            {"session_key": "42", "media_type": "episode", "title": "Who Is Alive?", "grandparent_title": "Severance",
             "parent_media_index": "2", "media_index": "5", "thumb": "/library/metadata/22/thumb/9",
             "grandparent_thumb": "/library/metadata/20/thumb/3", "friendly_name": "Mom", "player": "Roku",
             "product": "Plex for Roku", "state": "paused", "progress_percent": "81", "view_offset": "2430000",
             "duration": "3000000", "transcode_decision": "transcode", "stream_video_decision": "transcode",
             "video_full_resolution": "1080p", "stream_video_full_resolution": "720p", "location": "wan",
             "ip_address": "73.12.34.56", "relayed": "0", "bandwidth": "4100", "transcode_hw_encoding": 1},
        ]
        self.history = [
            {"row_id": 900 - i, "media_type": "movie", "title": f"Film {i}", "year": "2001",
             "thumb": f"/library/metadata/{100 + i}/thumb/1", "friendly_name": "Dad", "product": "Plex Web",
             "stopped": 1795900000 - i * 3600, "percent_complete": 100 if i % 2 == 0 else 42,
             "watched_status": 1 if i % 2 == 0 else 0, "transcode_decision": "copy"}
            for i in range(12)
        ]
        # What plays now shows up in Tautulli's history too, without a row id.
        self.history.insert(0, {"row_id": None, "state": "playing", "media_type": "movie", "title": "Dune: Part Two",
                                "year": "2024", "thumb": "/library/metadata/10/thumb/1", "friendly_name": "Alex",
                                "stopped": 1795999999, "percent_complete": 37, "watched_status": 0})
        # Started earlier, finished later: shown by when it ended.
        self.history[5]["stopped"] = 1795999000
        for i, row in enumerate(self.history[1:], start=0):
            row["rating_key"] = 5000 + i
            row["user"] = "dad"
        # Film 4 again, stopped earlier and resumed: the same person and title.
        self.history.append({**self.history[5], "row_id": 1, "stopped": 1795000000, "percent_complete": 60,
                             "watched_status": 0})
        self.calls: list[str] = []
        self.images: list[str] = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        assert "apikey" not in str(request.url), "the key belongs in the header"
        if request.headers.get("X-Api-Key") != KEY:
            return httpx.Response(401, json={"response": {"result": "error", "message": "Invalid apikey"}})
        q = request.url.params
        cmd = q.get("cmd")
        self.calls.append(cmd)
        if cmd == "get_activity":
            return httpx.Response(200, json={"response": {"result": "success", "data": {
                "stream_count": str(len(self.sessions)), "total_bandwidth": 52300, "lan_bandwidth": 48200,
                "wan_bandwidth": 4100, "sessions": self.sessions}}})
        if cmd == "get_history":
            assert q.get("grouping") == "1", "grouped like Tautulli's own history"
            n = int(q.get("length"))
            return httpx.Response(200, json={"response": {"result": "success", "data": {
                "recordsFiltered": len(self.history), "data": self.history[:n]}}})
        if cmd == "pms_image_proxy":
            self.images.append(q.get("img"))
            return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
        return httpx.Response(400)


async def settle(mod: Any) -> None:
    for _ in range(50):
        if not mod._tasks:
            return
        await asyncio.sleep(0.05)


async def main() -> None:
    plugin = load()
    fake = FakeTautulli()

    async def make(key: str, **config: Any) -> Any:
        mod = plugin.TautulliModule({"url": "http://tautulli.test", "api_key": key, **config})
        mod.transport = httpx.MockTransport(fake.handler)
        await mod.setup()
        return mod

    assert (await plugin.TautulliModule({}).poll())["reason"] == "not_configured"
    mod = await make("wrong")
    frame = await mod.poll()
    assert frame["available"] is False and frame["reason"] == "auth", frame
    await mod.teardown()
    print("ok  tautulli: no key, wrong key")

    mod = await make(KEY)
    emitted: list[dict] = []

    async def emitter(name: str, data: dict) -> None:
        emitted.append(data)

    mod.bind(emitter)
    frame = await mod.poll()
    assert frame["available"] and frame["count"] == 2 and frame["transcodes"] == 1
    assert frame["bandwidth"] == 52300 and frame["wan_bandwidth"] == 4100
    movie, episode = frame["sessions"]
    assert movie["title"] == "Dune: Part Two" and movie["subtitle"] == "2024"
    assert movie["decision"] == "direct play" and movie["location"] == "lan" and movie["ip"] == "192.168.1.20"
    assert movie["position"] == 3735 and movie["duration"] == 9960 and movie["progress"] == 37
    assert movie["bandwidth"] == 48200 and movie["hw"] is False
    assert episode["title"] == "Severance" and episode["subtitle"] == "S2E5  ·  Who Is Alive?"
    assert episode["decision"] == "transcode" and episode["hw"] is True and episode["state"] == "paused"
    assert episode["source_res"] == "1080p" and episode["stream_res"] == "720p" and episode["location"] == "wan"
    assert movie["link"] == "http://tautulli.test/info?rating_key=777", movie["link"]
    assert episode["link"] == "http://tautulli.test/home", "no rating key: Tautulli's home page"
    assert all(h["link"].startswith("http://tautulli.test/info?rating_key=") for h in frame["history"])
    assert len(frame["history"]) == 10, "ten by default"
    titles = [h["title"] for h in frame["history"]]
    assert "Dune: Part Two" not in titles, "what plays now stays in the top half"
    assert all(h["id"] for h in frame["history"])
    assert titles[0] == "Film 4", f"the latest end comes first: {titles}"
    assert titles[1:4] == ["Film 0", "Film 1", "Film 2"], titles
    assert titles.count("Film 4") == 1, "a resumed play is one entry"
    first = frame["history"][1]
    assert first["title"] == "Film 0" and first["watched"] and first["decision"] == "direct stream"
    assert frame["history"][2]["watched"] is False and frame["history"][2]["percent"] == 42
    print("ok  tautulli: sessions and history mapped")

    # Posters: none on the first frame, fetched once in the background, then
    # file:// addresses; the episode gets the show's poster.
    assert movie["poster"] == "" and episode["poster"] == ""
    await settle(mod)
    assert sorted(set(fake.images)) == sorted(fake.images), "each poster fetched once"
    assert "/library/metadata/20/thumb/3" in fake.images and "/library/metadata/22/thumb/9" not in fake.images
    assert emitted, "a frame goes out once posters land"
    sent = emitted[-1]
    assert sent["sessions"][0]["poster"].startswith("file://")
    assert all(h["poster"].startswith("file://") for h in sent["history"])
    assert Path(sent["sessions"][0]["poster"].removeprefix("file://")).read_bytes() == JPEG
    assert KEY not in json.dumps(sent) and KEY not in json.dumps(frame)
    images = len(fake.images)
    frame = await mod.poll()
    await settle(mod)
    assert len(fake.images) == images, "cached posters are not fetched again"
    assert frame["sessions"][0]["poster"].startswith("file://")
    print("ok  tautulli: posters cached as files, key never in a frame")

    # History: not asked again within the minute, but at once when a stream ends.
    asked = fake.calls.count("get_history")
    await mod.poll()
    assert fake.calls.count("get_history") == asked
    fake.sessions = fake.sessions[:1]
    frame = await mod.poll()
    assert fake.calls.count("get_history") == asked + 1, "a stream ended"
    assert frame["count"] == 1 and frame["transcodes"] == 0
    print("ok  tautulli: history refreshed when a stream ends")

    # An outage keeps the picture, stale.
    fake.down = True
    frame = await mod.poll()
    assert frame["available"] and frame["stale"] and frame["error"] == "cannot connect"
    fake.down = False
    assert (await mod.poll())["stale"] is False
    await mod.teardown()
    print("ok  tautulli: outage keeps the last picture, stale")

    # The cache keeps CACHE_MAX posters, the newest.
    plugin.CACHE_MAX = 5
    mod = await make(KEY, history=12)
    await mod.poll()
    await settle(mod)
    assert len(list(mod.cache.glob("*.jpg"))) == 5, list(mod.cache.glob("*.jpg"))
    await mod.teardown()
    print("ok  tautulli: poster cache stays bounded")
    print("all passed")


if __name__ == "__main__":
    asyncio.run(main())
