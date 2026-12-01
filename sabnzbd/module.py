"""SABnzbd: what is downloading, how fast, how long, and what is being unpacked.

Reads SABnzbd's API (`mode=queue` and `mode=history`). The queue gives the
downloads with their progress and time left; the history gives what comes
after, the jobs being verified, repaired or extracted, and the last ones that
finished or failed.

It asks every couple of seconds while something moves, and only every
`IDLE_EVERY` seconds while SABnzbd sits idle, so a quiet server is not asked
the same question all day. The tile's pause button reaches `command()`.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, ClassVar

import httpx
from loguru import logger

from backend.modules.base import Module, SettingField, register_module

NAME = "sabnzbd"
DEFAULT_URL = "http://localhost:8080"
TIMEOUT = 10.0
#: Seconds between questions while nothing is downloading or being unpacked.
#: A queue request takes a few dozen milliseconds, so this mostly decides how
#: soon a new download shows up. With the 2 second tick, 3 means every other
#: tick: a new download appears within about 4 seconds.
IDLE_EVERY = 3.0
#: Speed samples kept for the curve.
SAMPLES = 60
#: History states that mean "still working on it", not finished.
WORKING = ("Queued", "Verifying", "Repairing", "Fetching", "Extracting", "Moving", "Running")


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _seconds(text: Any) -> int | None:
    """SABnzbd's `1:02:05:23`, `2:05:23` or `0:42` as seconds; None when unknown."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        parts = [int(p) for p in text.strip().split(":")]
    except ValueError:
        return None
    total = 0
    for part, unit in zip(reversed(parts), (1, 60, 3600, 86400)):
        total += part * unit
    return total


