# Home Assistant for Edge Dash

An Edge Dash widget plugin. Each tile shows one room's lights (a switch for the
whole room and a button per light) or one camera (a snapshot refreshed every
few seconds while the page is on screen). It talks to Home Assistant over its
WebSocket API, so changes made anywhere show up on the tile at once.

## Using a room tile

- Tap a light to switch it; drag sideways across it to dim it (left edge off,
  right edge full). The fill behind the name shows its level.
- Tap the room switch to switch every light; drag up or down on it to dim the
  lit lights together (all dimmable ones when the room is dark).
- A sideways swipe that starts on the room switch still turns the page. One
  that starts on a dimmable light dims it instead.
- Tap the colour button under the room switch for the palette. A swatch
  colours the room's lit lights that can show it (all of them when none is
  lit); the chips along the top narrow it to one light. Swatches a light
  cannot show are greyed out. The palette closes by itself after a while.

## Colours

The button only appears for a room with a light that takes a colour or a
white, going by the colour modes Home Assistant reports (`hs`, `xy`, `rgb`,
`rgbw` or `rgbww` for colours, `color_temp` for whites). A colour light also
takes whites: Home Assistant mixes them. A white is kept within the range a
light reports for its own whites. Lights that do neither never get a command.

The palette is a plugin setting, one entry per row: a colour as `#RRGGBB`
(or `#RGB`) and a white as a colour temperature, `2700K`. The default is
warm white, cool white, red, blue and green. The tile option "Colour button"
hides the button on a tile that should not have one.

## Layout

In the store it is `home-assistant-edge`, since `home-assistant` is a DECK//SWITCH
plugin there. Its module, and with it its settings, is called `home-assistant`.


- `home-assistant-edge/` is the plugin itself: `manifest.json`, `module.py` (the
  backend module), `client.py` (the WebSocket client), `Widget.qml` (the
  view) and `locales/`.
- `tests/test_home_assistant.py` (in the repository) runs the module against a
  fake Home Assistant.

## Setup

1. In Home Assistant: your profile, Security, Long-lived access tokens, Create token.
2. In EDGE//DASH: Plugins, Widgets, Home Assistant, Plugin settings. Enter the
   address (default `http://homeassistant.local:8123`) and the token.
3. In the Layout view: add a Home Assistant tile and pick a room or camera under
   "Show". The list fills once the plugin has connected.

## Development

Install from this folder and run its tests as the repository's README
describes (`tests/test_home_assistant.py`).

## Limits

- Only `light.*` entities count as lights. A lamp on a smart plug (`switch.*`)
  does not show up yet.
- Cameras are snapshots on a timer (the tile's "Camera refresh" option), not a
  video stream.
