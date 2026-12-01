"""Home Assistant: the lights of a room and the picture of a camera.

The module keeps one WebSocket open to Home Assistant (see `client.py`) and
pushes a new frame whenever a light or camera changes there. Each tile picks
what it shows in the layout editor, a room or a camera, from the `choices`
this module reports; the same payload feeds every tile.

Taps come back through `command()`: `light` switches one light, `room`
switches every light shown for a room, `brightness` sets a list of lights
to one level while a finger drags across a button or the room switch, and
`color` gives a list of lights one colour or one white from the palette.

The palette is a plugin setting, one entry per line: a colour as `#RRGGBB`
or a white as a colour temperature, `2700K`. A light gets only what it can
show, going by the colour modes Home Assistant reports for it: a colour
needs one of the colour modes, a white needs `color_temp` or a colour mode
(Home Assistant turns a temperature into a colour for a light without
whites of its own). Lights that can do neither get no colour button.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
from typing import Any, ClassVar

from loguru import logger

from backend.modules.base import Module, SettingField, register_module

from .client import HomeAssistant, HomeAssistantError

NAME = "home-assistant"
DEFAULT_URL = "http://homeassistant.local:8123"

#: Lights that belong to no area are offered as a room of their own.
UNASSIGNED = "_unassigned"

#: A burst of changes (a room switching off light by light) goes out as one frame.
EMIT_DELAY = 0.15

#: Colour modes that take any colour. `color_temp` takes whites only.
COLOR_MODES = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww"})

#: Until the plugin settings say otherwise: warm white, cool white, red, blue, green.
DEFAULT_COLORS = ["2700K", "6500K", "#FF0000", "#0000FF", "#00FF00"]
MAX_COLORS = 16
KELVIN_MIN, KELVIN_MAX = 1000, 12000

_HEX = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_KELVIN = re.compile(r"^(\d{3,5})\s*[kK]?$")


def _percent(brightness: Any) -> int | None:
    """Home Assistant's 0..255 as a percentage, None when it has none."""
    if not isinstance(brightness, (int, float)):
        return None
    return max(1, round(brightness * 100 / 255)) if brightness > 0 else 0


def _dimmable(attributes: dict[str, Any]) -> bool:
    """Whether a light takes a brightness, going by its colour modes."""
    modes = attributes.get("supported_color_modes")
    if isinstance(modes, list) and modes:
        return any(mode not in ("onoff", "unknown") for mode in modes)
    # An integration without colour modes: a brightness value gives it away.
    return isinstance(attributes.get("brightness"), (int, float))


def _color_support(attributes: dict[str, Any]) -> tuple[bool, bool]:
    """(takes colours, takes whites), going by the light's colour modes."""
    modes = attributes.get("supported_color_modes")
    if not isinstance(modes, list):
        return False, False
    colors = any(mode in COLOR_MODES for mode in modes)
    return colors, colors or "color_temp" in modes


