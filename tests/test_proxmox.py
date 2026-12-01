"""The proxmox module against a fake Proxmox VE API.

    PYTHONPATH=~/.local/share/edge-dashboard/app \\
        ~/.local/share/edge-dashboard/app/.venv/bin/python tests/test_proxmox.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
import types
from pathlib import Path

from urllib.parse import unquote

import httpx

PLUGIN = Path(__file__).resolve().parent.parent / "proxmox"
NOW = time.time()
DAY = 86400


def load() -> types.ModuleType:
    if "edge_plugins" not in sys.modules:
        namespace = types.ModuleType("edge_plugins")
        namespace.__path__ = []
        sys.modules["edge_plugins"] = namespace
    spec = importlib.util.spec_from_file_location(
        "edge_plugins.proxmox", PLUGIN / "module.py", submodule_search_locations=[str(PLUGIN)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def ct(vmid, name, status="running", cpu=0.05, mem=1.0e9, disk=4.0e9):
    return {"type": "lxc", "id": f"lxc/{vmid}", "vmid": vmid, "name": name, "node": "pve1",
            "status": status, "cpu": cpu if status == "running" else 0, "maxcpu": 4,
            "mem": mem if status == "running" else 0, "maxmem": 4.0e9, "disk": disk, "maxdisk": 16.0e9,
            "uptime": 3600 if status == "running" else 0, "template": 0, "tags": "media",
            "netin": 0, "netout": 0}


RESOURCES = [
    {"type": "node", "id": "node/pve1", "node": "pve1", "status": "online", "cpu": 0.12,
     "maxcpu": 20, "mem": 20.0e9, "maxmem": 32.0e9, "disk": 30.0e9, "maxdisk": 47.0e9, "uptime": 86400},
    ct(100, "plex", cpu=0.31), ct(101, "tautulli"), ct(102, "sonarr"), ct(103, "radarr"),
    ct(104, "jellyfin", status="stopped"),
    {"type": "storage", "id": "storage/pve1/local", "storage": "local", "node": "pve1",
     "status": "available", "plugintype": "dir", "shared": 0, "content": "vztmpl,iso,import",
     "disk": 30.0e9, "maxdisk": 47.0e9},
    {"type": "storage", "id": "storage/pve1/local-lvm", "storage": "local-lvm", "node": "pve1",
     "status": "available", "plugintype": "lvmthin", "shared": 0, "content": "images,rootdir",
     "disk": 830.0e9, "maxdisk": 850.0e9},
    {"type": "storage", "id": "storage/pve1/nas-backup", "storage": "nas-backup", "node": "pve1",
     "status": "available", "plugintype": "nfs", "shared": 1, "content": "backup",
     "disk": 2.0e12, "maxdisk": 20.0e12},
]
TASKS = [
    # The weekly backup job is one task for every guest, without an id.
    {"upid": "UPID:pve1:job2", "type": "vzdump", "id": "", "node": "pve1", "status": "job errors",
     "starttime": NOW - 3 * DAY, "endtime": NOW - 3 * DAY + 300},
    # 101 failed to start once but started fine afterwards; 103's shutdown failed.
    {"upid": "b", "type": "vzstart", "id": "101", "node": "pve1", "status": "startup for container '101' failed",
     "starttime": NOW - 5 * DAY, "endtime": NOW - 5 * DAY + 10},
    {"upid": "c", "type": "vzstart", "id": "101", "node": "pve1", "status": "OK",
     "starttime": NOW - 4 * DAY, "endtime": NOW - 4 * DAY + 10},
    {"upid": "f", "type": "vzshutdown", "id": "103", "node": "pve1", "status": "command timed out",
     "starttime": NOW - 2 * DAY, "endtime": NOW - 2 * DAY + 60},
    {"upid": "d", "type": "aptupdate", "id": "", "node": "pve1", "status": "WARNINGS: 1",
     "starttime": NOW - DAY, "endtime": NOW - DAY + 30},
    {"upid": "e", "type": "vzstart", "id": "100", "node": "pve1", "starttime": NOW - 5},  # still running
]
STATUS = {"cpu": 0.12, "loadavg": ["0.52", "0.61", "0.70"], "uptime": 86400,
          "pveversion": "pve-manager/9.0.11", "cpuinfo": {"cpus": 20, "model": "13th Gen Intel(R) Core(TM) i9-13900H"},
          "memory": {"used": 20.0e9, "total": 32.0e9}, "swap": {"used": 0, "total": 8.0e9},
          "rootfs": {"used": 30.0e9, "total": 47.0e9}}
DISKS = [{"devpath": "/dev/nvme0n1", "model": "Samsung 990", "type": "nvme", "size": 1.0e12,
          "health": "PASSED", "wearout": 98},
         {"devpath": "/dev/nvme1n1", "model": "WD SN770", "type": "nvme", "size": 1.0e12,
          "health": "FAILED", "wearout": 40}]
# The backup runs on the node, newest first, and what their logs say per guest.
BACKUP_RUNS = [
    {"upid": "UPID:pve1:job2", "type": "vzdump", "id": "", "status": "job errors",
     "starttime": NOW - 3 * DAY, "endtime": NOW - 3 * DAY + 300},
    {"upid": "UPID:pve1:job1", "type": "vzdump", "id": "", "status": "OK",
     "starttime": NOW - 10 * DAY, "endtime": NOW - 10 * DAY + 300},
    {"upid": "UPID:pve1:job3", "type": "vzdump", "id": "", "starttime": NOW - 60},   # running now
]
LOGS = {
    "UPID:pve1:job2": [
        "INFO: starting new backup job: vzdump 100 101 102 103 104 --storage nas-backup",
        "INFO: Starting Backup of VM 100 (lxc)", "INFO: Finished Backup of VM 100 (00:03:22)",
        "INFO: Starting Backup of VM 101 (lxc)", "INFO: Finished Backup of VM 101 (00:00:15)",
        "INFO: Starting Backup of VM 102 (lxc)",
        "ERROR: Backup of VM 102 failed - unable to create temporary directory",
        "INFO: Starting Backup of VM 103 (lxc)", "INFO: Finished Backup of VM 103 (00:00:36)",
        "INFO: Backup job finished with errors"],
    "UPID:pve1:job1": [
        "INFO: Starting Backup of VM 100 (lxc)", "INFO: Finished Backup of VM 100 (00:03:10)",
        "INFO: Starting Backup of VM 101 (lxc)", "INFO: Finished Backup of VM 101 (00:00:14)",
        "INFO: Starting Backup of VM 102 (lxc)", "INFO: Finished Backup of VM 102 (00:00:30)",
        "INFO: Starting Backup of VM 103 (lxc)", "INFO: Finished Backup of VM 103 (00:00:35)",
        "INFO: Backup job finished successfully"],
}
JOBS = [{"id": "backup-daily", "enabled": 1, "vmid": "100,101,102,103,104", "storage": "nas-backup"}]
BACKUPS = [{"volid": "nas-backup:backup/vzdump-lxc-100.tar.zst", "vmid": 100, "ctime": NOW - 2 * DAY},
           {"volid": "nas-backup:backup/vzdump-lxc-101.tar.zst", "vmid": 101, "ctime": NOW - 3 * DAY},
           {"volid": "nas-backup:backup/vzdump-lxc-102.tar.zst", "vmid": 102, "ctime": NOW - 10 * DAY},
           {"volid": "nas-backup:backup/vzdump-lxc-103.tar.zst", "vmid": 103, "ctime": NOW - 2 * DAY}]
RRD = [{"time": NOW - 60 * i, "cpu": 0.1 + i / 1000, "netin": 1000.0 * i, "netout": 500.0} for i in range(70, 0, -1)]


GPU = {"available": True, "host": "pve1", "interval": 2.0, "busy": 0.62, "freq_mhz": 1100, "max_freq_mhz": 1500,
       "engines": {"render": 0.05, "copy": 0.0, "video": 0.62, "video-enhance": 0.2},
       "clients": [{"pid": 4242, "name": "Plex Transcoder", "vmid": 100,
                    "engines": {"render": 0.05, "copy": 0.0, "video": 0.6, "video-enhance": 0.2}},
                   {"pid": 5151, "name": "jellyfin", "vmid": 104, "engines": {"video": 0.02}}],
       "history": {"video": [0.1, 0.4, 0.62], "render": [0.9, 0.9, 0.0], "copy": []}}


class FakePVE:
    """Answers the API the way Proxmox does; records the calls and the power posts."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.posts: list[str] = []
        self.auth = ""
        self.deny: set[str] = set()
        self.down = False
        self.task_done = False
        #: A watch-only token: Proxmox lists no backup files to it.
        self.hide_backups = False
        self.gpu_auth: str | None = None
        self.gpu_down = False
        self.logs_read: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "gpu.local":
            self.gpu_auth = request.headers.get("authorization", "")
            if self.gpu_down:
                raise httpx.ConnectError("down", request=request)
            return httpx.Response(200, json=GPU)
        path = request.url.path.removeprefix("/api2/json")
        self.calls.append(path)
        self.auth = request.headers.get("authorization", "")
        if self.down:
            raise httpx.ConnectError("down", request=request)
        if any(path.startswith(d) for d in self.deny):
            return httpx.Response(403, json={"data": None})
        if request.method == "POST":
            self.posts.append(path)
            return httpx.Response(200, json={"data": "UPID:pve1:0001:task"})
        data = {
            "/cluster/resources": RESOURCES,
            "/cluster/tasks": TASKS,
            "/cluster/backup": JOBS,
            "/nodes/pve1/status": STATUS,
            "/nodes/pve1/disks/list": DISKS,
            "/nodes/pve1/apt/update": [{"Package": "pve-manager"}, {"Package": "zfsutils"}],
            "/nodes/pve1/storage": [{"storage": "nas-backup", "active": 1}],
            "/nodes/pve1/storage/nas-backup/content": BACKUPS,
        }.get(path)
        if path.endswith("/rrddata"):
            data = RRD
        if path == "/nodes/pve1/storage/nas-backup/content" and self.hide_backups:
            data = []
        if path == "/nodes/pve1/tasks" and request.url.params.get("typefilter") == "vzdump":
            data = BACKUP_RUNS
        if path.startswith("/nodes/pve1/tasks/") and path.endswith("/log"):
            upid = unquote(path.split("/")[4])
            self.logs_read.append(upid)
            data = [{"n": i + 1, "t": line} for i, line in enumerate(LOGS.get(upid, []))]
        if "/tasks/" in path and path.endswith("/status"):
            data = {"status": "stopped" if self.task_done else "running", "exitstatus": "OK"}
        if data is None:
            return httpx.Response(404, json={"data": None})
        return httpx.Response(200, json={"data": data})


