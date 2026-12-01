"""Tautulli: what Plex is playing right now, and what was played last.

Two Tautulli API calls (`get_activity`, `get_history`), the key in the
`X-Api-Key` header. Activity is asked every few seconds for progress and
bandwidth; history only every `HISTORY_EVERY` seconds, and at once when a
stream ends, since that is when it changes.

Posters: Tautulli serves them through `pms_image_proxy`, which wants the API
key, and the tile should never hold the key. So the module fetches each
poster once into the dashboard's cache folder and hands the tile a
`file://` address; the kiosk runs on this same machine and reads it there.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
import time
from pathlib import Path
from typing import Any, ClassVar

import httpx
from loguru import logger

from backend.modules.base import Module, SettingField, register_module

NAME = "tautulli"
DEFAULT_URL = "http://localhost:8181"
TIMEOUT = 10.0
#: Seconds between history fetches while nothing ends.
HISTORY_EVERY = 60.0
#: Posters kept on disk; the oldest go first.
CACHE_MAX = 300
POSTER_W, POSTER_H = 160, 240
_STORE_LOCK = threading.Lock()


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "edge-dashboard" / "tautulli-posters"


def _int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _reason(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ConnectError):
        return "cannot connect"
    if isinstance(exc, TautulliError):
        return str(exc)
    return type(exc).__name__


class TautulliError(Exception):
    """Tautulli answered with `result: error`."""


def titles(item: dict[str, Any]) -> tuple[str, str]:
    """The big line and the small line, the way Plex shows them."""
    kind = item.get("media_type")
    if kind == "episode":
        season, episode = _int(item.get("parent_media_index")), _int(item.get("media_index"))
        tag = f"S{season}E{episode}" if season or episode else ""
        return (str(item.get("grandparent_title") or item.get("title") or ""),
                "  ·  ".join(p for p in (tag, str(item.get("title") or "")) if p))
    if kind == "track":
        return (str(item.get("title") or ""),
                "  ·  ".join(p for p in (str(item.get("grandparent_title") or ""),
                                         str(item.get("parent_title") or "")) if p))
    year = str(item.get("year") or "")
    return str(item.get("title") or item.get("full_title") or ""), year


def poster_path(item: dict[str, Any]) -> str:
    """The show's poster for an episode, the album's cover for a track."""
    kind = item.get("media_type")
    if kind == "episode":
        return str(item.get("grandparent_thumb") or item.get("thumb") or "")
    if kind == "track":
        return str(item.get("parent_thumb") or item.get("thumb") or "")
    return str(item.get("thumb") or "")


def distinct(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per person and title, the newest.

    A play that was stopped and resumed is two rows in Tautulli, unless its
    "group history" setting was on when they were written. Here the later one
    stands for both, as watched if either finished it.
    """
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    out = []
    for row in rows:
        who = str(row.get("user_id") or row.get("user") or row.get("friendly_name") or "")
        what = str(row.get("rating_key") or (row.get("full_title") or row.get("title"), row.get("media_index")))
        key = (who, what)
        if key in seen:
            if float(row.get("watched_status") or 0) >= 1:
                seen[key]["watched_status"] = 1
            continue
        seen[key] = row = dict(row)
        out.append(row)
    return out


def decision(item: dict[str, Any]) -> str:
    """direct play, direct stream or transcode."""
    value = str(item.get("transcode_decision") or item.get("stream_video_decision") or "").lower()
    if value == "transcode":
        return "transcode"
    if value in ("copy", "direct stream"):
        return "direct stream"
    return "direct play"


