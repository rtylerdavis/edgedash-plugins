"""The GPU reporter (proxmox-gpu/edgedash-gpu.py) against a fake /proc and sysfs.

    python3 tests/test_gpu_reporter.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent / "proxmox-gpu" / "edgedash-gpu.py"
spec = importlib.util.spec_from_file_location("edgedash_gpu", HOST)
gpu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gpu)


def process(proc: Path, pid: int, name: str, cgroup: str, fds: dict[int, tuple[str, str]]) -> None:
    """A fake /proc/<pid>: its name, cgroup, and fds pointing where `fds` says, with fdinfo."""
    base = proc / str(pid)
    (base / "fd").mkdir(parents=True, exist_ok=True)
    (base / "fdinfo").mkdir(exist_ok=True)
    (base / "comm").write_text(name + "\n")
    (base / "cgroup").write_text(cgroup + "\n")
    for fd, (target, info) in fds.items():
        link = base / "fd" / str(fd)
        if link.is_symlink():
            link.unlink()
        os.symlink(target, link)
        (base / "fdinfo" / str(fd)).write_text(info)


def fdinfo(client: int, video: int, render: int = 0, enhance: int = 0) -> str:
    return (f"pos:\t0\nflags:\t02100002\ndrm-driver:\ti915\ndrm-client-id:\t{client}\n"
            f"drm-pdev:\t0000:00:02.0\ndrm-engine-render:\t{render} ns\ndrm-engine-copy:\t0 ns\n"
            f"drm-engine-video:\t{video} ns\ndrm-engine-capacity-video:\t2\n"
            f"drm-engine-video-enhance:\t{enhance} ns\n")


def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="gpu-reporter-"))
    proc, sysfs = root / "proc", root / "drm"
    proc.mkdir()
    (sysfs / "card0").mkdir(parents=True)
    (sysfs / "card0" / "gt_act_freq_mhz").write_text("1100\n")
    (sysfs / "card0" / "gt_RP0_freq_mhz").write_text("1500\n")
    (proc / "self").mkdir()   # not a pid: skipped

    # Plex's transcoder in CT 100, holding the render node open twice (one client).
    plex_cg = "0::/lxc/100/ns/system.slice/plexmediaserver.service"
    process(proc, 4242, "Plex Transcoder", plex_cg, {
        5: ("/dev/dri/renderD128", fdinfo(7, video=0, render=0, enhance=0)),
        6: ("/dev/dri/renderD128", fdinfo(7, video=0, render=0, enhance=0)),
        7: ("/var/log/plex.log", "pos:\t0\n"),
    })
    # Jellyfin in CT 104, and something on the host itself.
    process(proc, 5151, "jellyfin", "0::/lxc/104/ns/init.scope", {9: ("/dev/dri/renderD128", fdinfo(8, video=0))})
    process(proc, 6000, "Xorg", "0::/system.slice/display.service", {3: ("/dev/dri/card0", fdinfo(9, video=0))})
    process(proc, 7000, "bash", "0::/user.slice", {0: ("/dev/pts/0", "pos:\t0\n")})

    first = gpu.clients(proc)
    assert set(first) == {"7", "8", "9"}, first
    assert first["7"]["vmid"] == 100 and first["8"]["vmid"] == 104 and first["9"]["vmid"] is None
    assert first["7"]["capacity"] == {"video": 2} and first["7"]["name"] == "Plex Transcoder"
    print("ok  gpu: clients from fdinfo, one per client id, with their container")

    # Two seconds later: Plex used 3 s of video engine time over 2 engines
    # (75 percent of the class) and 0.5 s of render; jellyfin 0.2 s of video.
    wall = 2_000_000_000
    process(proc, 4242, "Plex Transcoder", plex_cg, {
        5: ("/dev/dri/renderD128", fdinfo(7, video=3_000_000_000, render=500_000_000, enhance=200_000_000))})
    process(proc, 5151, "jellyfin", "0::/lxc/104/ns/init.scope",
            {9: ("/dev/dri/renderD128", fdinfo(8, video=200_000_000))})
    engines, per_client = gpu.busy(first, gpu.clients(proc), wall)
    assert engines["video"] == 0.8, engines          # 0.75 + 0.05
    assert engines["render"] == 0.25 and engines["video-enhance"] == 0.1 and engines["copy"] == 0
    plex = next(c for c in per_client if c["vmid"] == 100)
    assert plex["engines"]["video"] == 0.75 and plex["name"] == "Plex Transcoder"
    assert [c["vmid"] for c in per_client] == [100, 104] or [c["vmid"] for c in per_client] == [104, 100]
    assert not any(c["pid"] == 6000 for c in per_client), "idle clients are left out"
    print("ok  gpu: busy share per engine class, capacity counted, per client")

    # A pid reused by another process is not compared with the old one.
    again = gpu.clients(proc)
    again["7"] = {**again["7"], "pid": 9999}
    assert gpu.busy(gpu.clients(proc), again, wall)[1] == []
    print("ok  gpu: a client that changed hands starts afresh")

    assert gpu.frequency(sysfs) == (1100, 1500)
    assert gpu.frequency(root / "nothing") == (None, None)

    sampler = gpu.Sampler(proc, sysfs)
    assert sampler.step()["engines"] == {}, "the first reading has nothing to compare with"
    process(proc, 4242, "Plex Transcoder", plex_cg, {
        5: ("/dev/dri/renderD128", fdinfo(7, video=4_000_000_000, render=500_000_000))})
    time.sleep(0.05)
    latest = sampler.step()
    assert latest["available"] and latest["freq_mhz"] == 1100 and latest["busy"] == 1.0, latest
    assert latest["history"]["video"] == [1.0], latest["history"]
    print("ok  gpu: sampler readings, frequency and history")

    # The HTTP side: /gpu only.
    server_thread = threading.Thread(target=gpu.serve, args=(sampler, "127.0.0.1", 18101), daemon=True)
    server_thread.start()
    time.sleep(0.3)
    body = json.loads(urllib.request.urlopen("http://127.0.0.1:18101/gpu").read())
    assert body["engines"]["video"] == 1.0 and body["clients"][0]["vmid"] == 100
    try:
        urllib.request.urlopen("http://127.0.0.1:18101/etc/passwd")
        raise AssertionError("only /gpu is served")
    except urllib.error.HTTPError as exc:
        assert exc.code == 404
    print("ok  gpu: GET /gpu serves the latest reading, nothing else is served")
    print("all passed")


if __name__ == "__main__":
    main()
