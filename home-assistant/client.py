"""One WebSocket connection to Home Assistant, kept open and kept current.

Home Assistant pushes every state change over its WebSocket API, so a tap on
a wall switch reaches the tile within a moment instead of on the next poll.
The client holds what the widget needs: the areas, which light sits in which
area, and the current state of every light and camera. Everything else that
crosses the socket is dropped on arrival.

The connection reconnects on its own with a growing pause. A refused token
waits longer, since retrying it quickly cannot help.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import ssl
from collections.abc import Callable
from typing import Any

from loguru import logger
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

#: The entity domains the widget shows. Everything else is ignored.
DOMAINS = ("light", "camera")

#: Registry changes that alter which light belongs to which room.
REGISTRY_EVENTS = (
    "area_registry_updated",
    "device_registry_updated",
    "entity_registry_updated",
)

#: Seconds between reconnect attempts: start, ceiling, and after a bad token.
RETRY_START = 2.0
RETRY_MAX = 60.0
RETRY_AUTH = 300.0

#: How long a request may take before it counts as lost.
REQUEST_TIMEOUT = 15.0


class HomeAssistantError(Exception):
    """Home Assistant answered, but not with what was asked for."""


class AuthError(HomeAssistantError):
    """The token was refused."""


def websocket_url(base_url: str) -> str:
    """`http://host:8123` becomes `ws://host:8123/api/websocket`."""
    base = base_url.strip().rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    elif not base.startswith(("ws://", "wss://")):
        base = "ws://" + base
    return base + "/api/websocket"


def _domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0]


class HomeAssistant:
    """The live picture of one Home Assistant instance.

    `on_change` is called (without arguments, from the event loop) whenever
    something the widget shows has changed: a state, the registries, or the
    connection itself.
    """

    def __init__(self, base_url: str, token: str, verify_ssl: bool,
                 on_change: Callable[[], None]) -> None:
        self.url = websocket_url(base_url)
        self.token = token
        self.verify_ssl = verify_ssl
        self.on_change = on_change

        self.connected = False
        #: Why the last attempt failed: "", "auth", or a readable message.
        self.error = ""
        self.auth_failed = False
        #: True once states have arrived at least once.
        self.loaded = False

        #: area_id -> area name
        self.areas: dict[str, str] = {}
        #: entity_id -> area_id, resolved through the device where needed
        self.entity_area: dict[str, str] = {}
        #: entity ids hidden in Home Assistant, left out the same way
        self.hidden: set[str] = set()
        #: entity_id -> {"state": ..., "attributes": {...}} for DOMAINS only
        self.states: dict[str, dict[str, Any]] = {}

        self._ws: ClientConnection | None = None
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._registry_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------- lifecycle

    async def run(self) -> None:
        """Connect, stay connected, reconnect. Runs until cancelled."""
        delay = RETRY_START
        while True:
            try:
                await self._session()
                delay = RETRY_START
            except asyncio.CancelledError:
                raise
            except AuthError as exc:
                self.auth_failed = True
                self.error = "auth"
                logger.warning(f"home-assistant: token refused ({exc}); retrying in {RETRY_AUTH:.0f}s")
                self._lost()
                await asyncio.sleep(RETRY_AUTH)
                continue
            except (OSError, WebSocketException, HomeAssistantError, asyncio.TimeoutError,
                    ValueError) as exc:
                self.error = str(exc) or type(exc).__name__
                logger.info(f"home-assistant: connection lost ({self.error}); retrying in {delay:.0f}s")
            self._lost()
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX)

    async def close(self) -> None:
        """Say goodbye properly, so Home Assistant logs no aborted connection."""
        ws = self._ws
        if ws is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(), 3)

    def _lost(self) -> None:
        was = self.connected
        self.connected = False
        self._ws = None
        for future in self._pending.values():
            if not future.done():
                future.set_exception(HomeAssistantError("connection closed"))
        self._pending.clear()
        if was or self.error:
            self.on_change()

    async def _session(self) -> None:
        context: ssl.SSLContext | None = None
        if self.url.startswith("wss://"):
            context = ssl.create_default_context()
            if not self.verify_ssl:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE

        # Registry and state dumps of a large installation run to megabytes.
        async with connect(self.url, ssl=context, max_size=None, open_timeout=10,
                           ping_interval=30, ping_timeout=20) as ws:
            await self._authenticate(ws)
            self._ws = ws
            self._next_id = 1
            reader = asyncio.create_task(self._read(ws))
            try:
                # Subscribe before loading: a change in between then arrives
                # as an event and is not lost in the gap.
                await self._request({"type": "subscribe_events", "event_type": "state_changed"})
                for event in REGISTRY_EVENTS:
                    await self._request({"type": "subscribe_events", "event_type": event})
                await self._load()
                self.connected = True
                self.error = ""
                self.auth_failed = False
                logger.info(f"home-assistant: connected, {len(self.areas)} area(s), "
                            f"{sum(1 for e in self.states if _domain(e) == 'light')} light(s), "
                            f"{sum(1 for e in self.states if _domain(e) == 'camera')} camera(s)")
                self.on_change()
                await reader
            finally:
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await reader
                if self._registry_task is not None:
                    self._registry_task.cancel()
                    self._registry_task = None

    async def _authenticate(self, ws: ClientConnection) -> None:
        hello = json.loads(await asyncio.wait_for(ws.recv(), REQUEST_TIMEOUT))
        if hello.get("type") != "auth_required":
            raise HomeAssistantError(f"unexpected greeting: {hello.get('type')}")
        await ws.send(json.dumps({"type": "auth", "access_token": self.token}))
        answer = json.loads(await asyncio.wait_for(ws.recv(), REQUEST_TIMEOUT))
        if answer.get("type") == "auth_invalid":
            raise AuthError(answer.get("message") or "invalid token")
        if answer.get("type") != "auth_ok":
            raise HomeAssistantError(f"unexpected auth answer: {answer.get('type')}")

    # ------------------------------------------------------------- requests

    async def _request(self, message: dict[str, Any]) -> Any:
        """Send one command and wait for its result."""
        ws = self._ws
        if ws is None:
            raise HomeAssistantError("not connected")
        msg_id = self._next_id
        self._next_id += 1
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = future
        try:
            await ws.send(json.dumps({**message, "id": msg_id}))
            return await asyncio.wait_for(future, REQUEST_TIMEOUT)
        finally:
            self._pending.pop(msg_id, None)

    async def call_service(self, domain: str, service: str, entity_ids: list[str],
                           data: dict[str, Any] | None = None) -> None:
        """Run a service on some entities, e.g. `light.turn_off`."""
        message: dict[str, Any] = {
            "type": "call_service",
            "domain": domain,
            "service": service,
            "target": {"entity_id": entity_ids},
        }
        if data:
            message["service_data"] = data
        await self._request(message)

    async def _read(self, ws: ClientConnection) -> None:
        async for raw in ws:
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            # Home Assistant may batch several messages into one frame.
            for item in message if isinstance(message, list) else [message]:
                self._dispatch(item)

    def _dispatch(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == "result":
            future = self._pending.get(message.get("id", -1))
            if future is None or future.done():
                return
            if message.get("success"):
                future.set_result(message.get("result"))
            else:
                error = message.get("error") or {}
                future.set_exception(HomeAssistantError(
                    error.get("message") or error.get("code") or "request failed"))
        elif kind == "event":
            event = message.get("event") or {}
            event_type = event.get("event_type")
            if event_type == "state_changed":
                self._state_changed(event.get("data") or {})
            elif event_type in REGISTRY_EVENTS:
                self._schedule_registry_reload()

    # ------------------------------------------------------------- state

    async def _load(self) -> None:
        """Fetch registries and states, the picture the events then patch."""
        await self._load_registries()
        states = await self._request({"type": "get_states"}) or []
        self.states = {
            s["entity_id"]: {"state": s.get("state"), "attributes": s.get("attributes") or {}}
            for s in states
            if isinstance(s, dict) and _domain(str(s.get("entity_id", ""))) in DOMAINS
        }
        self.loaded = True

    async def _load_registries(self) -> None:
        areas = await self._request({"type": "config/area_registry/list"}) or []
        devices = await self._request({"type": "config/device_registry/list"}) or []
        entities = await self._request({"type": "config/entity_registry/list"}) or []

        self.areas = {a["area_id"]: a.get("name") or a["area_id"]
                      for a in areas if isinstance(a, dict) and a.get("area_id")}
        device_area = {d["id"]: d.get("area_id")
                       for d in devices if isinstance(d, dict) and d.get("id")}
        entity_area: dict[str, str] = {}
        hidden: set[str] = set()
        for entry in entities:
            if not isinstance(entry, dict):
                continue
            entity_id = str(entry.get("entity_id", ""))
            if _domain(entity_id) not in DOMAINS:
                continue
            if entry.get("hidden_by") or entry.get("disabled_by"):
                hidden.add(entity_id)
            # An entity's own area wins; otherwise it lives where its device does.
            area = entry.get("area_id") or device_area.get(entry.get("device_id") or "")
            if area:
                entity_area[entity_id] = area
        self.entity_area = entity_area
        self.hidden = hidden

    def _state_changed(self, data: dict[str, Any]) -> None:
        entity_id = str(data.get("entity_id", ""))
        if _domain(entity_id) not in DOMAINS:
            return
        new = data.get("new_state")
        if new is None:
            if self.states.pop(entity_id, None) is not None:
                self.on_change()
            return
        self.states[entity_id] = {"state": new.get("state"),
                                  "attributes": new.get("attributes") or {}}
        self.on_change()

    def _schedule_registry_reload(self) -> None:
        """Reload the registries once a burst of registry events has passed."""
        if self._registry_task is not None and not self._registry_task.done():
            self._registry_task.cancel()

        async def reload() -> None:
            await asyncio.sleep(1.0)
            try:
                await self._load_registries()
            except (HomeAssistantError, asyncio.TimeoutError) as exc:
                logger.info(f"home-assistant: registry reload failed: {exc}")
                return
            self.on_change()

        self._registry_task = asyncio.create_task(reload())
