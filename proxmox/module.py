"""Proxmox VE: the host's health, its guests and its storage, and power for the guests.

Everything comes from the API (`/api2/json`) with an API token, sent as
`Authorization: PVEAPIToken=<user>@<realm>!<id>=<secret>`. A read-only token
(`Sys.Audit`, `VM.Audit`, `Datastore.Audit`) is enough to watch; `VM.PowerMgmt`
on the guests adds starting, shutting down and rebooting them.

Two speeds. Every poll reads what moves: `/cluster/resources` (every node,
guest and storage with its usage in one call), each node's status, and the
recent tasks. Every ten minutes it also reads what does not: the physical
disks and their SMART health, pending updates, the backup jobs and the
backups on the storages that hold them. The host's history behind its
sparkline (`rrddata`) is read once a minute.

A guest's last five minutes come from the polls themselves: Proxmox keeps
one point a minute, five for five minutes, so each poll's CPU reading is
kept instead, and its network rate is worked out from the byte counters in
the same answer. A guest needs no read of its own.

Health is worked out here, as a list of alerts the tile shows:

* a node that is offline
* a task whose latest run failed (a backup above all: Proxmox's mail about
  it goes nowhere on a host without a mail relay)
* a guest whose latest backup failed, or that is in an enabled backup job
  without a backup for `backup_days`
* a storage over `storage_warn` percent full, or not active
* a disk whose SMART health is not PASSED

Backups are read from the backup tasks' logs. Proxmox lists backup files
only to a token that may also make backups (`VM.Backup` on the guest and
`Datastore.AllocateSpace` on the storage), while the logs need no more than
`Sys.Audit`. A scheduled job is one task for all its guests, and its log says
per guest how it went ("Finished Backup of VM 100", "ERROR: Backup of VM 102
failed - ..."). A finished log never changes, so each is read once. Backup
files a token may list are counted too.

An alert carries a kind and its facts, not a sentence: the tile words it in
its own language. A part that cannot be read (a token without the right to
list disks, say) is left out rather than failing the rest.

The GPU is not something Proxmox measures. With `gpu_url` set, every poll
also reads the GPU reporter running on the host (proxmox-gpu/edgedash-gpu.py in the plugin's repository, see
the README): how busy each engine class of the Intel GPU is (video is Quick
Sync, so the transcodes), and which container or VM uses it. That goes to the
host and to each guest using it. It is read with a client of its own, so the
Proxmox token never goes there.

Power (`command("power")`) starts, shuts down (gracefully) or reboots a guest,
then follows Proxmox's task until it ends and reads everything again, so the
tile shows the new state without waiting for the next poll.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from typing import Any, ClassVar
from urllib.parse import quote

import httpx
from loguru import logger

from backend.modules.base import Module, SettingField, register_module

NAME = "proxmox"
TIMEOUT = 10.0
#: Seconds between the slow reads: disks, updates, backup jobs and backups.
SLOW_EVERY = 600
#: Seconds between the history reads behind the host's sparkline.
HISTORY_EVERY = 60
#: Points kept per sparkline (the API gives one a minute for the last hour).
HISTORY_POINTS = 60
#: Seconds of each running guest's own samples the tile shows.
RECENT_SECONDS = 300
#: How long a power action is followed before giving up on its task.
TASK_WAIT = 120
POWER = {
    # action: the state the guest has to be in for it
    "start": "stopped",
    "shutdown": "running",
    "reboot": "running",
}
LEVELS = {"bad": 0, "warn": 1, "info": 2}
#: Backup runs read per node, newest first. Each log is read once, but the
#: module starts afresh on every settings save, so the first read is kept small.
BACKUP_TASKS = 12
LOG_STARTED = re.compile(r"Starting Backup of VM (\d+)")
LOG_FINISHED = re.compile(r"Finished Backup of VM (\d+)")
LOG_FAILED = re.compile(r"Backup of VM (\d+) failed\s*-?\s*(.*)")


def backup_outcomes(lines: list[str]) -> dict[int, tuple[bool, str]]:
    """Per guest in one backup task's log: (went through, the error if not)."""
    out: dict[int, tuple[bool, str]] = {}
    for line in lines:
        if match := LOG_FAILED.search(line):
            out[int(match.group(1))] = (False, match.group(2).strip()[:160])
        elif match := LOG_FINISHED.search(line):
            out[int(match.group(1))] = (True, "")
        elif (match := LOG_STARTED.search(line)) and int(match.group(1)) not in out:
            # Started and never finished: the task died with it.
            out[int(match.group(1))] = (False, "")
    return out


