# Proxmox VE for Edge Dash

One widget plugin, `proxmox`, for watching a Proxmox VE host from the Edge
and starting, shutting down or rebooting its guests.

## Views

Each tile picks one in Configure (**Shows**):

| View | What it shows |
|---|---|
| Overview | CPU, memory and root disk of the host, the load, uptime and PVE version, every guest as a chip (state, CPU, memory), and as many alerts as fit. Side by side on a wide tile. |
| All guests | One row per container and VM: state, uptime, CPU, memory and (on a wide tile) disk. |
| One guest | The guest picked under **Guest or storage**: CPU, memory, GPU and disk one under the other, its CPU over the last five minutes, traffic, its last backup, its tags, and the power buttons. |
| Storage and disks | Every storage pool with its fill, type and content, and the physical disks with SMART health and life left. Picking one under **Guest or storage** shows only that pool. |
| Health and alerts | Every alert, worst first. |

The **compact** variant is one line: health, CPU, memory, guests running.
Tapping a guest chip or row opens the same detail as the one-guest view, in
a panel over the tile; it never covers the tiles around it. The power
buttons sit by the guest's name with their words when they fit there, as
symbols when only those fit, and in a row underneath on a narrow tile. The
five-minute chart is left out of a tile too short and narrow for it.

## Alerts

Worked out by the module, so they need nothing set up in Proxmox:

- a node offline
- a task whose latest run failed (or ended with warnings) in the last
  **task_days**; a failure a later run of the same task put right is dropped.
  This is the backup that failed silently because Proxmox's mail had nowhere
  to go
- a guest whose latest backup failed (named per guest, with Proxmox's
  error), or one in an enabled backup job without a backup in
  **backup_days** (or none at all)
- a storage past **storage_warn** percent (past 95 it is a problem either way),
  or not available
- a disk whose SMART health is not PASSED
- pending updates (information only)

The header shows the worst: healthy, warnings, or problems.

Backups come from the backup tasks' logs: Proxmox lists backup files only to
a token that may also make backups, while the logs need no more than
`Sys.Audit`. A scheduled job is one task for all its guests, and its log says
per guest how it went. The last twelve runs are read, each log once.

## Power

Start (a stopped guest), Shut down (gracefully) and Reboot (a running one),
each after the window's confirmation. The tile shows "Starting …" and the
like until Proxmox's task ends, then the new state. A token without
`VM.PowerMgmt` gets "no permission" under the buttons; the tile option
**Power buttons** hides them.

## GPU

Proxmox does not measure the GPU, and a hardware transcode on Quick Sync
barely touches the CPU, so without help the tile cannot tell an idle iGPU
from a busy one. `proxmox-gpu/edgedash-gpu.py` (in this repository) runs on the Proxmox host and serves
how busy each engine class of the Intel GPU is (video, 3D, enhance, copy),
the clock, and which container or VM uses it, read every two seconds from
each process's `/proc/<pid>/fdinfo` (what `intel_gpu_top` shows per client).
No extra package needed; it reads `/proc` and sysfs and writes nothing.

With **gpu_url** set, the host gets a GPU bar (the busiest engine, and the
three of them in a line), and a guest using the GPU shows it on its chip,
its row and its detail. The host's bar and the compact tile's line show the
busiest engine averaged over the last two minutes, the bar with the latest
reading beside it. A transcode works in bursts (Plex races ahead to fill a
buffer, then pauses), so a single reading swings between near idle and near
full on one stream; the average is what the stream actually costs. The
module reads the reporter with a client of its own, so the Proxmox token
never goes there.

The reporter has no login, so bind it to an address only your own network
reaches (a LAN or tailnet address, never a public one). Set that address in
`--listen` in `proxmox-gpu/edgedash-gpu.service` first (the example is
`192.168.1.10:9101`), then install it on the host (`pve1` here):

```bash
scp proxmox-gpu/edgedash-gpu.py proxmox-gpu/edgedash-gpu.service root@pve1:/tmp/
ssh root@pve1 'install -Dm755 /tmp/edgedash-gpu.py /usr/local/lib/edgedash-gpu/edgedash-gpu.py &&
  install -m644 /tmp/edgedash-gpu.service /etc/systemd/system/ && systemctl daemon-reload &&
  systemctl enable --now edgedash-gpu'
curl http://192.168.1.10:9101/gpu
```

Then **gpu_url** `http://192.168.1.10:9101/gpu` in the plugin settings.

## Setup

1. In Proxmox, **Datacenter → Permissions → Roles → Create**: `EdgeDash` with
   `Sys.Audit`, `VM.Audit`, `Datastore.Audit` and, for the power buttons,
   `VM.PowerMgmt`.
2. **API Tokens → Add**: user `root@pam`, token ID `edgedash`, Privilege
   Separation ticked. Copy the secret; it is shown once.
3. **Permissions → Add → API Token Permission**: path `/`, token
   `root@pam!edgedash`, role `EdgeDash`, Propagate.
4. In Edge Dash, Plugins → Proxmox VE → Plugin settings: the address
   (for example `https://192.168.1.10:8006`), the token ID and the secret.

Without a right the token lacks (disks, backups, updates), that part is
left out of the tile instead of failing it.
A token with no rights at all (privilege separation on, but no API Token
Permission given) sees only the node's name; the tile says so instead of
showing an empty host.

## How it reads

Every poll (15 s): `/cluster/resources` (all nodes, guests and storage with
their usage), each node's `/status`, and `/cluster/tasks`. Every minute the
host's `rrddata` behind its sparkline. Every ten minutes the slow parts:
`disks/list`, `apt/update`, `/cluster/backup` and the backups on the storages
that hold them.

A guest's last five minutes need no read of their own. Proxmox keeps one
point a minute, so the module keeps each poll's CPU reading instead (20 at
15 s), and works out the network rate from the byte counters in
`/cluster/resources`. Both start afresh when the backend restarts.

The **Guest or storage** picker in Configure lists the module's `choices`
(`guest:<vmid>` and `storage:<node>/<id>`), so it works on a stock Edge Dash.

## Development

Install from this folder and run its tests as the repository's README
describes (`tests/test_proxmox.py`, and `tests/test_gpu_reporter.py` for the
reporter). The tests answer from a fake API modelled on a single node (CT 100
to 104, an NFS backup store, two NVMe disks, one failed and one overdue
backup).
