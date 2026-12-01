"""Seerr (or Overseerr, or Jellyseerr): the requests, their state, and approving them.

The three share one API (`/api/v1`, key in `X-Api-Key`). A request carries
the TMDB id but not the title or poster, so those are looked up once per
title and kept for as long as the module lives.

Two lists go out: the latest requests of any state, and every pending one,
so the tile's "pending" filter is complete even when older requests wait
further back than the latest few. Approving and declining reach
`command()`; the lists are fetched again at once so the tile shows the
result without waiting for the next poll.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any, ClassVar

import httpx
from loguru import logger

from backend.modules.base import Module, SettingField, register_module

NAME = "seerr"
DEFAULT_URL = "http://localhost:5055"
TIMEOUT = 10.0
POSTER = "https://image.tmdb.org/t/p/w154"
#: Pending requests fetched at most; a queue longer than that is a different problem.
PENDING_MAX = 50

# Seerr's numbers, from its MediaRequestStatus and MediaStatus.
REQUEST_STATUS = {1: "pending", 2: "approved", 3: "declined", 4: "failed", 5: "completed"}
MEDIA_STATUS = {2: "processing", 3: "processing", 4: "partial", 5: "available",
                6: "blocklisted", 7: "deleted"}


def _epoch(text: Any) -> float | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _reason(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ConnectError):
        return "cannot connect"
    return type(exc).__name__


def state_of(request: dict[str, Any]) -> str:
    """One word for where a request stands, the way Seerr's own list puts it."""
    status = REQUEST_STATUS.get(request.get("status"), "")
    if status in ("pending", "declined", "failed"):
        return status
    media = request.get("media") or {}
    media_status = media.get("status4k" if request.get("is4k") else "status")
    state = MEDIA_STATUS.get(media_status, "approved")
    if state == "processing" and _downloads(request):
        return "downloading"
    return state


def _downloads(request: dict[str, Any]) -> list[dict[str, Any]]:
    media = request.get("media") or {}
    items = media.get("downloadStatus4k" if request.get("is4k") else "downloadStatus") or []
    return [d for d in items if isinstance(d, dict)]


def progress_of(request: dict[str, Any]) -> tuple[float | None, float | None]:
    """Percent done and seconds left over all of a request's downloads."""
    items = _downloads(request)
    size = sum(float(d.get("size") or 0) for d in items)
    left = sum(float(d.get("sizeLeft") or 0) for d in items)
    if not items or size <= 0:
        return None, None
    ends = [_epoch(d.get("estimatedCompletionTime")) for d in items]
    ends = [e for e in ends if e]
    eta = max(0.0, max(ends) - time.time()) if ends else None
    return round(100 * (size - left) / size, 1), eta


