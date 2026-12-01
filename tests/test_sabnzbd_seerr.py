"""SABnzbd and Seerr modules against fake servers (httpx.MockTransport).

    PYTHONPATH=~/.local/share/edge-dashboard/app \\
        ~/.local/share/edge-dashboard/app/.venv/bin/python tests/test_sabnzbd_seerr.py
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

ROOT = Path(__file__).resolve().parent.parent


def load(plugin: str) -> types.ModuleType:
    if "edge_plugins" not in sys.modules:
        namespace = types.ModuleType("edge_plugins")
        namespace.__path__ = []
        sys.modules["edge_plugins"] = namespace
    spec = importlib.util.spec_from_file_location(
        f"edge_plugins.{plugin}", ROOT / plugin / "module.py",
        submodule_search_locations=[str(ROOT / plugin)])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------------ SABnzbd

class FakeSab:
    KEY = "sab-secret-key"

    def __init__(self) -> None:
        self.paused = False
        self.slots = [
            {"nzo_id": "SABnzbd_nzo_1", "filename": "Some.Movie.2024.1080p", "status": "Downloading",
             "percentage": "42", "mb": "4096.00", "mbleft": "2375.68", "timeleft": "0:05:23", "cat": "movies"},
            {"nzo_id": "SABnzbd_nzo_2", "filename": "Other.Show.S01E02", "status": "Queued",
             "percentage": "0", "mb": "1024.00", "mbleft": "1024.00", "timeleft": "1:02:05:00", "cat": "tv"},
        ]
        self.history = [
            {"nzo_id": "h1", "name": "Being.Unpacked", "status": "Extracting", "action_line": "Unpacking 3/5",
             "bytes": 2147483648, "category": "movies", "completed": 0},
            {"nzo_id": "h2", "name": "Done.One", "status": "Completed", "bytes": 1073741824,
             "category": "tv", "completed": int(time.time()) - 600, "fail_message": ""},
            {"nzo_id": "h3", "name": "Broken.One", "status": "Failed", "bytes": 10,
             "category": "tv", "completed": int(time.time()) - 900, "fail_message": "Out of retention"},
            {"nzo_id": "h4", "name": "Older.One", "status": "Completed", "bytes": 10,
             "category": "tv", "completed": int(time.time()) - 9000, "fail_message": ""},
        ]
        self.calls: list[str] = []
        self.deleted: list[tuple] = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        q = request.url.params
        mode = q.get("mode")
        self.calls.append(mode)
        if q.get("apikey") != self.KEY:
            return httpx.Response(200, json={"status": False, "error": "API Key Incorrect"})
        if mode == "queue" and q.get("name") == "delete":
            self.deleted.append((q.get("value"), q.get("del_files")))
            self.slots = [s for s in self.slots if s["nzo_id"] != q.get("value")]
            return httpx.Response(200, json={"status": True, "nzo_ids": [q.get("value")]})
        if mode == "queue":
            slots = self.slots
            return httpx.Response(200, json={"queue": {
                "status": "Paused" if self.paused else ("Downloading" if slots else "Idle"),
                "paused": self.paused, "kbpersec": "0.00" if self.paused or not slots else "12800.00",
                "timeleft": "1:02:10:23" if slots else "0:00:00",
                "mb": str(sum(float(s["mb"]) for s in slots)),
                "mbleft": str(sum(float(s["mbleft"]) for s in slots)),
                "noofslots": len(slots), "noofslots_total": len(slots), "slots": slots}})
        if mode == "history":
            return httpx.Response(200, json={"history": {"slots": self.history}})
        if mode in ("pause", "resume"):
            self.paused = mode == "pause"
            return httpx.Response(200, json={"status": True})
        return httpx.Response(404)


async def test_sabnzbd() -> None:
    plugin = load("sabnzbd")
    fake = FakeSab()

    async def make(key: str) -> Any:
        mod = plugin.SabnzbdModule({"url": "http://sab.test", "api_key": key, "finished": 2})
        mod.transport = httpx.MockTransport(fake.handler)
        await mod.setup()
        return mod

    mod = plugin.SabnzbdModule({"url": "http://sab.test"})
    assert (await mod.poll())["reason"] == "not_configured"

    mod = await make("wrong")
    frame = await mod.poll()
    assert frame["available"] is False and frame["reason"] == "auth", frame
    assert fake.KEY not in json.dumps(frame)
    await mod.teardown()
    print("ok  sab: no key, wrong key")

    mod = await make(fake.KEY)
    frame = await mod.poll()
    assert frame["available"] and frame["status"] == "Downloading", frame
    assert frame["speed"] == 12800 * 1024
    assert frame["eta"] == 86400 + 2 * 3600 + 10 * 60 + 23
    assert frame["count"] == 2 and len(frame["items"]) == 2
    first = frame["items"][0]
    assert first == {"id": "SABnzbd_nzo_1", "name": "Some.Movie.2024.1080p", "status": "Downloading",
                     "percent": 42.0, "size_mb": 4096.0, "left_mb": 2375.68, "eta": 323,
                     "category": "movies"}, first
    assert frame["items"][1]["eta"] == 86400 + 2 * 3600 + 5 * 60
    assert [p["name"] for p in frame["processing"]] == ["Being.Unpacked"]
    assert frame["processing"][0]["action"] == "Unpacking 3/5"
    assert [f["name"] for f in frame["finished"]] == ["Done.One", "Broken.One"], "limited to 2"
    assert frame["finished"][1]["error"] == "Out of retention"
    assert frame["speeds"] == [12800 * 1024]
    print("ok  sab: queue, eta, processing, finished")

    # Busy: every poll asks again and the curve grows.
    await mod.poll()
    assert len(mod.speeds) == 2

    # Pause: the command, then a fresh frame says paused with no speed.
    emitted: list[dict] = []

    async def emitter(name: str, data: dict) -> None:
        emitted.append(data)

    mod.bind(emitter)
    assert await mod.command("pause", {}) == {"ok": True}
    assert emitted[-1]["paused"] is True and emitted[-1]["status"] == "Paused" and emitted[-1]["speed"] == 0
    assert emitted[-1]["eta"] is None
    assert await mod.command("resume", {}) == {"ok": True}
    assert emitted[-1]["paused"] is False
    try:
        await mod.command("delete_everything", {})
        raise AssertionError("unknown command must raise")
    except NotImplementedError:
        pass
    print("ok  sab: pause and resume")

    # Delete: only a download in the queue, partial files with it.
    for bad in ({"id": "h1"}, {"id": "nope"}, {}):
        assert (await mod.command("delete", bad))["ok"] is False, bad
    assert fake.deleted == []
    assert await mod.command("delete", {"id": "SABnzbd_nzo_2"}) == {"ok": True}
    assert fake.deleted == [("SABnzbd_nzo_2", "1")]
    assert [i["id"] for i in emitted[-1]["items"]] == ["SABnzbd_nzo_1"], "the frame after shows it gone"
    print("ok  sab: delete a download, refuse anything else")

    # Idle: once nothing moves, the next polls within IDLE_EVERY do not ask.
    fake.slots = []
    fake.history = [h for h in fake.history if h["status"] in ("Completed", "Failed")]
    frame = await mod.poll()
    assert frame["status"] == "Idle" and frame["items"] == [] and frame["processing"] == []
    asked = len(fake.calls)
    for _ in range(3):
        assert await mod.poll() is frame
    assert len(fake.calls) == asked, "idle polls must not reach SABnzbd"
    mod.last_fetch -= plugin.IDLE_EVERY + 1
    await mod.poll()
    assert len(fake.calls) > asked
    print("ok  sab: idle polls are spaced out")

    # An outage keeps the last picture, marked stale, without the key in it.
    fake.slots = [dict(s) for s in FakeSab().slots]
    mod.last_fetch = 0          # past the idle wait: a new download shows within IDLE_EVERY
    assert (await mod.poll())["status"] == "Downloading"
    fake.down = True
    frame = await mod.poll()
    assert frame["available"] and frame["stale"] is True and frame["error"] == "cannot connect"
    assert fake.KEY not in json.dumps(frame)
    fake.down = False
    assert (await mod.poll())["stale"] is False
    await mod.teardown()
    print("ok  sab: outage keeps the last picture, stale")


# ------------------------------------------------------------------ Seerr

def iso(seconds_ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - seconds_ago))


class FakeSeerr:
    KEY = "seerr-secret-key"

    def __init__(self) -> None:
        user = {"displayName": "Mom"}
        soon = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 600))
        self.requests = [
            {"id": 11, "status": 1, "type": "movie", "is4k": False, "createdAt": iso(120),
             "media": {"tmdbId": 101, "mediaType": "movie", "status": 2}, "requestedBy": user},
            {"id": 10, "status": 2, "type": "movie", "is4k": False, "createdAt": iso(3600),
             "media": {"tmdbId": 102, "mediaType": "movie", "status": 3, "downloadStatus": [
                 {"size": 1000, "sizeLeft": 250, "estimatedCompletionTime": soon}]}, "requestedBy": user},
            {"id": 9, "status": 2, "type": "tv", "is4k": False, "createdAt": iso(7200),
             "media": {"tmdbId": 201, "mediaType": "tv", "status": 5},
             "seasons": [{"seasonNumber": 2}, {"seasonNumber": 1}], "requestedBy": {"plexUsername": "dad"}},
            {"id": 8, "status": 3, "type": "movie", "is4k": False, "createdAt": iso(9000),
             "media": {"tmdbId": 103, "mediaType": "movie", "status": 1}, "requestedBy": user},
            {"id": 7, "status": 2, "type": "movie", "is4k": True, "createdAt": iso(99000),
             "media": {"tmdbId": 104, "mediaType": "movie", "status": 5, "status4k": 3}, "requestedBy": user},
        ]
        # An old pending request, further back than the latest `take`.
        self.old_pending = {"id": 2, "status": 1, "type": "movie", "is4k": False, "createdAt": iso(900000),
                            "media": {"tmdbId": 105, "mediaType": "movie", "status": 2}, "requestedBy": user}
        self.details = {("movie", 101): {"title": "Dune", "releaseDate": "2021-10-22", "posterPath": "/dune.jpg"},
                        ("movie", 102): {"title": "Arrival", "releaseDate": "2016-11-11", "posterPath": ""},
                        ("tv", 201): {"name": "Severance", "firstAirDate": "2022-02-18", "posterPath": "/sev.jpg"},
                        ("movie", 103): {"title": "Cats", "releaseDate": "2019-12-20"},
                        ("movie", 104): {"title": "Tenet", "releaseDate": "2020-08-26"},
                        ("movie", 105): {"title": "Heat", "releaseDate": "1995-12-15"}}
        self.detail_calls: list[str] = []
        self.posts: list[str] = []
        self.down = False
        self.app_url: str | None = "https://request.example/"

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        if request.headers.get("X-Api-Key") != self.KEY:
            return httpx.Response(401, json={"message": "Unauthorized"})
        path = request.url.path.removeprefix("/api/v1")
        q = request.url.params
        if request.method == "POST":
            self.posts.append(path)
            rid, action = int(path.split("/")[2]), path.split("/")[3]
            for r in self.requests + [self.old_pending]:
                if r["id"] == rid:
                    r["status"] = 2 if action == "approve" else 3
            return httpx.Response(200, json={"id": rid})
        if path == "/request":
            take = int(q.get("take"))
            if q.get("filter") == "pending":
                rows = [r for r in self.requests + [self.old_pending] if r["status"] == 1]
            else:
                rows = self.requests[:take]
            return httpx.Response(200, json={"pageInfo": {"results": len(rows)}, "results": rows[:take]})
        if path == "/settings/main":
            if self.app_url is None:
                return httpx.Response(403, json={"message": "Forbidden"})
            return httpx.Response(200, json={"applicationUrl": self.app_url})
        if path == "/request/count":
            pending = sum(1 for r in self.requests + [self.old_pending] if r["status"] == 1)
            return httpx.Response(200, json={"total": 6, "pending": pending, "approved": 3})
        kind, _, tmdb = path.strip("/").partition("/")
        self.detail_calls.append(path)
        info = self.details.get((kind, int(tmdb)))
        return httpx.Response(200, json=info) if info else httpx.Response(404)


async def test_seerr() -> None:
    plugin = load("seerr")
    fake = FakeSeerr()

    async def make(key: str) -> Any:
        mod = plugin.SeerrModule({"url": "http://seerr.test", "api_key": key, "take": 5})
        mod.transport = httpx.MockTransport(fake.handler)
        await mod.setup()
        return mod

    mod = plugin.SeerrModule({"url": "http://seerr.test"})
    assert (await mod.poll())["reason"] == "not_configured"
    mod = await make("wrong")
    frame = await mod.poll()
    assert frame == {"available": False, "reason": "auth", "error": "HTTP 401"}, frame
    await mod.teardown()
    print("ok  seerr: no key, wrong key")

    mod = await make(fake.KEY)
    frame = await mod.poll()
    assert frame["available"], frame
    by_id = {r["id"]: r for r in frame["requests"]}
    assert [r["id"] for r in frame["requests"]] == [11, 10, 9, 8, 7]
    assert by_id[11]["state"] == "pending" and by_id[11]["title"] == "Dune" and by_id[11]["year"] == "2021"
    assert by_id[11]["poster"] == "https://image.tmdb.org/t/p/w154/dune.jpg"
    assert by_id[11]["requested_by"] == "Mom"
    assert by_id[10]["state"] == "downloading" and by_id[10]["progress"] == 75.0
    assert 590 < by_id[10]["eta"] <= 600, by_id[10]["eta"]
    assert by_id[10]["poster"] == ""
    assert by_id[9]["state"] == "available" and by_id[9]["type"] == "tv"
    assert by_id[9]["seasons"] == [1, 2] and by_id[9]["requested_by"] == "dad" and by_id[9]["title"] == "Severance"
    assert by_id[8]["state"] == "declined"
    assert by_id[11]["link"] == "https://request.example/movie/101", by_id[11]["link"]
    assert by_id[9]["link"] == "https://request.example/tv/201"
    assert by_id[7]["state"] == "processing" and by_id[7]["is4k"], "4K follows status4k"
    # Pending includes the old one that is not among the latest five.
    assert [r["id"] for r in frame["pending"]] == [11, 2]
    assert frame["pending"][1]["title"] == "Heat"
    assert frame["counts"]["pending"] == 2
    print("ok  seerr: titles, states, progress, pending complete, links")

    # The link address: an override wins; a key that cannot read settings
    # falls back to the address the module talks to.
    other = await make(fake.KEY)
    other.link_url = "https://requests.home"
    assert (await other.poll())["requests"][0]["link"] == "https://requests.home/movie/101"
    await other.teardown()
    fake.app_url = None
    other = await make(fake.KEY)
    assert (await other.poll())["requests"][0]["link"] == "http://seerr.test/movie/101"
    await other.teardown()
    fake.app_url = "https://request.example/"
    print("ok  seerr: link address override and fallback")

    # Titles are looked up once.
    calls = len(fake.detail_calls)
    await mod.poll()
    assert len(fake.detail_calls) == calls, "details must be cached"
    print("ok  seerr: details fetched once")

    # Commands: only pending ids, only ints, then a fresh frame.
    emitted: list[dict] = []

    async def emitter(name: str, data: dict) -> None:
        emitted.append(data)

    mod.bind(emitter)
    for bad in ({"id": 10}, {"id": "11"}, {"id": True}, {}):
        answer = await mod.command("approve", bad)
        assert answer["ok"] is False, bad
    assert fake.posts == []
    assert await mod.command("approve", {"id": 11}) == {"ok": True}
    assert fake.posts == ["/request/11/approve"]
    assert [r["id"] for r in emitted[-1]["pending"]] == [2]
    assert {r["id"]: r["state"] for r in emitted[-1]["requests"]}[11] == "processing"
    assert await mod.command("decline", {"id": 2}) == {"ok": True}
    assert fake.posts[-1] == "/request/2/decline" and emitted[-1]["pending"] == []
    try:
        await mod.command("delete", {"id": 9})
        raise AssertionError("unknown command must raise")
    except NotImplementedError:
        pass
    print("ok  seerr: approve and decline, guarded")

    fake.down = True
    frame = await mod.poll()
    assert frame["available"] and frame["stale"] and frame["error"] == "cannot connect"
    assert fake.KEY not in json.dumps(frame)
    fake.down = False
    assert (await mod.poll())["stale"] is False
    await mod.teardown()
    print("ok  seerr: outage keeps the last picture, stale")


async def main() -> None:
    await test_sabnzbd()
    await test_seerr()
    print("all passed")


if __name__ == "__main__":
    asyncio.run(main())
