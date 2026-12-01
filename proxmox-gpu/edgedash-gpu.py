#!/usr/bin/env python3
"""Intel GPU use on a Proxmox host, served as JSON for the Edge Dash Proxmox tile.

Proxmox does not measure the GPU. A hardware transcode on Quick Sync barely
touches the CPU, so without this the tile cannot tell an idle GPU from a busy
one.

The kernel keeps, per process that has the GPU open, the time each engine
class spent on its work: `drm-engine-<class>: <ns> ns` in
/proc/<pid>/fdinfo/<fd> (the same numbers `intel_gpu_top` shows per client).
Every two seconds this reads them for every process, takes the difference to
the last reading, and works out how busy each engine class was:

    render         3D and compute
    video          encode and decode (Quick Sync: the transcodes)
    video-enhance  scaling, tone mapping
    copy           the blitter

A class with two engines (`drm-engine-capacity-video: 2`) is busy at 100
percent only when both are. Each process is matched to its container or VM
from its cgroup (`/lxc/100/...`, `/qemu.slice/100.scope`).

    GET /gpu   the latest reading (JSON); anything else is 404

It only reads /proc and sysfs and writes nothing. Run as root (reading other
processes' fdinfo needs it), bound to an address only your own network
reaches (it has no login):

    edgedash-gpu.py --listen 192.168.1.10:9101
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

INTERVAL = 2.0
#: Readings kept for the history: two minutes.
HISTORY = 60
DRI = re.compile(r"^/dev/dri/(card|renderD)\d+$")
ENGINE = re.compile(r"^drm-engine-([a-z0-9-]+):\s+(\d+)\s*ns$")
CAPACITY = re.compile(r"^drm-engine-capacity-([a-z0-9-]+):\s+(\d+)$")
GUEST = re.compile(r"/(?:lxc/|lxc\.payload\.|qemu\.slice/)(\d+)(?:[/.]|$)")


def read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def clients(proc: Path) -> dict[str, dict]:
    """Every DRM client now: its engine times, capacities, process and guest.

    Keyed by `drm-client-id`: a process holding the device open twice (or two
    sharing one file) is one client, counted once.
    """
    out: dict[str, dict] = {}
    for pid_dir in proc.iterdir():
        if not pid_dir.name.isdigit():
            continue
        try:
            fds = list((pid_dir / "fd").iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if not DRI.match(target):
                continue
            info = read(pid_dir / "fdinfo" / fd.name)
            client = None
            engines, capacity = {}, {}
            for line in info.splitlines():
                if line.startswith("drm-client-id:"):
                    client = line.split(":", 1)[1].strip()
                elif match := ENGINE.match(line):
                    engines[match.group(1)] = int(match.group(2))
                elif match := CAPACITY.match(line):
                    capacity[match.group(1)] = int(match.group(2))
            if client is None or not engines or client in out:
                continue
            guest = GUEST.search(read(pid_dir / "cgroup"))
            out[client] = {
                "pid": int(pid_dir.name),
                "name": read(pid_dir / "comm").strip(),
                "vmid": int(guest.group(1)) if guest else None,
                "engines": engines,
                "capacity": capacity,
            }
    return out


def busy(before: dict[str, dict], after: dict[str, dict], wall_ns: int) -> tuple[dict, list]:
    """Engine classes' busy share between two readings, overall and per client."""
    total: dict[str, float] = {}
    per_client = []
    for key, now in after.items():
        then = before.get(key)
        if then is None or then["pid"] != now["pid"]:
            continue    # new since the last reading: counted from the next one
        shares = {}
        for name, ns in now["engines"].items():
            spent = max(0, ns - then["engines"].get(name, ns))
            share = spent / (wall_ns * max(1, now["capacity"].get(name, 1)))
            shares[name] = round(min(1.0, share), 4)
            total[name] = total.get(name, 0.0) + share
        if any(shares.values()):
            per_client.append({"pid": now["pid"], "name": now["name"], "vmid": now["vmid"], "engines": shares})
    return {k: round(min(1.0, v), 4) for k, v in total.items()}, per_client


def frequency(sysfs: Path) -> tuple[int | None, int | None]:
    """The GPU's actual and highest frequency in MHz, from the first i915 or xe card."""
    for card in sorted(sysfs.glob("card[0-9]")):
        act = read(card / "gt_act_freq_mhz").strip() or read(card / "gt" / "gt0" / "rps_act_freq_mhz").strip()
        top = read(card / "gt_RP0_freq_mhz").strip() or read(card / "gt_max_freq_mhz").strip()
        if act.isdigit():
            return int(act), int(top) if top.isdigit() else None
    return None, None


class Sampler:
    """Reads every INTERVAL seconds in a thread; `latest` is what GET /gpu sends."""

    def __init__(self, proc: Path = Path("/proc"), sysfs: Path = Path("/sys/class/drm")) -> None:
        self.proc, self.sysfs = proc, sysfs
        self.latest: dict = {"available": False, "reason": "starting"}
        self.history: dict[str, list[float]] = {}
        self._last: tuple[int, dict] | None = None

    def step(self) -> dict:
        now_ns = time.monotonic_ns()
        current = clients(self.proc)
        engines: dict[str, float] = {}
        per_client: list = []
        if self._last is not None:
            engines, per_client = busy(self._last[1], current, max(1, now_ns - self._last[0]))
        self._last = (now_ns, current)
        for name in set(engines) | set(self.history):
            series = self.history.setdefault(name, [])
            series.append(engines.get(name, 0.0))
            del series[:-HISTORY]
        act, top = frequency(self.sysfs)
        self.latest = {
            "available": True,
            "host": socket.gethostname(),
            "interval": INTERVAL,
            "sampled_at": round(time.time(), 1),
            "engines": engines,
            "busy": max(engines.values(), default=0.0),
            "freq_mhz": act,
            "max_freq_mhz": top,
            "clients": sorted(per_client, key=lambda c: -max(c["engines"].values(), default=0)),
            "history": self.history,
        }
        return self.latest

    def run(self) -> None:
        while True:
            try:
                self.step()
            except Exception as exc:     # a reading gone wrong must not end the service
                self.latest = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
            time.sleep(INTERVAL)


def serve(sampler: Sampler, host: str, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.split("?")[0] != "/gpu":
                self.send_error(404)
                return
            body = json.dumps(sampler.latest).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    ThreadingHTTPServer((host, port), Handler).serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--listen", default="127.0.0.1:9101", help="address:port to serve on")
    args = parser.parse_args()
    host, _, port = args.listen.rpartition(":")
    sampler = Sampler()
    threading.Thread(target=sampler.run, daemon=True).start()
    serve(sampler, host, int(port))


if __name__ == "__main__":
    main()
