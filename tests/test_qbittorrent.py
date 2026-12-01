"""The qBittorrent module against a fake Web API (httpx.MockTransport).

    PYTHONPATH=~/.local/share/edge-dashboard/app \\
        ~/.local/share/edge-dashboard/app/.venv/bin/python tests/test_qbittorrent.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent


def load() -> types.ModuleType:
    if "edge_plugins" not in sys.modules:
        namespace = types.ModuleType("edge_plugins")
        namespace.__path__ = []
        sys.modules["edge_plugins"] = namespace
    spec = importlib.util.spec_from_file_location(
        "edge_plugins.qbittorrent", ROOT / "qbittorrent" / "module.py",
        submodule_search_locations=[str(ROOT / "qbittorrent")])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def torrent(name: str, state: str, progress: float, dl: int = 0, up: int = 0, eta: int = 8640000,
            added: int = 1000, ratio: float = 0.0, seeds: int = 0) -> dict[str, Any]:
    size = 4 * 1024 ** 3
    return {"name": name, "state": state, "progress": progress, "dlspeed": dl, "upspeed": up, "eta": eta,
            "size": size, "total_size": size, "amount_left": int(size * (1 - progress)), "ratio": ratio,
            "num_seeds": seeds, "num_leechs": 0, "category": "movies", "added_on": added,
            "completion_on": 0, "availability": 1.0, "tracker": "ignored", "magnet_uri": "ignored"}


class FakeQbit:
    def __init__(self, login: bool) -> None:
        self.login_required = login
        self.sid = ""
        self.logins = 0
        self.alt = False
        self.down = False
        self.origin: str | None = None
        self.rid = 0
        self.torrents = {
            "a": torrent("Moving.Fast", "downloading", 0.42, dl=5_000_000, eta=300, added=10, seeds=12),
            "b": torrent("Getting.Metadata", "metaDL", 0.0, added=11),
            "c": torrent("Queued.One", "queuedDL", 0.0, added=12),
            "d": torrent("Stuck.One", "stalledDL", 0.31, added=5),
            "e": torrent("Seeding.Busy", "uploading", 1.0, up=200_000, ratio=1.5, added=3),
            "f": torrent("Seeding.Idle", "stalledUP", 1.0, ratio=2.25, added=4),
            "g": torrent("Broken.One", "error", 0.9, added=6),
            "h": torrent("Stopped.One", "stoppedUP", 1.0, ratio=0.5, added=2),
        }
        self.pending_change: dict[str, Any] | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        path = request.url.path.removeprefix("/api/v2")
        if path == "/auth/login":
            self.logins += 1
            form = dict(x.split("=") for x in request.content.decode().split("&"))
            if form == {"username": "admin", "password": "right"}:
                self.sid = "sid123"
                return httpx.Response(200, text="Ok.", headers={"set-cookie": "SID=sid123; path=/"})
            return httpx.Response(200, text="Fails.")
        if self.login_required and request.headers.get("cookie") != f"SID={self.sid}" or \
                (self.login_required and not self.sid):
            return httpx.Response(403, text="Forbidden")
        if path == "/sync/maindata":
            rid = int(request.url.params.get("rid"))
            if rid == 0 or self.pending_change is None:
                self.rid += 1
                if rid == 0:
                    return httpx.Response(200, json={
                        "rid": self.rid, "full_update": True, "torrents": self.torrents,
                        "server_state": {"dl_info_speed": 5_000_000, "up_info_speed": 200_000,
                                         "connection_status": "connected", "use_alt_speed_limits": self.alt,
                                         "free_space_on_disk": 2 * 1024 ** 4}})
                return httpx.Response(200, json={"rid": self.rid, "server_state": {
                    "use_alt_speed_limits": self.alt}})
            change, self.pending_change = self.pending_change, None
            self.rid += 1
            return httpx.Response(200, json={"rid": self.rid, **change})
        if path == "/transfer/toggleSpeedLimitsMode":
            self.origin = request.headers.get("origin")
            self.alt = not self.alt
            return httpx.Response(200)
        return httpx.Response(404)


async def main() -> None:
    plugin = load()

    async def make(fake: FakeQbit, **config: Any) -> Any:
        mod = plugin.QbittorrentModule({"url": "http://qbit.test", **config})
        mod.transport = httpx.MockTransport(fake.handler)
        await mod.setup()
        return mod

    # Trusted network: no account, no login.
    fake = FakeQbit(login=False)
    mod = await make(fake)
    frame = await mod.poll()
    assert frame["available"] and frame["activity"] == "downloading", frame
    assert frame["counts"] == {"downloading": 3, "seeding": 2, "problems": 2, "all": 8}, frame["counts"]
    assert frame["lists"]["downloading"] == ["a", "b", "c"], frame["lists"]["downloading"]
    assert frame["lists"]["seeding"] == ["e", "f"], "busy seed first"
    assert frame["lists"]["problems"] == ["g", "d"], "errors before stalled"
    assert frame["lists"]["all"][:2] == ["a", "e"], "moving ones first in all"
    a = frame["torrents"]["a"]
    assert a["percent"] == 42.0 and a["eta"] == 300 and a["group"] == "downloading" and a["seeds"] == 12
    assert frame["torrents"]["b"]["eta"] is None, "8640000 means no estimate"
    assert "tracker" not in a and "magnet_uri" not in a, "only the fields the tile uses"
    assert frame["torrents"]["h"]["group"] == "other" and "h" in frame["lists"]["all"]
    assert frame["free"] == 2 * 1024 ** 4 and frame["alt_speed"] is False
    assert fake.logins == 0
    print("ok  qbit: groups, counts, order, fields")

    # Only changes from here: a stalled one starts moving, one is removed,
    # the speed changes, and nothing else is lost.
    fake.pending_change = {"torrents": {"d": {"state": "downloading", "dlspeed": 1_000_000}},
                           "torrents_removed": ["g"], "server_state": {"dl_info_speed": 6_000_000}}
    # The fake's own state follows, so a later full update agrees with it.
    fake.torrents["d"].update(state="downloading", dlspeed=1_000_000)
    del fake.torrents["g"]
    frame = await mod.poll()
    assert frame["counts"] == {"downloading": 4, "seeding": 2, "problems": 0, "all": 7}, frame["counts"]
    assert frame["torrents"]["d"]["name"] == "Stuck.One" and frame["torrents"]["d"]["percent"] == 31.0
    assert frame["down"] == 6_000_000 and frame["up"] == 200_000 and frame["connection"] == "connected"
    assert frame["down_history"] == [5_000_000, 6_000_000]
    print("ok  qbit: change sets merge without losing fields")

    # The speed limit button, with the Origin qBittorrent's CSRF check wants.
    emitted: list[dict] = []

    async def emitter(name: str, data: dict) -> None:
        emitted.append(data)

    mod.bind(emitter)
    assert await mod.command("alt_speed", {}) == {"ok": True}
    assert fake.origin == "http://qbit.test"
    assert emitted[-1]["alt_speed"] is True
    try:
        await mod.command("delete_all", {})
        raise AssertionError("unknown command must raise")
    except NotImplementedError:
        pass
    print("ok  qbit: alternative speed toggle")

    # An outage: the last picture stays, stale; afterwards a full update again.
    fake.down = True
    frame = await mod.poll()
    assert frame["available"] and frame["stale"] and frame["error"] == "cannot connect"
    assert mod.rid == 0
    fake.down = False
    frame = await mod.poll()
    assert frame["stale"] is False and frame["counts"]["all"] == 7
    await mod.teardown()
    print("ok  qbit: outage, then a full update")

    # A login is needed and none is set: say so, never try.
    fake = FakeQbit(login=True)
    mod = await make(fake)
    frame = await mod.poll()
    assert frame["available"] is False and frame["reason"] == "auth", frame
    assert fake.logins == 0
    await mod.teardown()

    # The right account: one login, then the cookie carries it.
    fake = FakeQbit(login=True)
    mod = await make(fake, username="admin", password="right")
    assert (await mod.poll())["available"] is True
    assert (await mod.poll())["available"] is True
    assert fake.logins == 1
    await mod.teardown()

    # The wrong password: one try, then quiet, so qBittorrent does not ban us.
    fake = FakeQbit(login=True)
    mod = await make(fake, username="admin", password="wrong")
    for _ in range(5):
        frame = await mod.poll()
        assert frame["reason"] == "auth" and frame["error"] == "login refused", frame
    assert fake.logins == 1, fake.logins
    assert "wrong" not in json.dumps(frame)
    await mod.teardown()
    print("ok  qbit: no login, good login once, bad login not retried")
    print("all passed")


if __name__ == "__main__":
    asyncio.run(main())