def _reason(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ConnectError):
        return "cannot connect"
    return type(exc).__name__


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def guest_label(guest: dict[str, Any]) -> str:
    kind = "CT" if guest["type"] == "lxc" else "VM"
    return f"{kind} {guest['vmid']}" + (f" · {guest['name']}" if guest.get("name") else "")


def covered_by(jobs: list[dict[str, Any]], guests: list[dict[str, Any]]) -> set[int]:
    """The guests an enabled backup job takes: its list, or all but the excluded."""
    covered: set[int] = set()
    for job in jobs:
        if not isinstance(job, dict) or str(job.get("enabled", 1)) in ("0", "False", "false"):
            continue
        if _int(job.get("all")) == 1:
            excluded = {_int(v) for v in str(job.get("exclude") or "").split(",")}
            node = job.get("node")
            covered |= {g["vmid"] for g in guests
                        if g["vmid"] not in excluded and (not node or g["node"] == node)}
        else:
            covered |= {v for v in (_int(x) for x in str(job.get("vmid") or "").split(",")) if v}
    return covered


def failed_tasks(tasks: list[dict[str, Any]], since: float) -> list[dict[str, Any]]:
    """The latest run of each task kind and guest, where that run did not end OK.

    A failure that a later run of the same task put right is no longer news.
    Tasks still running have no status yet and are left alone.
    """
    latest: dict[tuple[str, str, str], dict[str, Any]] = {}
    for task in tasks:
        if not isinstance(task, dict) or not task.get("endtime") or "status" not in task:
            continue
        key = (str(task.get("type") or ""), str(task.get("id") or ""), str(task.get("node") or ""))
        if key not in latest or _num(task.get("endtime")) > _num(latest[key].get("endtime")):
            latest[key] = task
    out = []
    for task in latest.values():
        status = str(task.get("status") or "")
        if status == "OK" or _num(task.get("endtime")) < since:
            continue
        out.append({
            "level": "warn" if status.startswith("WARNINGS") else "bad",
            "kind": "task",
            "task": str(task.get("type") or ""),
            "guest": _int(task.get("id")),
            "node": str(task.get("node") or ""),
            "status": status[:120],
            "when": round(_num(task.get("endtime"))),
        })
    return out


def gpu_summary(gpu: dict[str, Any]) -> dict[str, Any]:
    """The host's GPU for the tile: busy per engine class, the busiest, the clock.

    `busy` is the latest two-second reading. A transcode does not run at one
    speed: Plex races ahead until it has a buffer, then pauses, so that reading
    swings between near zero and near full on a single stream. `busy_avg` is
    what the work costs: the busiest engine class averaged over the reporter's
    history (two minutes), or None while it has none.
    """
    engines = {k: _num(v) for k, v in (gpu.get("engines") or {}).items()}
    history = gpu.get("history") or {}
    means = [sum(map(_num, s)) / len(s) for s in history.values() if isinstance(s, list) and s]
    return {
        "busy": max(engines.values(), default=0.0),
        "busy_avg": round(max(means), 4) if means else None,
        "engines": engines,
        "freq_mhz": _int(gpu.get("freq_mhz")),
        "max_freq_mhz": _int(gpu.get("max_freq_mhz")),
        "video_history": [_num(v) for v in ((gpu.get("history") or {}).get("video") or [])][-60:],
    }