def _number(value: Any) -> float | None:
    """A JSON number, never a bool."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def kelvin_rgb(kelvin: float) -> tuple[int, int, int]:
    """Roughly what a white of this temperature looks like, for its swatch."""
    t = kelvin / 100
    if t <= 66:
        red = 255.0
        green = 99.4708025861 * math.log(t) - 161.1195681661
    else:
        red = 329.698727446 * (t - 60) ** -0.1332047592
        green = 288.1221695283 * (t - 60) ** -0.0755148492
    if t >= 66:
        blue = 255.0
    elif t <= 19:
        blue = 0.0
    else:
        blue = 138.5177312231 * math.log(t - 10) - 305.0447927307
    return tuple(max(0, min(255, round(c))) for c in (red, green, blue))  # type: ignore[return-value]


def parse_color(entry: Any) -> dict[str, Any] | None:
    """One palette entry: `#RRGGBB` (or `#RGB`, `#` optional) or `2700K`. None if neither.

    A leading `#` always means a colour, and bare digits a temperature, so
    `#123` is a colour and `2700` a white.
    """
    text = str(entry).strip()
    kelvin = None if text.startswith("#") else _KELVIN.match(text)
    if kelvin:
        value = int(kelvin.group(1))
        if not KELVIN_MIN <= value <= KELVIN_MAX:
            return None
        r, g, b = kelvin_rgb(value)
        return {"kind": "kelvin", "kelvin": value, "swatch": f"#{r:02x}{g:02x}{b:02x}",
                "label": f"{value}K"}
    match = _HEX.match(text)
    if not match:
        return None
    digits = match.group(1).lower()
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    rgb = [int(digits[i:i + 2], 16) for i in (0, 2, 4)]
    return {"kind": "rgb", "rgb": rgb, "swatch": f"#{digits}", "label": ""}


def parse_palette(value: Any) -> list[dict[str, Any]]:
    """The palette setting as swatches; the defaults when nothing in it is usable."""
    if isinstance(value, str):
        value = re.split(r"[,\n]", value)
    swatches: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(value, list):
        for entry in value:
            swatch = parse_color(entry)
            if swatch is None:
                if str(entry).strip():
                    logger.warning("home-assistant: ignoring palette entry {!r}", entry)
                continue
            key = swatch["label"] or swatch["swatch"]
            if key in seen:
                continue
            seen.add(key)
            swatches.append(swatch)
            if len(swatches) == MAX_COLORS:
                break
    if swatches:
        return swatches
    return [swatch for entry in DEFAULT_COLORS if (swatch := parse_color(entry))]


def _short_name(name: str, area: str) -> str:
    """'Living Room Lamp' in the room 'Living Room' reads as 'Lamp'."""
    if area and name.lower().startswith(area.lower() + " ") and len(name) > len(area) + 1:
        return name[len(area) + 1:]
    return name


@register_module
class HomeAssistantModule(Module):
    name = NAME
    default_interval = 30.0
    settings_schema: ClassVar[list[SettingField]] = [
        SettingField(
            key="url",
            type="text",
            label_key=f"settings.mod.{NAME}.url",
            help_key=f"settings.mod.{NAME}.url_help",
            default=DEFAULT_URL,
        ),
        SettingField(
            key="token",
            type="text",
            label_key=f"settings.mod.{NAME}.token",
            help_key=f"settings.mod.{NAME}.token_help",
            default="",
            secret=True,
        ),
        SettingField(
            key="verify_ssl",
            type="bool",
            label_key=f"settings.mod.{NAME}.verify_ssl",
            help_key=f"settings.mod.{NAME}.verify_ssl_help",
            default=True,
        ),
        SettingField(
            key="colors",
            type="list",
            label_key=f"settings.mod.{NAME}.colors",
            help_key=f"settings.mod.{NAME}.colors_help",
            default=list(DEFAULT_COLORS),
        ),
    ]

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.url = str(config.get("url") or DEFAULT_URL).strip().rstrip("/")
        self.token = str(config.get("token") or "").strip()
        self.verify_ssl = bool(config.get("verify_ssl", True))
        self.palette = parse_palette(config.get("colors", DEFAULT_COLORS))
        self.ha: HomeAssistant | None = None
        self._task: asyncio.Task[None] | None = None
        self._emit_task: asyncio.Task[None] | None = None
        self._closing = False

    # ------------------------------------------------------------- lifecycle

    async def setup(self) -> None:
        # Never fails: an unset token or an unreachable server is something
        # the tile explains, not a reason for the hub to drop the module.
        if not self.token:
            logger.info("home-assistant: no token set, waiting for the plugin settings")
            return
        self.ha = HomeAssistant(self.url, self.token, self.verify_ssl, self._changed)
        self._task = asyncio.create_task(self.ha.run(), name="home-assistant")

    async def teardown(self) -> None:
        # No more frames from here on: a reload creates a fresh instance.
        self._closing = True
        if self.ha is not None:
            await self.ha.close()
        for task in (self._task, self._emit_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._task = self._emit_task = None
        self.ha = None

    def _changed(self) -> None:
        """Called by the client on every relevant change; sends one frame soon."""
        if self._closing:
            return
        if self._emit_task is not None and not self._emit_task.done():
            return

        async def later() -> None:
            await asyncio.sleep(EMIT_DELAY)
            await self.emit(self.snapshot())

        self._emit_task = asyncio.create_task(later())

    async def poll(self) -> dict[str, Any]:
        return self.snapshot()

    # ------------------------------------------------------------- payload

    def snapshot(self) -> dict[str, Any]:
        base: dict[str, Any] = {"base_url": self.url}
        ha = self.ha
        if ha is None:
            return {**base, "available": False, "reason": "not_configured", "choices": []}
        if not ha.loaded:
            reason = "auth" if ha.auth_failed else ("error" if ha.error else "connecting")
            return {**base, "available": False, "reason": reason, "error": ha.error,
                    "choices": []}

        rooms = self._rooms(ha)
        cameras = self._cameras(ha)
        choices = [{"value": f"area:{r['id']}", "label": f"Room: {r['name']}"} for r in rooms]
        choices += [{"value": f"camera:{c['id']}", "label": f"Camera: {c['name']}"}
                    for c in cameras]
        return {
            **base,
            "available": True,
            # Still showing the last known picture while reconnecting.
            "stale": not ha.connected,
            "reason": "auth" if ha.auth_failed else ("error" if ha.error else ""),
            "error": ha.error,
            "rooms": rooms,
            "cameras": cameras,
            "choices": choices,
            "palette": self.palette,
        }

    def _rooms(self, ha: HomeAssistant) -> list[dict[str, Any]]:
        by_area: dict[str, list[dict[str, Any]]] = {}
        for entity_id, state in ha.states.items():
            if not entity_id.startswith("light.") or entity_id in ha.hidden:
                continue
            area = ha.entity_area.get(entity_id) or UNASSIGNED
            if area != UNASSIGNED and area not in ha.areas:
                area = UNASSIGNED
            attributes = state["attributes"]
            area_name = ha.areas.get(area, "")
            name = str(attributes.get("friendly_name") or entity_id)
            colors, whites = _color_support(attributes)
            by_area.setdefault(area, []).append({
                "id": entity_id,
                "name": _short_name(name, area_name),
                "on": state["state"] == "on",
                "available": state["state"] not in ("unavailable", "unknown"),
                "dimmable": _dimmable(attributes),
                "brightness": _percent(attributes.get("brightness")),
                "colors": colors,
                "whites": whites,
            })

        rooms = []
        for area, lights in by_area.items():
            lights.sort(key=lambda light: light["name"].lower())
            rooms.append({
                "id": area,
                "name": ha.areas.get(area, "Other lights"),
                "lights": lights,
                "on": sum(1 for light in lights if light["on"]),
            })
        # Named rooms alphabetically, the leftovers last.
        rooms.sort(key=lambda r: (r["id"] == UNASSIGNED, r["name"].lower()))
        return rooms

    def _cameras(self, ha: HomeAssistant) -> list[dict[str, Any]]:
        cameras = []
        for entity_id, state in ha.states.items():
            if not entity_id.startswith("camera.") or entity_id in ha.hidden:
                continue
            attributes = state["attributes"]
            cameras.append({
                "id": entity_id,
                "name": str(attributes.get("friendly_name") or entity_id),
                # `/api/camera_proxy/camera.x?token=...`: a short-lived token
                # Home Assistant rotates every few minutes and announces as a
                # state change, so the long-lived token never reaches the view.
                "picture": str(attributes.get("entity_picture") or ""),
                "state": state["state"],
                "available": state["state"] not in ("unavailable", "unknown"),
            })
        cameras.sort(key=lambda c: c["name"].lower())
        return cameras

    # ------------------------------------------------------------- commands

    async def command(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        if action not in ("light", "room", "brightness", "color"):
            raise NotImplementedError
        ha = self.ha
        if ha is None or not ha.connected:
            return {"ok": False, "error": "Home Assistant is not connected"}
        if action == "brightness":
            return await self._brightness(ha, args)
        if action == "color":
            return await self._color(ha, args)
        turn_on = bool(args.get("on"))

        if action == "light":
            entity_id = str(args.get("entity_id", ""))
            if not entity_id.startswith("light.") or entity_id not in ha.states:
                return {"ok": False, "error": f"unknown light: {entity_id}"}
            targets = [entity_id]
        else:
            area = str(args.get("area_id", ""))
            room = next((r for r in self._rooms(ha) if r["id"] == area), None)
            if room is None:
                return {"ok": False, "error": f"unknown room: {area}"}
            # The lights the tile shows, not the whole area: hidden ones stay as they are.
            targets = [light["id"] for light in room["lights"] if light["available"]]
            if not targets:
                return {"ok": False, "error": "no reachable lights in this room"}

        try:
            await ha.call_service("light", "turn_on" if turn_on else "turn_off", targets)
        except (HomeAssistantError, asyncio.TimeoutError) as exc:
            return {"ok": False, "error": str(exc) or "request timed out"}
        return {"ok": True}

    async def _brightness(self, ha: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        """Set some lights to one brightness in percent; 0 switches them off.

        The view decides which lights a drag moves (one light, or a room's
        lit ones) when the finger goes down, and sends that same list with
        every step, so the set does not change halfway through a drag.
        """
        ids = args.get("entity_ids")
        level = args.get("brightness")
        if not isinstance(ids, list) or not ids or len(ids) > 100:
            return {"ok": False, "error": "no lights given"}
        if isinstance(level, bool) or not isinstance(level, (int, float)):
            return {"ok": False, "error": "brightness must be a number"}
        level = max(0, min(100, round(level)))
        targets = []
        for entity_id in ids:
            entity_id = str(entity_id)
            if (not entity_id.startswith("light.") or entity_id not in ha.states
                    or entity_id in ha.hidden):
                return {"ok": False, "error": f"unknown light: {entity_id}"}
            targets.append(entity_id)
        try:
            if level == 0:
                await ha.call_service("light", "turn_off", targets)
            else:
                await ha.call_service("light", "turn_on", targets, {"brightness_pct": level})
        except (HomeAssistantError, asyncio.TimeoutError) as exc:
            return {"ok": False, "error": str(exc) or "request timed out"}
        return {"ok": True}

    async def _color(self, ha: HomeAssistant, args: dict[str, Any]) -> dict[str, Any]:
        """Give some lights one colour (`rgb`) or one white (`kelvin`), switching them on.

        Each light gets only what it can show: a light without colours is
        left out of a colour, one with neither colours nor whites out of a
        white, and the answer counts them as `skipped`. A white is kept
        within the range a light reports for its own whites.
        """
        ids = args.get("entity_ids")
        if not isinstance(ids, list) or not ids or len(ids) > 100:
            return {"ok": False, "error": "no lights given"}
        rgb = args.get("rgb")
        kelvin = _number(args.get("kelvin"))
        if rgb is not None:
            if (not isinstance(rgb, list) or len(rgb) != 3
                    or any(_number(c) is None or not 0 <= c <= 255 for c in rgb)):
                return {"ok": False, "error": "rgb must be three numbers from 0 to 255"}
            rgb = [round(c) for c in rgb]
        elif kelvin is None or not KELVIN_MIN <= kelvin <= KELVIN_MAX:
            return {"ok": False, "error": f"kelvin must be {KELVIN_MIN} to {KELVIN_MAX}"}

        groups: dict[tuple[str, Any], list[str]] = {}
        skipped = 0
        for entity_id in ids:
            entity_id = str(entity_id)
            if (not entity_id.startswith("light.") or entity_id not in ha.states
                    or entity_id in ha.hidden):
                return {"ok": False, "error": f"unknown light: {entity_id}"}
            state = ha.states[entity_id]
            attributes = state["attributes"]
            colors, whites = _color_support(attributes)
            usable = colors if rgb is not None else whites
            if state["state"] in ("unavailable", "unknown") or not usable:
                skipped += 1
                continue
            if rgb is not None:
                key: tuple[str, Any] = ("rgb_color", tuple(rgb))
            else:
                value = round(kelvin)  # type: ignore[arg-type]
                if "color_temp" in (attributes.get("supported_color_modes") or []):
                    low = _number(attributes.get("min_color_temp_kelvin"))
                    high = _number(attributes.get("max_color_temp_kelvin"))
                    if low is not None:
                        value = max(round(low), value)
                    if high is not None:
                        value = min(round(high), value)
                key = ("color_temp_kelvin", value)
            groups.setdefault(key, []).append(entity_id)

        if not groups:
            return {"ok": False, "error": "none of these lights can show that colour"}
        try:
            for (field, value), targets in groups.items():
                data = {field: list(value) if field == "rgb_color" else value}
                await ha.call_service("light", "turn_on", targets, data)
        except (HomeAssistantError, asyncio.TimeoutError) as exc:
            return {"ok": False, "error": str(exc) or "request timed out"}
        return {"ok": True, "skipped": skipped}
