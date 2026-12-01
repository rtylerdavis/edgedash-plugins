"""The Home Assistant module against a fake Home Assistant WebSocket server.

Run with the dashboard's own Python, so `backend.modules.base` is found:

    PYTHONPATH=~/.local/share/edge-dashboard/app \\
        ~/.local/share/edge-dashboard/app/.venv/bin/python tests/test_home_assistant.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

from websockets.asyncio.server import ServerConnection, serve

PLUGIN = Path(__file__).resolve().parent.parent / "home-assistant-edge"


def load_plugin() -> types.ModuleType:
    """Import the plugin the way the dashboard does: a package rooted at its folder."""
    if "edge_plugins" not in sys.modules:
        namespace = types.ModuleType("edge_plugins")
        namespace.__path__ = []
        sys.modules["edge_plugins"] = namespace
    spec = importlib.util.spec_from_file_location(
        "edge_plugins.home_assistant", PLUGIN / "module.py",
        submodule_search_locations=[str(PLUGIN)])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeHomeAssistant:
    """Just enough of the WebSocket API for the module."""

    def __init__(self) -> None:
        self.areas = [{"area_id": "living_room", "name": "Living Room"},
                      {"area_id": "office", "name": "Office"}]
        self.devices = [{"id": "dev-desk", "area_id": "office"}]
        self.entities = [
            {"entity_id": "light.living_room_lamp", "area_id": "living_room", "device_id": None},
            {"entity_id": "light.desk", "area_id": None, "device_id": "dev-desk"},
            {"entity_id": "light.secret", "area_id": "office", "device_id": None, "hidden_by": "user"},
            {"entity_id": "camera.front_door", "area_id": None, "device_id": None},
        ]
        self.states = {
            "light.living_room_lamp": ("on", {"friendly_name": "Living Room Lamp", "brightness": 255,
                                                "supported_color_modes": ["color_temp", "xy"]}),
            "light.desk": ("off", {"friendly_name": "Desk", "supported_color_modes": ["onoff"]}),
            "light.secret": ("on", {"friendly_name": "Secret"}),
            "light.porch": ("unavailable", {"friendly_name": "Porch"}),
            "camera.front_door": ("idle", {"friendly_name": "Front Door",
                                           "entity_picture": "/api/camera_proxy/camera.front_door?token=abc"}),
            "sensor.temperature": ("21.5", {"friendly_name": "Temperature"}),
        }
        self.calls: list[dict[str, Any]] = []
        self.subscriptions: dict[str, int] = {}
        self.connections: list[ServerConnection] = []

    def state(self, entity_id: str) -> dict[str, Any]:
        value, attributes = self.states[entity_id]
        return {"entity_id": entity_id, "state": value, "attributes": attributes}

    async def push(self, ws: ServerConnection, event_type: str, data: dict[str, Any]) -> None:
        await ws.send(json.dumps({"id": self.subscriptions[event_type], "type": "event",
                                  "event": {"event_type": event_type, "data": data}}))

    async def handler(self, ws: ServerConnection) -> None:
        self.connections.append(ws)
        await ws.send(json.dumps({"type": "auth_required"}))
        auth = json.loads(await ws.recv())
        if auth.get("access_token") != "good-token":
            await ws.send(json.dumps({"type": "auth_invalid", "message": "Invalid access token"}))
            return
        await ws.send(json.dumps({"type": "auth_ok"}))
        async for raw in ws:
            msg = json.loads(raw)
            kind, msg_id = msg["type"], msg["id"]
            result: Any = None
            if kind == "subscribe_events":
                self.subscriptions[msg["event_type"]] = msg_id
            elif kind == "config/area_registry/list":
                result = self.areas
            elif kind == "config/device_registry/list":
                result = self.devices
            elif kind == "config/entity_registry/list":
                result = self.entities
            elif kind == "get_states":
                result = [self.state(e) for e in self.states]
            elif kind == "call_service":
                self.calls.append(msg)
            # Batched, the way Home Assistant may coalesce messages.
            await ws.send(json.dumps([{"id": msg_id, "type": "result", "success": True,
                                       "result": result}]))
            if kind == "call_service":
                for entity_id in msg["target"]["entity_id"]:
                    _, attributes = self.states[entity_id]
                    attributes = dict(attributes)
                    pct = (msg.get("service_data") or {}).get("brightness_pct")
                    if msg["service"] == "turn_off":
                        attributes["brightness"] = None
                    elif pct is not None:
                        attributes["brightness"] = round(pct * 255 / 100)
                    self.states[entity_id] = ("on" if msg["service"] == "turn_on" else "off", attributes)
                    await self.push(ws, "state_changed",
                                    {"entity_id": entity_id, "new_state": self.state(entity_id)})


async def wait_for(predicate, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.02)


def room(frame: dict[str, Any], area: str) -> dict[str, Any]:
    return next(r for r in frame["rooms"] if r["id"] == area)


async def main() -> None:
    plugin = load_plugin()
    Module = plugin.HomeAssistantModule
    fake = FakeHomeAssistant()

    async with serve(fake.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"http://127.0.0.1:{port}"

        # 1. Without a token the tile says so, and the hub keeps the module.
        mod = Module({"url": url})
        await mod.setup()
        frame = await mod.poll()
        assert frame["available"] is False and frame["reason"] == "not_configured", frame
        await mod.teardown()
        print("ok  no token: not_configured")

        # 2. A refused token is reported as such.
        mod = Module({"url": url, "token": "bad-token"})
        await mod.setup()
        await wait_for(lambda: mod.snapshot()["reason"] == "auth")
        assert mod.snapshot()["available"] is False
        await mod.teardown()
        print("ok  bad token: auth")

        # 3. A good token: rooms, cameras, choices.
        frames: list[dict[str, Any]] = []

        async def emitter(name: str, data: dict[str, Any]) -> None:
            assert name == "home-assistant"
            frames.append(data)

        mod = Module({"url": url, "token": "good-token"})
        mod.bind(emitter)
        await mod.setup()
        await wait_for(lambda: frames and frames[-1].get("available") is True)
        frame = frames[-1]
        assert frame["stale"] is False
        assert [r["id"] for r in frame["rooms"]] == ["living_room", "office", "_unassigned"], frame["rooms"]
        living = room(frame, "living_room")
        assert living["lights"] == [{"id": "light.living_room_lamp", "name": "Lamp", "on": True,
                                     "available": True, "dimmable": True, "brightness": 100,
                                     "colors": True, "whites": True}], living
        assert room(frame, "office")["lights"][0]["dimmable"] is False
        assert room(frame, "office")["lights"][0]["colors"] is False
        assert room(frame, "office")["lights"][0]["whites"] is False
        assert [s["label"] or s["swatch"] for s in frame["palette"]] == [
            "2700K", "6500K", "#ff0000", "#0000ff", "#00ff00"], frame["palette"]
        office = room(frame, "office")
        # The desk is in the office through its device; the hidden light is left out.
        assert [l["id"] for l in office["lights"]] == ["light.desk"], office
        other = room(frame, "_unassigned")
        assert other["name"] == "Other lights" and other["lights"][0]["available"] is False
        assert frame["cameras"] == [{"id": "camera.front_door", "name": "Front Door",
                                     "picture": "/api/camera_proxy/camera.front_door?token=abc",
                                     "state": "idle", "available": True}], frame["cameras"]
        assert [c["value"] for c in frame["choices"]] == [
            "area:living_room", "area:office", "area:_unassigned", "camera:camera.front_door"]
        assert "sensor.temperature" not in json.dumps(frame)
        print("ok  rooms, device areas, hidden lights, cameras, choices")

        # 4. One light, and the change coming back as an event.
        answer = await mod.command("light", {"entity_id": "light.desk", "on": True})
        assert answer == {"ok": True}, answer
        assert fake.calls[-1]["domain"] == "light" and fake.calls[-1]["service"] == "turn_on"
        assert fake.calls[-1]["target"] == {"entity_id": ["light.desk"]}
        await wait_for(lambda: room(frames[-1], "office")["lights"][0]["on"] is True)
        print("ok  light command and live state")

        # 5. A whole room, reachable lights only.
        answer = await mod.command("room", {"area_id": "living_room", "on": False})
        assert answer == {"ok": True}, answer
        assert fake.calls[-1]["service"] == "turn_off"
        assert fake.calls[-1]["target"] == {"entity_id": ["light.living_room_lamp"]}
        await wait_for(lambda: room(frames[-1], "living_room")["on"] == 0)
        answer = await mod.command("room", {"area_id": "_unassigned", "on": True})
        assert answer["ok"] is False and "no reachable" in answer["error"], answer
        print("ok  room command")

        # 5b. Brightness: a level turns the light on at that level, 0 turns it off.
        answer = await mod.command("brightness", {"entity_ids": ["light.living_room_lamp"], "brightness": 37})
        assert answer == {"ok": True}, answer
        assert fake.calls[-1]["service"] == "turn_on"
        assert fake.calls[-1]["service_data"] == {"brightness_pct": 37}, fake.calls[-1]
        await wait_for(lambda: room(frames[-1], "living_room")["lights"][0]["brightness"] == 37)
        assert room(frames[-1], "living_room")["lights"][0]["on"] is True
        answer = await mod.command("brightness", {"entity_ids": ["light.living_room_lamp"], "brightness": 0})
        assert answer == {"ok": True} and fake.calls[-1]["service"] == "turn_off"
        assert "service_data" not in fake.calls[-1]
        await wait_for(lambda: room(frames[-1], "living_room")["lights"][0]["on"] is False)
        calls = len(fake.calls)
        for bad in ({"entity_ids": ["light.secret"], "brightness": 50},      # hidden
                    {"entity_ids": ["switch.kettle"], "brightness": 50},     # not a light
                    {"entity_ids": [], "brightness": 50},
                    {"entity_ids": ["light.desk"], "brightness": "bright"},
                    {"entity_ids": ["light.desk"], "brightness": True}):
            assert (await mod.command("brightness", bad))["ok"] is False, bad
        assert len(fake.calls) == calls
        answer = await mod.command("brightness", {"entity_ids": ["light.desk"], "brightness": 250})
        assert fake.calls[-1]["service_data"] == {"brightness_pct": 100}, "clamped to 100"
        print("ok  brightness command")

        # 6. Bad input is refused without reaching Home Assistant.
        calls = len(fake.calls)
        assert (await mod.command("light", {"entity_id": "switch.kettle", "on": True}))["ok"] is False
        assert (await mod.command("room", {"area_id": "garage", "on": True}))["ok"] is False
        assert len(fake.calls) == calls
        try:
            await mod.command("reboot", {})
        except NotImplementedError:
            pass
        else:
            raise AssertionError("unknown action must be NotImplementedError")
        print("ok  bad commands refused")

        # 7. The porch gets a room in Home Assistant: the registries reload.
        fake.entities.append({"entity_id": "light.porch", "area_id": "office", "device_id": None})
        await fake.push(fake.connections[-1], "entity_registry_updated",
                        {"action": "update", "entity_id": "light.porch"})
        await wait_for(lambda: [l["id"] for l in room(frames[-1], "office")["lights"]]
                       == ["light.desk", "light.porch"], timeout=4)
        assert "_unassigned" not in [r["id"] for r in frames[-1]["rooms"]]
        print("ok  registry update moves a light")

        # 8. A dropped connection: the last picture stays, marked stale, then recovers.
        await fake.connections[-1].close()
        await wait_for(lambda: frames[-1].get("stale") is True)
        assert frames[-1]["available"] is True and frames[-1]["rooms"]
        failed = await mod.command("light", {"entity_id": "light.desk", "on": False})
        assert failed["ok"] is False, failed
        await wait_for(lambda: frames[-1].get("stale") is False, timeout=6)
        print("ok  reconnect after a dropped connection")

        await mod.teardown()
        assert mod.ha is None
        print("ok  teardown")

    await colors(plugin)
    print("all passed")


async def colors(plugin: types.ModuleType) -> None:
    """The palette, and which light gets which colour or white."""
    parse = plugin.parse_palette
    assert [s["swatch"] for s in parse(["#f80", "3000k", "nonsense", "", "#FF8800", " 2200 K "])] == [
        "#ff8800", plugin.parse_color("3000K")["swatch"], plugin.parse_color("2200K")["swatch"]]
    assert plugin.parse_color("3000k") == {"kind": "kelvin", "kelvin": 3000, "swatch": "#ffb16e",
                                           "label": "3000K"}
    assert plugin.parse_color("#123")["rgb"] == [0x11, 0x22, 0x33], "a leading # is always a colour"
    assert plugin.parse_color("2700")["kind"] == "kelvin", "bare digits are a temperature"
    assert plugin.parse_color("ff0000")["rgb"] == [255, 0, 0]
    for bad in ("500K", "20000K", "#12", "#ggg", "red", None, 7):
        assert plugin.parse_color(bad) is None, bad
    assert [s["label"] or s["swatch"] for s in parse("2200K, #00ff00\n#0000ff")] == [
        "2200K", "#00ff00", "#0000ff"], "a hand-written string works too"
    defaults = [s["label"] or s["swatch"] for s in parse(plugin.DEFAULT_COLORS)]
    assert [s["label"] or s["swatch"] for s in parse([])] == defaults
    assert [s["label"] or s["swatch"] for s in parse(["nonsense"])] == defaults
    assert len(parse([f"#{i:06x}" for i in range(40)])) == plugin.MAX_COLORS
    warm, cool = plugin.kelvin_rgb(2700), plugin.kelvin_rgb(6500)
    assert warm[0] == 255 and warm[2] < 120 and min(cool) > 240, (warm, cool)
    print("ok  palette parsing")

    fake = FakeHomeAssistant()
    fake.areas = [{"area_id": "living_room", "name": "Living Room"}]
    fake.devices = []
    fake.entities = [{"entity_id": e, "area_id": "living_room", "device_id": None}
                     for e in ("light.lamp", "light.strip", "light.bedside", "light.desk")]
    fake.entities.append({"entity_id": "light.secret", "area_id": "living_room",
                          "device_id": None, "hidden_by": "user"})
    fake.states = {
        "light.lamp": ("on", {"friendly_name": "Lamp", "brightness": 200,
                              "supported_color_modes": ["color_temp", "xy"],
                              "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500}),
        "light.strip": ("off", {"friendly_name": "Strip", "supported_color_modes": ["rgb"]}),
        "light.bedside": ("on", {"friendly_name": "Bedside", "brightness": 80,
                                 "supported_color_modes": ["color_temp"],
                                 "min_color_temp_kelvin": 2200, "max_color_temp_kelvin": 4000}),
        "light.desk": ("on", {"friendly_name": "Desk", "supported_color_modes": ["onoff"]}),
        "light.secret": ("on", {"friendly_name": "Secret", "supported_color_modes": ["rgb"]}),
    }
    frames: list[dict[str, Any]] = []

    async def emitter(name: str, data: dict[str, Any]) -> None:
        frames.append(data)

    async with serve(fake.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        mod = plugin.HomeAssistantModule({"url": f"http://127.0.0.1:{port}", "token": "good-token",
                                          "colors": ["#123456", "3000K", "oops"]})
        mod.bind(emitter)
        await mod.setup()
        await wait_for(lambda: frames and frames[-1].get("available") is True)
        assert [s["label"] or s["swatch"] for s in frames[-1]["palette"]] == ["#123456", "3000K"]
        caps = {l["id"]: (l["colors"], l["whites"]) for l in room(frames[-1], "living_room")["lights"]}
        assert caps == {"light.lamp": (True, True), "light.strip": (True, True),
                        "light.bedside": (False, True), "light.desk": (False, False)}, caps
        print("ok  colour support per light, palette from the settings")

        everyone = ["light.lamp", "light.strip", "light.bedside", "light.desk"]
        calls = len(fake.calls)
        answer = await mod.command("color", {"entity_ids": everyone, "rgb": [255, 0, 0]})
        assert answer == {"ok": True, "skipped": 2}, answer
        assert len(fake.calls) == calls + 1
        assert fake.calls[-1]["service"] == "turn_on"
        assert fake.calls[-1]["target"] == {"entity_id": ["light.lamp", "light.strip"]}
        assert fake.calls[-1]["service_data"] == {"rgb_color": [255, 0, 0]}
        await wait_for(lambda: next(l for l in room(frames[-1], "living_room")["lights"]
                                    if l["id"] == "light.strip")["on"] is True)
        print("ok  a colour goes to the lights that take colours, and switches them on")

        calls = len(fake.calls)
        answer = await mod.command("color", {"entity_ids": everyone, "kelvin": 6800})
        assert answer == {"ok": True, "skipped": 1}, answer
        sent = {tuple(c["target"]["entity_id"]): c["service_data"] for c in fake.calls[calls:]}
        assert sent == {("light.lamp",): {"color_temp_kelvin": 6500},
                        ("light.strip",): {"color_temp_kelvin": 6800},
                        ("light.bedside",): {"color_temp_kelvin": 4000}}, sent
        calls = len(fake.calls)
        answer = await mod.command("color", {"entity_ids": ["light.lamp", "light.bedside"], "kelvin": 3000})
        assert answer == {"ok": True, "skipped": 0} and len(fake.calls) == calls + 1, answer
        assert fake.calls[-1]["target"] == {"entity_id": ["light.lamp", "light.bedside"]}
        print("ok  a white stays within each light's own range; one call per value")

        calls = len(fake.calls)
        for bad in ({"entity_ids": ["light.desk"], "rgb": [0, 0, 255]},          # cannot
                    {"entity_ids": ["light.secret"], "rgb": [0, 0, 255]},        # hidden
                    {"entity_ids": ["switch.kettle"], "kelvin": 3000},
                    {"entity_ids": [], "kelvin": 3000},
                    {"entity_ids": ["light.lamp"]},
                    {"entity_ids": ["light.lamp"], "rgb": [256, 0, 0]},
                    {"entity_ids": ["light.lamp"], "rgb": [1, 2]},
                    {"entity_ids": ["light.lamp"], "rgb": [True, 0, 0]},
                    {"entity_ids": ["light.lamp"], "kelvin": 500},
                    {"entity_ids": ["light.lamp"], "kelvin": True}):
            assert (await mod.command("color", bad))["ok"] is False, bad
        assert len(fake.calls) == calls
        print("ok  bad colour commands refused")
        await mod.teardown()


if __name__ == "__main__":
    asyncio.run(main())