def guest_gpu(gpu: dict[str, Any], vmid: int) -> dict[str, Any] | None:
    """What one guest's processes use of the GPU, added up; None when nothing."""
    engines: dict[str, float] = {}
    for client in gpu.get("clients") or []:
        if isinstance(client, dict) and _int(client.get("vmid")) == vmid:
            for name, share in (client.get("engines") or {}).items():
                engines[name] = min(1.0, engines.get(name, 0.0) + _num(share))
    if not any(engines.values()):
        return None
    return {"busy": max(engines.values()), "engines": engines}


@register_module
class ProxmoxModule(Module):
    name = NAME
    default_interval = 15.0
    settings_schema: ClassVar[list[SettingField]] = [
        SettingField(key="url", type="text", default="",
                     label_key=f"settings.mod.{NAME}.url",
                     help_key=f"settings.mod.{NAME}.url_help"),
        SettingField(key="token_id", type="text", default="",
                     label_key=f"settings.mod.{NAME}.token_id",
                     help_key=f"settings.mod.{NAME}.token_id_help"),
        SettingField(key="token_secret", type="text", secret=True, default="",
                     label_key=f"settings.mod.{NAME}.token_secret",
                     help_key=f"settings.mod.{NAME}.token_secret_help"),
        SettingField(key="verify_ssl", type="bool", default=True,
                     label_key=f"settings.mod.{NAME}.verify_ssl",
                     help_key=f"settings.mod.{NAME}.verify_ssl_help"),
        SettingField(key="gpu_url", type="text", default="",
                     label_key=f"settings.mod.{NAME}.gpu_url",
                     help_key=f"settings.mod.{NAME}.gpu_url_help"),
        SettingField(key="storage_warn", type="int", default=85, min=50, max=99,
                     label_key=f"settings.mod.{NAME}.storage_warn",
                     help_key=f"settings.mod.{NAME}.storage_warn_help"),
        SettingField(key="backup_days", type="int", default=8, min=1, max=60,
                     label_key=f"settings.mod.{NAME}.backup_days",
                     help_key=f"settings.mod.{NAME}.backup_days_help"),
        SettingField(key="task_days", type="int", default=7, min=1, max=30,
                     label_key=f"settings.mod.{NAME}.task_days",
                     help_key=f"settings.mod.{NAME}.task_days_help"),
    ]

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.url = str(config.get("url") or "").strip().rstrip("/")
        if self.url.endswith("/api2/json"):
            self.url = self.url[: -len("/api2/json")]
        self.token_id = str(config.get("token_id") or "").strip()
        self.token_secret = str(config.get("token_secret") or "").strip()
        self.verify_ssl = bool(config.get("verify_ssl", True))
        self.gpu_url = str(config.get("gpu_url") or "").strip()
        self.gpu_client: httpx.AsyncClient | None = None
        self.storage_warn = max(50, min(99, int(config.get("storage_warn", 85) or 85)))
        self.backup_days = max(1, min(60, int(config.get("backup_days", 8) or 8)))
        self.task_days = max(1, min(30, int(config.get("task_days", 7) or 7)))
        self.client: httpx.AsyncClient | None = None
        #: Tests hand in a fake transport here.
        self.transport: httpx.AsyncBaseTransport | None = None
        self.last: dict[str, Any] | None = None
        #: The slow reads and when they were made.
        self.slow: dict[str, Any] = {}
        self.slow_at = 0.0
        #: Sparkline points per node name and per vmid, and when they were read.
        self.history: dict[str, dict[str, list[float]]] = {}
        self.history_at = 0.0
        #: Per running guest: (time, cpu) for the last RECENT_SECONDS, the
        #: byte counters seen last as (time, in, out), and the rates from them.
        self.recent: dict[int, list[tuple[float, float]]] = {}
        self.counters: dict[int, tuple[float, float, float]] = {}
        self.rates: dict[int, list[int]] = {}
        #: A finished backup task's outcome per guest, by its UPID: read once.
        self.backup_logs: dict[str, dict[int, tuple[bool, str]]] = {}
        #: vmid -> {"action", "since"} while a power action runs.
        self.pending: dict[int, dict[str, Any]] = {}
        self._waits: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token_id and self.token_secret)

    async def setup(self) -> None:
        if not self.configured:
            return
        self.client = httpx.AsyncClient(
            base_url=f"{self.url}/api2/json", timeout=TIMEOUT, verify=self.verify_ssl,
            headers={"Authorization": f"PVEAPIToken={self.token_id}={self.token_secret}",
                     "Accept": "application/json"},
            transport=self.transport)
        if self.gpu_url:
            # No Authorization header: the reporter needs none, and must not see the token.
            self.gpu_client = httpx.AsyncClient(timeout=3.0, transport=self.transport)

    async def teardown(self) -> None:
        for task in list(self._waits):
            task.cancel()
        for client in (self.client, self.gpu_client):
            if client is not None:
                await client.aclose()
        self.client = self.gpu_client = None

    async def _gpu(self) -> dict[str, Any] | None:
        """The GPU reporter's latest reading, or None (not set up, not reachable)."""
        if self.gpu_client is None:
            return None
        try:
            response = await self.gpu_client.get(self.gpu_url)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug(f"proxmox: gpu reporter: {_reason(exc)}")
            return None
        return data if isinstance(data, dict) and data.get("available") else None

    async def _get(self, path: str, **params: Any) -> Any:
        assert self.client is not None
        response = await self.client.get(path, params=params or None)
        response.raise_for_status()
        return response.json().get("data")

    async def _maybe(self, path: str, **params: Any) -> Any:
        """A read the tile can do without: None when it fails (no right to it, say)."""
        try:
            return await self._get(path, **params)
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            logger.debug(f"proxmox: {path}: {_reason(exc)}")
            return None

    # ------------------------------------------------------------- reading

    async def poll(self) -> dict[str, Any]:
        if not self.configured or self.client is None:
            return {"available": False, "reason": "not_configured"}
        return await self.refresh()

    async def refresh(self, force_slow: bool = False) -> dict[str, Any]:
        async with self._lock:
            try:
                resources, tasks, gpu = await asyncio.gather(
                    self._get("/cluster/resources"), self._get("/cluster/tasks"), self._gpu())
            except (httpx.HTTPError, ValueError, AttributeError) as exc:
                reason = _reason(exc)
                logger.info(f"proxmox: {reason}")
                if self.last and self.last.get("available"):
                    self.last = {**self.last, "stale": True, "error": reason}
                else:
                    auth = reason in ("HTTP 401", "HTTP 403")
                    self.last = {"available": False, "reason": "auth" if auth else "error", "error": reason}
                return self.last
            resources = [r for r in resources or [] if isinstance(r, dict)]
            node_names = [str(r.get("node")) for r in resources
                          if r.get("type") == "node" and r.get("status") == "online"]
            statuses = await asyncio.gather(*(self._maybe(f"/nodes/{quote(n)}/status") for n in node_names))
            if all(r.get("type") == "node" for r in resources) and not any(statuses):
                # Proxmox names its nodes to anyone and shows nothing else to a
                # token without rights: that is not a healthy, empty host.
                self.last = {"available": False, "reason": "permissions", "error": ""}
                return self.last
            guests = self._guests(resources)
            now = time.time()
            self._sample(resources, now)
            if force_slow or now - self.slow_at >= SLOW_EVERY:
                await self._read_slow(node_names, guests)
                self.slow_at = now
            if now - self.history_at >= HISTORY_EVERY:
                await self._read_history(node_names)
                self.history_at = now
            self.last = self._payload(resources, dict(zip(node_names, statuses)), guests,
                                      tasks if isinstance(tasks, list) else [], now, gpu)
            return self.last

    def _guests(self, resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        guests = []
        for r in resources:
            if r.get("type") not in ("qemu", "lxc") or _int(r.get("vmid")) is None:
                continue
            guests.append({
                "vmid": int(r["vmid"]),
                "name": str(r.get("name") or ""),
                "type": str(r["type"]),
                "node": str(r.get("node") or ""),
                "status": str(r.get("status") or "unknown"),
                "template": bool(r.get("template")),
                "cpu": _num(r.get("cpu")),
                "cores": _num(r.get("maxcpu")),
                "mem": _num(r.get("mem")),
                "maxmem": _num(r.get("maxmem")),
                # A VM's disk use is not known without its guest agent: 0 here.
                "disk": _num(r.get("disk")),
                "maxdisk": _num(r.get("maxdisk")),
                "uptime": _num(r.get("uptime")),
                "tags": [t for t in str(r.get("tags") or "").replace(",", ";").split(";") if t],
            })
        return sorted(guests, key=lambda g: g["vmid"])

    async def _read_slow(self, nodes: list[str], guests: list[dict[str, Any]]) -> None:
        disks: list[dict[str, Any]] = []
        updates: dict[str, int | None] = {}
        #: vmid -> {"ok": last good backup, "failed": last failure, "error": its message}
        backups: dict[int, dict[str, Any]] = {}
        readable = False
        jobs = await self._maybe("/cluster/backup")
        for node in nodes:
            listed, pending, stores, runs = await asyncio.gather(
                self._maybe(f"/nodes/{quote(node)}/disks/list"),
                self._maybe(f"/nodes/{quote(node)}/apt/update"),
                self._maybe(f"/nodes/{quote(node)}/storage", content="backup"),
                self._maybe(f"/nodes/{quote(node)}/tasks", typefilter="vzdump", limit=BACKUP_TASKS))
            for disk in listed or []:
                if isinstance(disk, dict):
                    disks.append({
                        "node": node,
                        "dev": str(disk.get("devpath") or ""),
                        "model": str(disk.get("model") or ""),
                        "type": str(disk.get("type") or ""),
                        "size": _num(disk.get("size")),
                        "health": str(disk.get("health") or "UNKNOWN"),
                        "wearout": disk.get("wearout") if isinstance(disk.get("wearout"), (int, float)) else None,
                    })
            updates[node] = len(pending) if isinstance(pending, list) else None
            if isinstance(runs, list):
                readable = True
                await self._read_backup_runs(node, runs, backups)
            for store in stores or []:
                if not isinstance(store, dict) or not store.get("active", 1):
                    continue
                content = await self._maybe(
                    f"/nodes/{quote(node)}/storage/{quote(str(store.get('storage')))}/content", content="backup")
                if isinstance(content, list) and content:
                    readable = True
                for item in content or []:
                    vmid, ctime = _int((item or {}).get("vmid")), _num((item or {}).get("ctime"))
                    if vmid is not None and ctime > backups.setdefault(vmid, {}).get("ok", 0):
                        backups[vmid]["ok"] = ctime
        self.slow = {
            "disks": disks,
            "updates": updates,
            # None: neither the logs nor the files could be read, so nothing
            # is said about backups.
            "backups": backups if jobs is not None and readable else None,
            "covered": covered_by(jobs or [], guests) if jobs is not None else set(),
        }

    async def _read_backup_runs(self, node: str, runs: list[Any], backups: dict[int, dict[str, Any]]) -> None:
        """Fold the backup tasks' outcomes per guest into `backups`."""
        finished = [r for r in runs if isinstance(r, dict) and r.get("upid") and r.get("endtime")]
        wanted = [r["upid"] for r in finished if r["upid"] not in self.backup_logs]
        logs = await asyncio.gather(*(
            self._maybe(f"/nodes/{quote(node)}/tasks/{quote(upid, safe='')}/log", start=0, limit=5000)
            for upid in wanted))
        for upid, lines in zip(wanted, logs):
            if isinstance(lines, list):
                self.backup_logs[upid] = backup_outcomes(
                    [str(line.get("t") or "") for line in lines if isinstance(line, dict)])
        # Keep only what the task list still names.
        names = {r["upid"] for r in finished}
        self.backup_logs = {k: v for k, v in self.backup_logs.items() if k in names or k in wanted}
        for run in finished:
            when = _num(run.get("endtime"))
            for vmid, (ok, error) in (self.backup_logs.get(run["upid"]) or {}).items():
                entry = backups.setdefault(vmid, {})
                if ok and when > entry.get("ok", 0):
                    entry["ok"] = when
                elif not ok and when > entry.get("failed", 0):
                    entry["failed"], entry["error"] = when, error or str(run.get("status") or "")

    def _sample(self, resources: list[dict[str, Any]], now: float) -> None:
        """Keep each running guest's CPU reading, and its network rate since the last poll."""
        running: set[int] = set()
        for r in resources:
            vmid = _int(r.get("vmid"))
            if r.get("type") not in ("qemu", "lxc") or vmid is None or r.get("status") != "running":
                continue
            running.add(vmid)
            kept = [s for s in self.recent.get(vmid, []) if now - s[0] < RECENT_SECONDS]
            self.recent[vmid] = kept + [(now, _num(r.get("cpu")))]
            netin, netout = _num(r.get("netin")), _num(r.get("netout"))
            before = self.counters.get(vmid)
            if before is None or netin < before[1] or netout < before[2]:
                # First seen, or its counters started again from zero after a
                # restart: no rate until the next pair.
                self.counters[vmid] = (now, netin, netout)
                self.rates.pop(vmid, None)
            elif now - before[0] >= 1:
                seconds = now - before[0]
                self.rates[vmid] = [round((netin - before[1]) / seconds), round((netout - before[2]) / seconds)]
                self.counters[vmid] = (now, netin, netout)
            # A read right after the last one (after a power action) waits
            # for the next: the rate is measured over the longer span.
        for kept in (self.recent, self.counters, self.rates):
            for vmid in [v for v in kept if v not in running]:
                del kept[vmid]

    async def _read_history(self, nodes: list[str]) -> None:
        def points(rows: Any, key: str, scale: float = 1.0) -> list[float]:
            values = [round(_num(r.get(key)) * scale, 4) for r in rows or [] if isinstance(r, dict)]
            return values[-HISTORY_POINTS:]

        reads = [self._maybe(f"/nodes/{quote(n)}/rrddata", timeframe="hour", cf="AVERAGE") for n in nodes]
        rows = await asyncio.gather(*reads)
        self.history = {f"node:{node}": {"cpu": points(data, "cpu"), "net": self._net(data)}
                        for node, data in zip(nodes, rows)}

    @staticmethod
    def _net(rows: Any) -> list[float]:
        """The last minute's traffic in and out, bytes a second, as [in, out]."""
        for row in reversed(rows or []):
            if isinstance(row, dict) and ("netin" in row or "netout" in row):
                return [round(_num(row.get("netin"))), round(_num(row.get("netout")))]
        return []

    def _payload(self, resources: list[dict[str, Any]], statuses: dict[str, Any],
                 guests: list[dict[str, Any]], tasks: list[dict[str, Any]], now: float,
                 gpu: dict[str, Any] | None = None) -> dict[str, Any]:
        alerts: list[dict[str, Any]] = []
        nodes = []
        node_count = sum(1 for r in resources if r.get("type") == "node")
        for r in resources:
            if r.get("type") != "node":
                continue
            name = str(r.get("node") or "")
            status = statuses.get(name) or {}
            online = r.get("status") == "online"
            if not online:
                alerts.append({"level": "bad", "kind": "node_offline", "node": name})
            memory = status.get("memory") or {}
            rootfs = status.get("rootfs") or {}
            swap = status.get("swap") or {}
            history = self.history.get(f"node:{name}", {})
            nodes.append({
                "name": name,
                "online": online,
                "cpu": _num(status.get("cpu", r.get("cpu"))),
                "cores": _num((status.get("cpuinfo") or {}).get("cpus") or r.get("maxcpu")),
                "cpu_model": str((status.get("cpuinfo") or {}).get("model") or ""),
                "mem": _num(memory.get("used", r.get("mem"))),
                "maxmem": _num(memory.get("total", r.get("maxmem"))),
                "swap": _num(swap.get("used")),
                "maxswap": _num(swap.get("total")),
                "rootfs": _num(rootfs.get("used", r.get("disk"))),
                "maxrootfs": _num(rootfs.get("total", r.get("maxdisk"))),
                "load": [_num(v) for v in (status.get("loadavg") or [])][:3],
                "uptime": _num(status.get("uptime", r.get("uptime"))),
                "pve": str(status.get("pveversion") or ""),
                "updates": (self.slow.get("updates") or {}).get(name),
                "cpu_history": history.get("cpu", []),
                "net": history.get("net", []),
                # The reporter's host by name; with a single node, that one.
                "gpu": gpu_summary(gpu) if gpu and (gpu.get("host") == name or node_count == 1) else None,
            })

        storages: list[dict[str, Any]] = []
        shared_seen: set[str] = set()
        for r in sorted(resources, key=lambda r: (str(r.get("storage") or ""), str(r.get("node") or ""))):
            if r.get("type") != "storage":
                continue
            entry = {
                "id": str(r.get("storage") or ""),
                "node": str(r.get("node") or ""),
                "type": str(r.get("plugintype") or ""),
                "status": str(r.get("status") or ""),
                "shared": bool(r.get("shared")),
                "content": [c for c in str(r.get("content") or "").split(",") if c],
                "used": _num(r.get("disk")),
                "total": _num(r.get("maxdisk")),
            }
            # A shared storage is listed once per node; once is enough.
            if entry["shared"]:
                if entry["id"] in shared_seen:
                    continue
                shared_seen.add(entry["id"])
            storages.append(entry)
            if entry["status"] != "available":
                alerts.append({"level": "bad", "kind": "storage_down", "storage": entry["id"], "node": entry["node"]})
            elif entry["total"] > 0 and entry["used"] / entry["total"] * 100 >= self.storage_warn:
                percent = round(entry["used"] / entry["total"] * 100)
                alerts.append({"level": "bad" if percent >= 95 else "warn", "kind": "storage_full",
                               "storage": entry["id"], "node": entry["node"], "percent": percent})

        for disk in self.slow.get("disks") or []:
            if disk["health"].upper() not in ("PASSED", "OK", "UNKNOWN", ""):
                alerts.append({"level": "bad", "kind": "disk", "dev": disk["dev"], "node": disk["node"],
                               "health": disk["health"]})

        backups = self.slow.get("backups")
        # With the backups read per guest, a backup task's failure is reported
        # there, by guest, rather than as one "job errors" for the whole run.
        alerts += failed_tasks([t for t in tasks if backups is None or t.get("type") != "vzdump"],
                               now - self.task_days * 86400)
        covered = self.slow.get("covered") or set()
        for guest in guests:
            guest["cpu_recent"] = [round(cpu, 4) for _, cpu in self.recent.get(guest["vmid"], [])]
            guest["net"] = list(self.rates.get(guest["vmid"], []))
            guest["pending"] = (self.pending.get(guest["vmid"]) or {}).get("action", "")
            guest["gpu"] = guest_gpu(gpu, guest["vmid"]) if gpu else None
            record = (backups or {}).get(guest["vmid"]) or {}
            guest["backed_up"] = record.get("ok") if backups is not None else None
            guest["in_backup_job"] = guest["vmid"] in covered
            if backups is None or guest["template"]:
                continue
            last, failed = record.get("ok", 0), record.get("failed", 0)
            if failed > last and now - failed <= self.task_days * 86400:
                alerts.append({"level": "bad", "kind": "backup_failed", "guest": guest["vmid"],
                               "when": round(failed), "status": record.get("error", "")})
            elif guest["in_backup_job"] and (not last or now - last > self.backup_days * 86400):
                alerts.append({"level": "warn", "kind": "backup_old", "guest": guest["vmid"],
                               "name": guest["name"], "when": round(last) if last else None})

        updates = sum(n["updates"] or 0 for n in nodes)
        if updates:
            alerts.append({"level": "info", "kind": "updates", "count": updates})
        alerts.sort(key=lambda a: (LEVELS[a["level"]], -(a.get("when") or 0)))
        worst = min((LEVELS[a["level"]] for a in alerts if a["level"] != "info"), default=None)

        real = [g for g in guests if not g["template"]]
        return {
            "available": True,
            "stale": False,
            "reason": "",
            "error": "",
            "fetched_at": round(now),
            "base_url": self.url,
            "health": "ok" if worst is None else ("bad" if worst == 0 else "warn"),
            "nodes": nodes,
            "guests": guests,
            "storages": storages,
            "disks": self.slow.get("disks") or [],
            "alerts": alerts,
            "counts": {
                "guests": len(real),
                "running": sum(1 for g in real if g["status"] == "running"),
                "stopped": sum(1 for g in real if g["status"] == "stopped"),
            },
            "settings": {"storage_warn": self.storage_warn, "backup_days": self.backup_days},
            # How many of a guest's own samples make its five minutes.
            "recent_samples": max(2, round(RECENT_SECONDS / max(1.0, self.interval))),
            # The one picker in a tile's options: a guest for the guest view,
            # a storage for the storage view.
            "choices": [{"value": f"guest:{g['vmid']}", "label": f"Guest: {guest_label(g)}"} for g in real]
                       + [{"value": f"storage:{s['node']}/{s['id']}",
                           "label": "Storage: " + s["id"] + ("" if s["shared"] else f" ({s['node']})")}
                          for s in storages],
        }

    # ------------------------------------------------------------- power

    async def command(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        if action != "power":
            raise NotImplementedError
        if self.client is None:
            return {"ok": False, "error": "Proxmox is not set up"}
        what = str(args.get("action") or "")
        vmid = args.get("vmid")
        if what not in POWER:
            return {"ok": False, "error": "unknown action"}
        if isinstance(vmid, bool) or not isinstance(vmid, int):
            return {"ok": False, "error": "no guest given"}
        guest = next((g for g in (self.last or {}).get("guests") or [] if g["vmid"] == vmid), None)
        if guest is None:
            return {"ok": False, "error": "no such guest"}
        if guest["status"] != POWER[what]:
            return {"ok": False, "error": f"the guest is {guest['status']}"}
        if vmid in self.pending:
            return {"ok": False, "error": "already busy"}
        path = f"/nodes/{quote(guest['node'])}/{guest['type']}/{vmid}/status/{what}"
        try:
            response = await self.client.post(path)
            response.raise_for_status()
            upid = str((response.json() or {}).get("data") or "")
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            reason = _reason(exc)
            logger.info(f"proxmox: {what} {vmid}: {reason}")
            return {"ok": False, "error": "no permission" if reason == "HTTP 403" else reason}
        logger.info(f"proxmox: {what} {guest_label(guest)}")
        self.pending[vmid] = {"action": what, "since": time.time()}
        if self.last:
            # A new payload, not this one changed in place: the hub sends on
            # only what differs from what it sent last, and that is this one.
            self.last = {**self.last, "guests": [{**g, "pending": what} if g["vmid"] == vmid else g
                                                 for g in self.last.get("guests") or []]}
            await self.emit(self.last)
        task = asyncio.create_task(self._follow(guest["node"], upid, vmid))
        self._waits.add(task)
        task.add_done_callback(self._waits.discard)
        return {"ok": True}

    async def _follow(self, node: str, upid: str, vmid: int) -> None:
        """Wait for the task to end, then read everything again and send it."""
        ended = time.time() + TASK_WAIT
        try:
            while upid and time.time() < ended:
                await asyncio.sleep(2)
                status = await self._maybe(f"/nodes/{quote(node)}/tasks/{quote(upid, safe='')}/status")
                if isinstance(status, dict) and status.get("status") == "stopped":
                    break
        finally:
            self.pending.pop(vmid, None)
        with contextlib.suppress(Exception):
            # The new state, and the task in the list if it failed.
            self.history_at = 0.0
            await self.emit(await self.refresh())
