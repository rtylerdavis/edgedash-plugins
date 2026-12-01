"""qBittorrent: what is downloading and seeding, how fast, and what is stuck.

Reads qBittorrent's Web API through `sync/maindata`, which after the first
answer sends only what changed: on a box seeding a few dozen torrents the
full list is well over 100 KB, a change set a few hundred bytes.

The torrents are sorted into the tile's four filters here, each list capped,
so the view never carries the whole collection:

* downloading: downloading, fetching metadata, queued, checking
* seeding: uploading, and seeds that sit idle (no peers is normal for a seed)
* problems: stalled downloads, errors, missing files
* all: everything, stopped torrents included

Logging in: a qBittorrent that trusts this machine's network (an auth bypass
for a subnet) needs no account; otherwise the username and password are used.
qBittorrent bans an address after a few failed logins, so a refused login is
not tried again for `LOGIN_BACKOFF` seconds, or until the settings change.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, ClassVar

import httpx
from loguru import logger

from backend.modules.base import Module, SettingField, register_module

NAME = "qbittorrent"
DEFAULT_URL = "http://localhost:8080"
TIMEOUT = 10.0
SAMPLES = 60
#: Rows per filter sent to the tile; the tile says how many more there are.
LIST_MAX = 100
#: Seconds before a refused login is tried again.
LOGIN_BACKOFF = 600.0
#: qBittorrent's "no estimate" for eta.
NO_ETA = 8640000

DOWNLOADING = ("downloading", "forcedDL", "metaDL", "forcedMetaDL", "queuedDL", "checkingDL", "allocating")
SEEDING = ("uploading", "forcedUP", "stalledUP", "queuedUP", "checkingUP")
PROBLEMS = ("stalledDL", "error", "missingFiles", "unknown")
#: Order inside the downloading list: moving ones first.
DL_RANK = {"downloading": 0, "forcedDL": 0, "metaDL": 1, "forcedMetaDL": 1, "allocating": 2,
           "checkingDL": 3, "queuedDL": 4}

FIELDS = ("name", "state", "progress", "dlspeed", "upspeed", "eta", "size", "total_size", "downloaded",
          "uploaded", "amount_left", "ratio", "num_seeds", "num_leechs", "category", "added_on",
          "completion_on", "availability")


def _reason(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ConnectError):
        return "cannot connect"
    if isinstance(exc, LoginError):
        return str(exc)
    return type(exc).__name__


class LoginError(Exception):
    """qBittorrent wants a login, and there is none or it was refused."""


def group_of(state: str) -> str:
    if state in DOWNLOADING:
        return "downloading"
    if state in SEEDING:
        return "seeding"
    if state in PROBLEMS:
        return "problems"
    return "other"


@register_module
class QbittorrentModule(Module):
    name = NAME
    default_interval = 2.0
    settings_schema: ClassVar[list[SettingField]] = [
        SettingField(key="url", type="text", label_key=f"settings.mod.{NAME}.url",
                     help_key=f"settings.mod.{NAME}.url_help", default=DEFAULT_URL),
        SettingField(key="username", type="text", default="",
                     label_key=f"settings.mod.{NAME}.username",
                     help_key=f"settings.mod.{NAME}.username_help"),
        SettingField(key="password", type="text", secret=True, default="",
                     label_key=f"settings.mod.{NAME}.password"),
        SettingField(key="verify_ssl", type="bool", default=True,
                     label_key=f"settings.mod.{NAME}.verify_ssl"),
    ]

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.url = str(config.get("url") or DEFAULT_URL).strip().rstrip("/")
        self.username = str(config.get("username") or "").strip()
        self.password = str(config.get("password") or "")
        self.verify_ssl = bool(config.get("verify_ssl", True))
        self.client: httpx.AsyncClient | None = None
        #: Tests hand in a fake transport here.
        self.transport: httpx.AsyncBaseTransport | None = None
        self.rid = 0
        self.torrents: dict[str, dict[str, Any]] = {}
        self.server: dict[str, Any] = {}
        self.down: list[float] = []
        self.up: list[float] = []
        self.last: dict[str, Any] | None = None
        self.login_blocked_until = 0.0
        self._lock = asyncio.Lock()

    async def setup(self) -> None:
        # Referer and Origin matter: qBittorrent's CSRF check refuses a POST
        # whose Origin does not match its own address.
        self.client = httpx.AsyncClient(
            base_url=f"{self.url}/api/v2", timeout=TIMEOUT, verify=self.verify_ssl,
            headers={"Referer": self.url, "Origin": self.url}, transport=self.transport)

    async def teardown(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    # ------------------------------------------------------------- talking

    async def _login(self) -> None:
        assert self.client is not None
        if not self.username:
            raise LoginError("login needed")
        if time.monotonic() < self.login_blocked_until:
            raise LoginError("login refused")
        response = await self.client.post("/auth/login", data={
            "username": self.username, "password": self.password})
        if response.status_code == 200 and response.text.strip() == "Ok.":
            logger.info("qbittorrent: logged in")
            return
        # Not again for a while: qBittorrent bans an address after a few misses.
        self.login_blocked_until = time.monotonic() + LOGIN_BACKOFF
        logger.warning(f"qbittorrent: login refused; not retrying for {LOGIN_BACKOFF:.0f}s")
        raise LoginError("login refused")

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """One request, logging in once if qBittorrent asks for it."""
        assert self.client is not None
        response = await self.client.request(method, path, **kwargs)
        if response.status_code == 403:
            await self._login()
            response = await self.client.request(method, path, **kwargs)
        response.raise_for_status()
        return response

    # ------------------------------------------------------------- reading

    async def poll(self) -> dict[str, Any]:
        return await self.refresh()

    async def refresh(self) -> dict[str, Any]:
        async with self._lock:
            try:
                data = (await self._call("GET", "/sync/maindata", params={"rid": self.rid})).json()
            except (httpx.HTTPError, LoginError, ValueError) as exc:
                reason = _reason(exc)
                logger.debug(f"qbittorrent: {reason}")
                # Start over with a full answer next time.
                self.rid = 0
                if self.last and self.last.get("available"):
                    self.last = {**self.last, "stale": True, "error": reason}
                else:
                    auth = isinstance(exc, LoginError)
                    self.last = {"available": False, "reason": "auth" if auth else "error",
                                 "error": reason}
                return self.last
            self._merge(data)
            self.last = self._payload()
            return self.last

    def _merge(self, data: dict[str, Any]) -> None:
        if data.get("full_update"):
            self.torrents = {}
            self.server = {}
        for torrent_hash, change in (data.get("torrents") or {}).items():
            if isinstance(change, dict):
                current = self.torrents.setdefault(torrent_hash, {})
                current.update({k: v for k, v in change.items() if k in FIELDS})
        for torrent_hash in data.get("torrents_removed") or []:
            self.torrents.pop(torrent_hash, None)
        self.server.update(data.get("server_state") or {})
        self.rid = int(data.get("rid") or 0)

    def _row(self, torrent_hash: str, t: dict[str, Any]) -> dict[str, Any]:
        eta = t.get("eta")
        size = float(t.get("size") or t.get("total_size") or 0)
        return {
            "id": torrent_hash,
            "name": str(t.get("name") or torrent_hash[:12]),
            "state": str(t.get("state") or "unknown"),
            "group": group_of(str(t.get("state") or "")),
            "percent": round(100 * float(t.get("progress") or 0), 1),
            "down": float(t.get("dlspeed") or 0),
            "up": float(t.get("upspeed") or 0),
            "eta": int(eta) if isinstance(eta, (int, float)) and 0 <= eta < NO_ETA else None,
            "size": size,
            "done": max(0.0, size - float(t.get("amount_left") or 0)),
            "ratio": round(float(t.get("ratio") or 0), 2),
            "seeds": int(t.get("num_seeds") or 0),
            "peers": int(t.get("num_leechs") or 0),
            "category": str(t.get("category") or ""),
            "added": int(t.get("added_on") or 0),
        }

    def _payload(self) -> dict[str, Any]:
        rows = [self._row(h, t) for h, t in self.torrents.items()]
        down = float(self.server.get("dl_info_speed") or 0)
        up = float(self.server.get("up_info_speed") or 0)
        self.down = (self.down + [down])[-SAMPLES:]
        self.up = (self.up + [up])[-SAMPLES:]

        groups: dict[str, list[dict[str, Any]]] = {"downloading": [], "seeding": [], "problems": []}
        for row in rows:
            if row["group"] in groups:
                groups[row["group"]].append(row)
        groups["downloading"].sort(key=lambda r: (DL_RANK.get(r["state"], 5), -r["down"], -r["percent"]))
        groups["seeding"].sort(key=lambda r: (-r["up"], -r["added"]))
        groups["problems"].sort(key=lambda r: (r["state"] == "stalledDL", -r["added"]))
        everything = sorted(rows, key=lambda r: (-(r["down"] + r["up"]), -r["added"]))

        lists = {name: [r["id"] for r in group[:LIST_MAX]] for name, group in groups.items()}
        lists["all"] = [r["id"] for r in everything[:LIST_MAX]]
        shown = {i for ids in lists.values() for i in ids}

        connection = str(self.server.get("connection_status") or "connected")
        if any(r["down"] > 0 for r in groups["downloading"]):
            activity = "downloading"
        elif up > 0:
            activity = "seeding"
        else:
            activity = "idle"
        return {
            "available": True,
            "stale": False,
            "reason": "",
            "error": "",
            "activity": activity,
            "connection": connection,
            "alt_speed": bool(self.server.get("use_alt_speed_limits")),
            "down": down,
            "up": up,
            "down_history": self.down,
            "up_history": self.up,
            "interval": self.interval,
            "free": float(self.server.get("free_space_on_disk") or 0),
            "counts": {"downloading": len(groups["downloading"]), "seeding": len(groups["seeding"]),
                       "problems": len(groups["problems"]), "all": len(rows)},
            "lists": lists,
            "torrents": {r["id"]: r for r in rows if r["id"] in shown},
        }

    # ------------------------------------------------------------- commands

    async def command(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        if action != "alt_speed":
            raise NotImplementedError
        if self.client is None:
            return {"ok": False, "error": "qBittorrent is not set up"}
        try:
            await self._call("POST", "/transfer/toggleSpeedLimitsMode")
        except (httpx.HTTPError, LoginError) as exc:
            return {"ok": False, "error": _reason(exc)}
        await self.emit(await self.refresh())
        return {"ok": True}
