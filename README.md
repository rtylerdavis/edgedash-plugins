# Edge Dash plugins

Widget plugins for [Edge Dash](https://github.com/LabRaTox/EdgeDisplayWidgets),
the touch dashboard for the Corsair Xeneon Edge on Linux. Install them from
the store in Edge Dash's settings window, under Plugins; this repository is
their source. Each plugin's folder has a README with what it shows and how to
set it up.

| Plugin | What it shows |
|---|---|
| [home-assistant-edge](home-assistant-edge/) | Switch, dim and colour a room's lights or watch a camera, live from Home Assistant. |
| [cider](cider/) | Apple Music through Cider: a player with seeking, Up Next, playlists, recently played and lyrics. |
| [sabnzbd](sabnzbd/) | What SABnzbd is downloading: speed, time left, status, and what is being unpacked. |
| [qbittorrent](qbittorrent/) | What qBittorrent is downloading and seeding, how fast, and what is stuck. |
| [seerr](seerr/) | Requests from Seerr, Overseerr or Jellyseerr with their status, and approving pending ones. |
| [tautulli](tautulli/) | What is playing on Plex, how it is delivered, from where and at what bandwidth, and what played last. |
| [proxmox](proxmox/) | A Proxmox host's health, its containers and VMs, storage and alerts, with start, shut down and reboot. |

## Layout

- One folder per plugin, named by its id: exactly what goes into its store
  archive (`manifest.json`, `module.py`, `Widget.qml`, `locales/`, its README).
- `proxmox-gpu/`: the optional GPU reporter for the Proxmox host (see the
  proxmox README). It runs on the host, so it is not part of the plugin.
- `tests/`: each plugin against a fake of the service it talks to. Nothing
  reaches a real server.
- `tools/`: running the tests and packing the archives.

## Development

Install or update a plugin in the running dashboard from its folder (the same
as Plugins, Install plugins, folder):

```bash
curl -s -X POST localhost:8765/api/plugins/folder -H 'Content-Type: application/json' \
  -d "{\"path\":\"$PWD/proxmox\"}"
```

After a change to a view, restart the kiosk (`systemctl --user restart
edge-kiosk`) if the tile keeps showing the old one.

Run the tests, all or some, with the dashboard's own Python:

```bash
tools/test.sh
tools/test.sh proxmox tautulli
```

## Releasing

1. Raise `version` in the plugin's `manifest.json`; the store refuses a
   version it already has.
2. `python3 tools/pack.py <plugin>` writes `dist/<id>-<version>.zip`, without
   caches or hidden files.
3. Submit it in the settings window: Plugins, Sign in to the store, Submit a
   plugin.
4. Tag the commit `<id>-v<version>` (for example `proxmox-v0.3.0`).

## License

MIT, see [LICENSE](LICENSE).