@register_module
class TautulliModule(Module):
    name = NAME
    default_interval = 5.0
    settings_schema: ClassVar[list[SettingField]] = [
        SettingField(key="url", type="text", label_key=f"settings.mod.{NAME}.url",
                     help_key=f"settings.mod.{NAME}.url_help", default=DEFAULT_URL),
        SettingField(key="api_key", type="text", secret=True, default="",
                     label_key=f"settings.mod.{NAME}.api_key",
                     help_key=f"settings.mod.{NAME}.api_key_help"),
        SettingField(key="link_url", type="text", default="",
                     label_key=f"settings.mod.{NAME}.link_url",
                     help_key=f"settings.mod.{NAME}.link_url_help"),
        SettingField(key="history", type="int", default=10, min=0, max=25,
                     label_key=f"settings.mod.{NAME}.history"),
        SettingField(key="verify_ssl", type="bool", default=True,
                     label_key=f"settings.mod.{NAME}.verify_ssl"),
    ]

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.url = str(config.get("url") or DEFAULT_URL).strip().rstrip("/")
        self.api_key = str(config.get("api_key") or "").strip()
        self.history_len = max(0, min(25, int(config.get("history", 10) or 0)))
        #: Where a tap opens a title in the browser; empty: the address above.
        self.link_url = str(config.get("link_url") or "").strip().rstrip("/") or self.url
        self.verify_ssl = bool(config.get("verify_ssl", True))
        self.client: httpx.AsyncClient | None = None
        #: Tests hand in a fake transport here.
        self.transport: httpx.AsyncBaseTransport | None = None
        self.cache = cache_dir()
        self.history: list[dict[str, Any]] = []
        self.history_at = 0.0
        self.session_keys: set[str] = set()
        self.last: dict[str, Any] | None = None
        #: The last get_activity answer, to rebuild the frame when a poster lands.
        self._activity: dict[str, Any] = {}
        self._emit_task: asyncio.Task | None = None
        #: Poster paths being fetched, so a slow one is not asked for twice.
        self._fetching: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

    async def setup(self) -> None:
        self.client = httpx.AsyncClient(
            base_url=f"{self.url}/api/v2", timeout=TIMEOUT, verify=self.verify_ssl,
            headers={"X-Api-Key": self.api_key}, transport=self.transport)

    async def teardown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    async def _cmd(self, cmd: str, **params: Any) -> Any:
        assert self.client is not None
        response = await self.client.get("", params={"cmd": cmd, **params})
        response.raise_for_status()
        body = (response.json() or {}).get("response") or {}
        if body.get("result") != "success":
            raise TautulliError(str(body.get("message") or "error"))
        return body.get("data")

    # ------------------------------------------------------------- posters

    def _poster_file(self, path: str) -> Path:
        digest = hashlib.sha1(path.encode()).hexdigest()[:20]
        return self.cache / f"{digest}.jpg"

    def poster_url(self, path: str) -> str:
        """A file:// address when the poster is on disk; otherwise fetch it for next time."""
        if not path:
            return ""
        target = self._poster_file(path)
        if target.is_file():
            return target.as_uri()
        if path not in self._fetching and self.client is not None:
            self._fetching.add(path)
            task = asyncio.create_task(self._fetch_poster(path, target))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return ""

    async def _fetch_poster(self, path: str, target: Path) -> None:
        try:
            assert self.client is not None
            response = await self.client.get("", params={
                "cmd": "pms_image_proxy", "img": path, "width": POSTER_W, "height": POSTER_H,
                "fallback": "poster"})
            response.raise_for_status()
            if not response.headers.get("content-type", "").startswith("image/"):
                return
            await asyncio.to_thread(self._store, target, response.content)
        except (httpx.HTTPError, OSError) as exc:
            logger.debug(f"tautulli: no poster for {path}: {_reason(exc)}")
            return
        finally:
            self._fetching.discard(path)
        self._poster_arrived()

    def _poster_arrived(self) -> None:
        """Send the new posters soon, as one frame: a fresh tile fetches a dozen at once."""
        if self._emit_task is not None and not self._emit_task.done():
            return

        async def later() -> None:
            await asyncio.sleep(0.3)
            if self.last is not None and self.last.get("available") and not self.last.get("stale"):
                self.last = self._payload(self._activity)
                await self.emit(self.last)

        self._emit_task = asyncio.create_task(later())
        self._tasks.add(self._emit_task)
        self._emit_task.add_done_callback(self._tasks.discard)

    def _store(self, target: Path, data: bytes) -> None:
        # One at a time: posters arrive in parallel threads, and a trim that
        # reads a file's age while another deletes it would stop half done.
        with _STORE_LOCK:
            self.cache.mkdir(parents=True, exist_ok=True)
            draft = target.with_suffix(".part")
            draft.write_bytes(data)
            os.replace(draft, target)
            aged = []
            for path in self.cache.glob("*.jpg"):
                try:
                    aged.append((path.stat().st_mtime, path))
                except FileNotFoundError:
                    continue
            aged.sort()
            for _, old in aged[:-CACHE_MAX]:
                old.unlink(missing_ok=True)

    # ------------------------------------------------------------- reading

    async def poll(self) -> dict[str, Any]:
        if not self.api_key:
            return {"available": False, "reason": "not_configured"}
        return await self.refresh()

    async def refresh(self) -> dict[str, Any]:
        async with self._lock:
            try:
                activity = await self._cmd("get_activity") or {}
                keys = {str(s.get("session_key")) for s in activity.get("sessions") or []}
                # History changes when a stream ends; otherwise once a minute.
                due = time.monotonic() - self.history_at >= HISTORY_EVERY
                if self.history_len and (due or (self.session_keys - keys)):
                    # A few extra: the streams playing now are in the history
                    # too, and they belong in the top half, not in both.
                    data = await self._cmd("get_history", length=self.history_len + 10, grouping=1,
                                           order_column="date", order_dir="desc")
                    rows = [h for h in (data or {}).get("data") or [] if isinstance(h, dict)
                            and not h.get("state") and (h.get("row_id") or h.get("id"))]
                    # Newest end first, which is what "2h ago" counts from.
                    rows.sort(key=lambda h: _int(h.get("stopped") or h.get("date")), reverse=True)
                    self.history = distinct(rows)[:self.history_len]
                    self.history_at = time.monotonic()
                self.session_keys = keys
            except (httpx.HTTPError, TautulliError, ValueError) as exc:
                reason = _reason(exc)
                logger.debug(f"tautulli: {reason}")
                if self.last and self.last.get("available"):
                    self.last = {**self.last, "stale": True, "error": reason}
                else:
                    auth = "apikey" in reason.lower() or reason == "HTTP 401"
                    self.last = {"available": False, "reason": "auth" if auth else "error",
                                 "error": reason}
                return self.last
            self._activity = activity
            self.last = self._payload(activity)
            return self.last

    def _session(self, s: dict[str, Any]) -> dict[str, Any]:
        title, subtitle = titles(s)
        source = str(s.get("video_full_resolution") or "")
        stream = str(s.get("stream_video_full_resolution") or "")
        return {
            "id": str(s.get("session_key") or s.get("session_id") or ""),
            "title": title,
            "subtitle": subtitle,
            "kind": str(s.get("media_type") or ""),
            "user": str(s.get("friendly_name") or s.get("user") or ""),
            "player": str(s.get("player") or ""),
            "product": str(s.get("product") or s.get("platform") or ""),
            "state": str(s.get("state") or "playing"),
            "progress": max(0, min(100, _int(s.get("progress_percent")))),
            "position": _int(s.get("view_offset")) // 1000,
            "duration": _int(s.get("duration")) // 1000,
            "decision": decision(s),
            "video": str(s.get("stream_video_decision") or ""),
            "audio": str(s.get("stream_audio_decision") or ""),
            "source_res": source,
            "stream_res": stream,
            "hw": str(s.get("transcode_hw_encoding")) == "1" or s.get("transcode_hw_encoding") is True,
            "location": str(s.get("location") or ("lan" if str(s.get("local")) == "1" else "wan")),
            "ip": str(s.get("ip_address") or ""),
            "relayed": str(s.get("relayed")) == "1",
            "bandwidth": _int(s.get("bandwidth")),
            "poster": self.poster_url(poster_path(s)),
            "link": self.link(s),
        }

    def _played(self, h: dict[str, Any]) -> dict[str, Any]:
        title, subtitle = titles(h)
        return {
            "id": str(h.get("row_id") or h.get("id") or h.get("reference_id") or ""),
            "title": title,
            "subtitle": subtitle,
            "kind": str(h.get("media_type") or ""),
            "user": str(h.get("friendly_name") or h.get("user") or ""),
            "product": str(h.get("product") or h.get("platform") or ""),
            "when": _int(h.get("stopped") or h.get("date")),
            "percent": _int(h.get("percent_complete")),
            "watched": float(h.get("watched_status") or 0) >= 1,
            "decision": decision(h),
            "poster": self.poster_url(poster_path(h)),
            "link": self.link(h),
        }

    def link(self, item: dict[str, Any]) -> str:
        """Tautulli's page for the title; its home page when the item has no key."""
        key = _int(item.get("rating_key"))
        return f"{self.link_url}/info?rating_key={key}" if key else f"{self.link_url}/home"

    def _payload(self, activity: dict[str, Any]) -> dict[str, Any]:
        sessions = [self._session(s) for s in activity.get("sessions") or [] if isinstance(s, dict)]
        return {
            "available": True,
            "stale": False,
            "reason": "",
            "error": "",
            "count": len(sessions),
            "bandwidth": _int(activity.get("total_bandwidth")),
            "lan_bandwidth": _int(activity.get("lan_bandwidth")),
            "wan_bandwidth": _int(activity.get("wan_bandwidth")),
            "transcodes": sum(1 for s in sessions if s["decision"] == "transcode"),
            "sessions": sessions,
            "history": [self._played(h) for h in self.history],
        }