def _reason(exc: Exception) -> str:
    """A readable cause that never carries the URL, which holds the API key."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ConnectError):
        return "cannot connect"
    if isinstance(exc, SabError):
        return str(exc)
    return type(exc).__name__


class SabError(Exception):
    """SABnzbd answered, but with an error of its own (a wrong key, say)."""


@register_module
class SabnzbdModule(Module):
    name = NAME
    default_interval = 2.0
    settings_schema: ClassVar[list[SettingField]] = [
        SettingField(key="url", type="text", label_key=f"settings.mod.{NAME}.url",
                     help_key=f"settings.mod.{NAME}.url_help", default=DEFAULT_URL),
        SettingField(key="api_key", type="text", secret=True, default="",
                     label_key=f"settings.mod.{NAME}.api_key",
                     help_key=f"settings.mod.{NAME}.api_key_help"),
        SettingField(key="finished", type="int", default=3, min=0, max=10,
                     label_key=f"settings.mod.{NAME}.finished",
                     help_key=f"settings.mod.{NAME}.finished_help"),
        SettingField(key="verify_ssl", type="bool", default=True,
                     label_key=f"settings.mod.{NAME}.verify_ssl"),
    ]

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.url = str(config.get("url") or DEFAULT_URL).strip().rstrip("/")
        self.api_key = str(config.get("api_key") or "").strip()
        self.finished = max(0, min(10, int(config.get("finished", 3) or 0)))
        self.verify_ssl = bool(config.get("verify_ssl", True))
        self.client: httpx.AsyncClient | None = None
        #: Tests hand in a fake transport here.
        self.transport: httpx.AsyncBaseTransport | None = None
        self.speeds: list[float] = []
        self.last: dict[str, Any] | None = None
        self.last_fetch = 0.0
        self._lock = asyncio.Lock()

    async def setup(self) -> None:
        self.client = httpx.AsyncClient(timeout=TIMEOUT, verify=self.verify_ssl,
                                        transport=self.transport)

    async def teardown(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    # ------------------------------------------------------------- reading

    async def _api(self, mode: str, **params: Any) -> dict[str, Any]:
        assert self.client is not None
        response = await self.client.get(f"{self.url}/api", params={
            "mode": mode, "output": "json", "apikey": self.api_key, **params})
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and data.get("status") is False:
            raise SabError(str(data.get("error") or "refused"))
        return data

    def _busy(self) -> bool:
        """Something is moving. An unreachable server counts as idle, so it
        is asked again at the slow pace, not every two seconds."""
        last = self.last or {}
        return bool(last.get("items") or last.get("processing"))

    async def poll(self) -> dict[str, Any]:
        if not self.api_key:
            return {"available": False, "reason": "not_configured"}
        # Idle: ask again only now and then; the unchanged answer is not resent.
        if self.last is not None and not self._busy() and time.monotonic() - self.last_fetch < IDLE_EVERY:
            return self.last
        return await self.refresh()

    async def refresh(self) -> dict[str, Any]:
        async with self._lock:
            try:
                queue, history = await asyncio.gather(
                    self._api("queue", limit=20),
                    self._api("history", limit=max(10, self.finished + 10)))
            except (httpx.HTTPError, SabError, ValueError) as exc:
                reason = _reason(exc)
                logger.info(f"sabnzbd: {reason}")
                if self.last and self.last.get("available"):
                    # The last picture stays, marked, for a short outage.
                    self.last = {**self.last, "stale": True, "error": reason}
                else:
                    auth = "key" in reason.lower()
                    self.last = {"available": False, "reason": "auth" if auth else "error",
                                 "error": reason}
                self.last_fetch = time.monotonic()
                return self.last
            self.last = self._payload(queue.get("queue") or {}, history.get("history") or {})
            self.last_fetch = time.monotonic()
            return self.last

    def _payload(self, queue: dict[str, Any], history: dict[str, Any]) -> dict[str, Any]:
        paused = bool(queue.get("paused"))
        speed = 0.0 if paused else _float(queue.get("kbpersec")) * 1024
        self.speeds = (self.speeds + [speed])[-SAMPLES:]

        items = []
        for slot in queue.get("slots") or []:
            if not isinstance(slot, dict):
                continue
            items.append({
                "id": str(slot.get("nzo_id") or ""),
                "name": str(slot.get("filename") or "?"),
                "status": str(slot.get("status") or ""),
                "percent": max(0.0, min(100.0, _float(slot.get("percentage")))),
                "size_mb": _float(slot.get("mb")),
                "left_mb": _float(slot.get("mbleft")),
                "eta": _seconds(slot.get("timeleft")),
                "category": str(slot.get("cat") or ""),
            })

        processing, finished = [], []
        for slot in history.get("slots") or []:
            if not isinstance(slot, dict):
                continue
            status = str(slot.get("status") or "")
            entry = {
                "id": str(slot.get("nzo_id") or ""),
                "name": str(slot.get("name") or "?"),
                "status": status,
                "size_mb": _float(slot.get("bytes")) / 1048576,
                "category": str(slot.get("category") or ""),
            }
            if status in WORKING:
                processing.append({**entry, "action": str(slot.get("action_line") or "")})
            elif len(finished) < self.finished:
                finished.append({**entry, "completed": int(_float(slot.get("completed"))),
                                 "error": str(slot.get("fail_message") or "")})

        status = "Paused" if paused else ("Downloading" if speed > 0 or items else "Idle")
        if not paused and items and speed == 0:
            # Queued but not moving: waiting for a server, a slot, or a fetch.
            status = "Waiting"
        return {
            "available": True,
            "stale": False,
            "reason": "",
            "error": "",
            "status": status,
            "paused": paused,
            "speed": speed,
            "speeds": self.speeds,
            "interval": self.interval,
            "eta": None if paused else _seconds(queue.get("timeleft")),
            "left_mb": _float(queue.get("mbleft")),
            "total_mb": _float(queue.get("mb")),
            "count": int(_float(queue.get("noofslots_total") or queue.get("noofslots") or len(items))),
            "items": items,
            "processing": processing,
            "finished": finished,
        }

    # ------------------------------------------------------------- commands

    async def command(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        if action not in ("pause", "resume", "delete"):
            raise NotImplementedError
        if not self.api_key or self.client is None:
            return {"ok": False, "error": "SABnzbd is not set up"}
        try:
            if action == "delete":
                # Only a download the tile shows, and its partial files with it.
                job = str(args.get("id") or "")
                if job not in {i["id"] for i in (self.last or {}).get("items") or []}:
                    return {"ok": False, "error": "not in the queue"}
                await self._api("queue", name="delete", value=job, del_files=1)
            else:
                await self._api(action)
        except (httpx.HTTPError, SabError, ValueError) as exc:
            return {"ok": False, "error": _reason(exc)}
        await self.emit(await self.refresh())
        return {"ok": True}