@register_module
class SeerrModule(Module):
    name = NAME
    default_interval = 30.0
    settings_schema: ClassVar[list[SettingField]] = [
        SettingField(key="url", type="text", label_key=f"settings.mod.{NAME}.url",
                     help_key=f"settings.mod.{NAME}.url_help", default=DEFAULT_URL),
        SettingField(key="api_key", type="text", secret=True, default="",
                     label_key=f"settings.mod.{NAME}.api_key",
                     help_key=f"settings.mod.{NAME}.api_key_help"),
        SettingField(key="link_url", type="text", default="",
                     label_key=f"settings.mod.{NAME}.link_url",
                     help_key=f"settings.mod.{NAME}.link_url_help"),
        SettingField(key="take", type="int", default=20, min=5, max=50,
                     label_key=f"settings.mod.{NAME}.take",
                     help_key=f"settings.mod.{NAME}.take_help"),
        SettingField(key="verify_ssl", type="bool", default=True,
                     label_key=f"settings.mod.{NAME}.verify_ssl"),
    ]

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.url = str(config.get("url") or DEFAULT_URL).strip().rstrip("/")
        self.api_key = str(config.get("api_key") or "").strip()
        self.take = max(5, min(50, int(config.get("take", 20) or 20)))
        #: Where a tap opens a request in the browser; empty: Seerr's own
        #: Application URL, else the address the module talks to.
        self.link_url = str(config.get("link_url") or "").strip().rstrip("/")
        self.app_url: str | None = None
        self.verify_ssl = bool(config.get("verify_ssl", True))
        self.client: httpx.AsyncClient | None = None
        #: Tests hand in a fake transport here.
        self.transport: httpx.AsyncBaseTransport | None = None
        #: (media type, tmdb id) -> {"title", "year", "poster"}
        self.titles: dict[tuple[str, int], dict[str, Any]] = {}
        self.last: dict[str, Any] | None = None
        self._lock = asyncio.Lock()

    async def setup(self) -> None:
        self.client = httpx.AsyncClient(
            base_url=f"{self.url}/api/v1", timeout=TIMEOUT, verify=self.verify_ssl,
            headers={"X-Api-Key": self.api_key, "Accept": "application/json"},
            transport=self.transport)

    async def teardown(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    async def _get(self, path: str, **params: Any) -> Any:
        assert self.client is not None
        response = await self.client.get(path, params=params or None)
        response.raise_for_status()
        return response.json()

    # ------------------------------------------------------------- reading

    async def poll(self) -> dict[str, Any]:
        if not self.api_key:
            return {"available": False, "reason": "not_configured"}
        return await self.refresh()

    async def refresh(self) -> dict[str, Any]:
        async with self._lock:
            try:
                latest, pending, counts = await asyncio.gather(
                    self._get("/request", take=self.take, skip=0, filter="all", sort="added"),
                    self._get("/request", take=PENDING_MAX, skip=0, filter="pending", sort="added"),
                    self._get("/request/count"))
                raw = [r for r in (latest.get("results") or []) + (pending.get("results") or [])
                       if isinstance(r, dict)]
                await self._load_titles(raw)
                await self._load_app_url()
            except (httpx.HTTPError, ValueError) as exc:
                reason = _reason(exc)
                logger.info(f"seerr: {reason}")
                if self.last and self.last.get("available"):
                    self.last = {**self.last, "stale": True, "error": reason}
                else:
                    auth = reason in ("HTTP 401", "HTTP 403")
                    self.last = {"available": False, "reason": "auth" if auth else "error",
                                 "error": reason}
                return self.last
            self.last = {
                "available": True,
                "stale": False,
                "reason": "",
                "error": "",
                "base_url": self.url,
                "counts": {key: int(counts.get(key) or 0) for key in
                           ("total", "pending", "approved", "processing", "available", "declined")},
                "requests": [self._request(r) for r in latest.get("results") or [] if isinstance(r, dict)],
                "pending": [self._request(r) for r in pending.get("results") or []
                            if isinstance(r, dict) and r.get("status") == 1],
            }
            return self.last

    async def _load_app_url(self) -> None:
        """Seerr's public address (Settings, General, Application URL), asked once."""
        if self.app_url is not None or self.link_url:
            return
        try:
            data = await self._get("/settings/main")
            self.app_url = str(data.get("applicationUrl") or "").strip().rstrip("/")
        except (httpx.HTTPError, ValueError, AttributeError):
            # A key without admin rights cannot read settings: use the address we have.
            self.app_url = ""

    def link_base(self) -> str:
        return self.link_url or self.app_url or self.url

    async def _load_titles(self, requests: list[dict[str, Any]]) -> None:
        """Title, year and poster for each new TMDB id, a few at a time."""
        wanted = set()
        for request in requests:
            media = request.get("media") or {}
            kind = media.get("mediaType") or request.get("type")
            tmdb = media.get("tmdbId")
            if kind in ("movie", "tv") and isinstance(tmdb, int) and (kind, tmdb) not in self.titles:
                wanted.add((kind, tmdb))
        gate = asyncio.Semaphore(4)

        async def one(kind: str, tmdb: int) -> None:
            async with gate:
                try:
                    data = await self._get(f"/{kind}/{tmdb}")
                except (httpx.HTTPError, ValueError) as exc:
                    # Not kept: the next poll tries again.
                    logger.debug(f"seerr: no details for {kind} {tmdb}: {_reason(exc)}")
                    return
            date = str(data.get("releaseDate") or data.get("firstAirDate") or "")
            poster = data.get("posterPath") or ""
            self.titles[(kind, tmdb)] = {
                "title": str(data.get("title") or data.get("name") or ""),
                "year": date[:4] if len(date) >= 4 else "",
                "poster": f"{POSTER}{poster}" if poster else "",
            }

        await asyncio.gather(*(one(kind, tmdb) for kind, tmdb in wanted))

    def _request(self, request: dict[str, Any]) -> dict[str, Any]:
        media = request.get("media") or {}
        kind = media.get("mediaType") or request.get("type") or "movie"
        tmdb = media.get("tmdbId")
        info = self.titles.get((kind, tmdb), {})
        user = request.get("requestedBy") or {}
        percent, eta = progress_of(request)
        seasons = sorted(s.get("seasonNumber") for s in request.get("seasons") or []
                         if isinstance(s, dict) and isinstance(s.get("seasonNumber"), int))
        return {
            "id": request.get("id"),
            "title": info.get("title") or f"TMDB {tmdb}",
            "year": info.get("year", ""),
            "poster": info.get("poster", ""),
            "type": kind,
            "seasons": seasons,
            "is4k": bool(request.get("is4k")),
            "state": state_of(request),
            "requested_by": str(user.get("displayName") or user.get("plexUsername")
                                or user.get("username") or user.get("email") or ""),
            "created": _epoch(request.get("createdAt")),
            "progress": percent,
            "eta": eta,
            "link": f"{self.link_base()}/{kind}/{tmdb}" if isinstance(tmdb, int) else "",
        }

    # ------------------------------------------------------------- commands

    async def command(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        if action not in ("approve", "decline"):
            raise NotImplementedError
        if not self.api_key or self.client is None:
            return {"ok": False, "error": "Seerr is not set up"}
        request_id = args.get("id")
        if isinstance(request_id, bool) or not isinstance(request_id, int):
            return {"ok": False, "error": "no request given"}
        pending = {r["id"] for r in (self.last or {}).get("pending") or []}
        if request_id not in pending:
            return {"ok": False, "error": "that request is not pending"}
        try:
            response = await self.client.post(f"/request/{request_id}/{action}")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            return {"ok": False, "error": _reason(exc)}
        logger.info(f"seerr: {action}d request {request_id}")
        await self.emit(await self.refresh())
        return {"ok": True}