async def make(plugin, fake: FakePVE, **config):
    mod = plugin.ProxmoxModule({"url": "https://pm.example/", "token_id": "root@pam!edgedash",
                                "token_secret": "s3cret", **config})
    mod.transport = httpx.MockTransport(fake.handler)
    await mod.setup()
    return mod


async def main() -> None:
    plugin = load()

    assert (await plugin.ProxmoxModule({}).poll()) == {"available": False, "reason": "not_configured"}
    print("ok  proxmox: nothing to do without an address and a token")

    fake = FakePVE()
    mod = await make(plugin, fake)
    data = await mod.poll()
    assert fake.auth == "PVEAPIToken=root@pam!edgedash=s3cret"
    assert "s3cret" not in str(data), "the token never goes out"
    node = data["nodes"][0]
    assert node["name"] == "pve1" and node["online"] and node["cores"] == 20
    assert node["load"] == [0.52, 0.61, 0.70] and node["pve"].startswith("pve-manager")
    assert node["updates"] == 2 and len(node["cpu_history"]) == plugin.HISTORY_POINTS
    assert [g["vmid"] for g in data["guests"]] == [100, 101, 102, 103, 104]
    assert data["counts"] == {"guests": 5, "running": 4, "stopped": 1}
    plex = data["guests"][0]
    assert plex["name"] == "plex" and plex["cpu"] == 0.31 and plex["tags"] == ["media"]
    assert plex["backed_up"] == NOW - 2 * DAY and plex["in_backup_job"], "the newest: its file"
    assert data["guests"][1]["backed_up"] == NOW - 3 * DAY + 300, "101: from the log"
    assert plex["cpu_recent"] == [0.31] and plex["net"] == [], "one poll: one sample, no rate yet"
    assert "cpu_history" not in plex and not any(c.endswith("/lxc/100/rrddata") for c in fake.calls), \
        "a guest's five minutes need no read of their own"
    assert data["recent_samples"] == 20, "five minutes of 15-second polls"
    print("ok  proxmox: the node, the guests, their history")

    # A guest's last five minutes: a sample a poll, rates from the byte counters.
    real_time, clock = plugin.time, [NOW]
    plugin.time = types.SimpleNamespace(time=lambda: clock[0])
    saved = [dict(r) for r in RESOURCES]
    row = next(r for r in RESOURCES if r.get("vmid") == 100)
    try:
        sampler = await make(plugin, FakePVE())

        async def plex_now():
            return next(g for g in (await sampler.poll())["guests"] if g["vmid"] == 100)

        for step in range(25):
            row["cpu"] = step / 100
            row["netin"] += 15 * 2000
            row["netout"] += 15 * 100
            got = await plex_now()
            clock[0] += 15
        assert len(got["cpu_recent"]) == 20 and got["cpu_recent"][-1] == 0.24, got["cpu_recent"]
        assert got["cpu_recent"][0] == 0.05, "older than five minutes is gone"
        assert got["net"] == [2000, 100], got["net"]
        assert (await plex_now())["net"] == [0, 0], "nothing moved in the last 15 seconds"
        # A read right after the last one waits for the next for its rate.
        row["netin"] += 4000
        assert (await plex_now())["net"] == [0, 0]
        clock[0] += 1
        row["netin"] += 4000
        assert (await plex_now())["net"] == [8000, 0], "measured from the last pair used"
        clock[0] += 15
        row["netin"], row["netout"] = 10, 10
        assert (await plex_now())["net"] == [], "counters from zero after a restart: no rate"
        row["status"] = "stopped"
        assert (await plex_now())["cpu_recent"] == [], "stopped: nothing kept"
    finally:
        plugin.time = real_time
        RESOURCES[:] = saved
    print("ok  proxmox: five minutes of samples and network rates per guest")

    kinds = [(a["level"], a["kind"], a.get("guest") or a.get("storage") or a.get("dev") or a.get("count"))
             for a in data["alerts"]]
    assert ("bad", "backup_failed", 102) in kinds, "102's backup failed in the last run"
    failed = next(a for a in data["alerts"] if a["kind"] == "backup_failed")
    assert failed["status"] == "unable to create temporary directory"
    assert not any(a["kind"] == "task" and a["task"] == "vzdump" for a in data["alerts"]), \
        "the run's 'job errors' is told per guest instead"
    assert ("bad", "task", 103) in kinds, "103's failed shutdown"
    assert not any(k[1] == "task" and k[2] == 101 for k in kinds), "101 started fine afterwards"
    assert ("warn", "task", None) in kinds, "a task with warnings"
    assert ("warn", "backup_old", 104) in kinds, "104 is in the job and was never backed up"
    assert not any(k[1] in ("backup_old", "backup_failed") and k[2] in (100, 101, 103) for k in kinds)
    assert data["guests"][2]["backed_up"] == NOW - 10 * DAY + 300, "102's last good one"
    assert sorted(fake.logs_read) == ["UPID:pve1:job1", "UPID:pve1:job2"], "finished runs only"
    assert ("bad", "storage_full", "local-lvm") in kinds, "97 percent full: past 95 is a problem"
    assert not any(k[2] == "local" for k in kinds), "64 percent is fine"
    assert ("bad", "disk", "/dev/nvme1n1") in kinds and not any(k[2] == "/dev/nvme0n1" for k in kinds)
    assert ("info", "updates", 2) in kinds
    assert data["alerts"][0]["level"] == "bad" and data["alerts"][-1]["level"] == "info", "worst first"
    assert data["health"] == "bad"
    print("ok  proxmox: failed and overdue backups, full storage, a failing disk, updates")

    choices = {c["value"]: c["label"] for c in data["choices"]}
    assert data["choices"][0] == {"value": "guest:100", "label": "Guest: CT 100 · plex"}
    assert choices["storage:pve1/local-lvm"] == "Storage: local-lvm (pve1)"
    assert choices["storage:pve1/nas-backup"] == "Storage: nas-backup", "shared: once, without a node"
    assert "guest_choices" not in data and "storage_choices" not in data
    print("ok  proxmox: one list for the tile's picker, under plain `choices`")

    # The slow reads wait their turn; the fast ones do not.
    calls = len(fake.calls)
    await mod.poll()
    later = fake.calls[calls:]
    assert "/cluster/resources" in later and "/nodes/pve1/disks/list" not in later
    # And a finished run's log is read once, not every ten minutes.
    await mod.refresh(force_slow=True)
    assert sorted(fake.logs_read) == ["UPID:pve1:job1", "UPID:pve1:job2"]
    print("ok  proxmox: disks, updates and backups only every ten minutes, each log once")

    # A watch-only token sees no backup files: the logs still tell.
    watch = FakePVE()
    watch.hide_backups = True
    seen = await (await make(plugin, watch)).poll()
    assert seen["guests"][0]["backed_up"] == NOW - 3 * DAY + 300
    assert not any(a["kind"] == "backup_old" and a["guest"] in (100, 101, 103) for a in seen["alerts"])
    print("ok  proxmox: backups from the task logs when the files are hidden")

    # A token that may not list disks or backups: the rest still shows.
    limited = FakePVE()
    limited.deny = {"/nodes/pve1/disks", "/cluster/backup", "/nodes/pve1/apt"}
    data2 = await (await make(plugin, limited)).poll()
    assert data2["available"] and data2["disks"] == []
    assert not any(a["kind"] in ("disk", "backup_old", "updates") for a in data2["alerts"])
    assert data2["guests"][0]["backed_up"] is None
    # Without the backups per guest, the run's failure is still told, as a whole.
    assert any(a["kind"] == "task" and a["task"] == "vzdump" and a["level"] == "bad" for a in data2["alerts"])
    print("ok  proxmox: what the token may not read is left out, not an error")

    # Power: only what fits the guest's state, then the task is followed.
    bad_requests = [({"vmid": 100, "action": "start"}, "running"),
                    ({"vmid": 104, "action": "reboot"}, "stopped"),
                    ({"vmid": 999, "action": "start"}, "no such guest"),
                    ({"vmid": "100", "action": "shutdown"}, "no guest"),
                    ({"vmid": 100, "action": "destroy"}, "unknown")]
    for args, said in bad_requests:
        answer = await mod.command("power", args)
        assert answer["ok"] is False and said in answer["error"], (args, answer)
    assert fake.posts == []
    sent = []

    async def emitter(name, payload):
        sent.append(payload)

    mod.bind(emitter)
    before = mod.last
    before_guest = before["guests"][4]
    assert await mod.command("power", {"vmid": 104, "action": "start"}) == {"ok": True}
    assert sent[-1] is not before and before_guest["pending"] == "", "a new payload, or the hub drops it as unchanged"
    assert fake.posts == ["/nodes/pve1/lxc/104/status/start"]
    assert sent[-1]["guests"][4]["pending"] == "start"
    assert (await mod.command("power", {"vmid": 104, "action": "start"}))["error"] == "already busy"
    fake.task_done = True
    await asyncio.gather(*mod._waits)
    assert 104 not in mod.pending and sent[-1]["guests"][4]["pending"] == ""
    assert any("/tasks/" in c for c in fake.calls)
    print("ok  proxmox: start, shutdown, reboot only where they fit; the task is followed")

    denied = FakePVE()
    denied.deny = {"/nodes/pve1/lxc/100/status/shutdown"}
    other = await make(plugin, denied)
    await other.poll()
    assert await other.command("power", {"vmid": 100, "action": "shutdown"}) == {"ok": False, "error": "no permission"}
    print("ok  proxmox: a token without power rights says so")

    # The GPU reporter: the host's engines, each guest's share, never the token.
    seen_gpu = FakePVE()
    with_gpu = await make(plugin, seen_gpu, gpu_url="http://gpu.local:9101/gpu")
    data3 = await with_gpu.poll()
    assert seen_gpu.gpu_auth == "", "the Proxmox token never goes to the reporter"
    host_gpu = data3["nodes"][0]["gpu"]
    assert host_gpu["busy"] == 0.62 and host_gpu["engines"]["video"] == 0.62 and host_gpu["freq_mhz"] == 1100
    assert host_gpu["video_history"] == [0.1, 0.4, 0.62]
    assert host_gpu["busy_avg"] == 0.6, "the busiest class on average, not the busiest right now"
    assert plugin.gpu_summary({"engines": {"video": 0.3}})["busy_avg"] is None, "no history yet: no average"
    by_id = {g["vmid"]: g for g in data3["guests"]}
    assert by_id[100]["gpu"] == {"busy": 0.6, "engines": {"render": 0.05, "copy": 0.0, "video": 0.6, "video-enhance": 0.2}}
    assert by_id[104]["gpu"]["busy"] == 0.02 and by_id[101]["gpu"] is None
    seen_gpu.gpu_down = True
    data4 = await with_gpu.poll()
    assert data4["available"] and data4["nodes"][0]["gpu"] is None and by_id[100]["gpu"]
    assert data["nodes"][0]["gpu"] is None, "no reporter set up: no GPU"
    print("ok  proxmox: GPU from the reporter for the host and each guest, without the token")

    # The host goes away: the last picture stays, marked stale.
    fake.down = True
    stale = await mod.poll()
    assert stale["available"] and stale["stale"] and stale["error"] == "cannot connect"
    fresh = FakePVE()
    fresh.deny = {"/cluster"}
    assert (await (await make(plugin, fresh)).poll()) == {"available": False, "reason": "auth", "error": "HTTP 403"}
    # A token without any rights: Proxmox still names the node, nothing more.
    bare = FakePVE()
    bare.deny = {"/nodes/pve1"}
    real_resources = list(RESOURCES)
    RESOURCES[:] = [{"type": "node", "id": "node/pve1", "node": "pve1", "status": "online"}]
    try:
        assert (await (await make(plugin, bare)).poll()) == {"available": False, "reason": "permissions", "error": ""}
    finally:
        RESOURCES[:] = real_resources
    try:
        await mod.command("delete", {})
        raise AssertionError("unknown command must raise")
    except NotImplementedError:
        pass
    print("ok  proxmox: unreachable, refused, unknown command")

    assert plugin.covered_by([{"enabled": 1, "all": 1, "exclude": "103"}],
                             [{"vmid": 100, "node": "n"}, {"vmid": 103, "node": "n"}]) == {100}
    assert plugin.covered_by([{"enabled": 0, "vmid": "100"}], []) == set()
    print("all passed")


if __name__ == "__main__":
    asyncio.run(main())
