#!/usr/bin/env python3
"""Store archives: dist/<id>-<version>.zip for every plugin, or the ones named.

    python3 tools/pack.py                 # all of them
    python3 tools/pack.py proxmox cider   # these

Each archive holds the plugin's folder as its top level, as the store takes
it, and nothing the plugin does not need: no `__pycache__`, no compiled
files, no hidden files, no links. Every entry gets the same date, so the
same files always make the same archive.

The store refuses a version it already has: raise `version` in the
manifest before packing a change to submit.
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
STAMP = (2020, 1, 1, 0, 0, 0)


def plugins() -> list[Path]:
    return sorted(p.parent for p in ROOT.glob("*/manifest.json"))


def wanted(path: Path, folder: Path) -> bool:
    parts = path.relative_to(folder).parts
    return (path.is_file() and not path.is_symlink()
            and not any(part == "__pycache__" or part.startswith(".") for part in parts)
            and path.suffix not in (".pyc", ".pyo"))


def pack(folder: Path) -> Path:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    plugin_id, version = manifest.get("id"), manifest.get("version")
    if plugin_id != folder.name:
        raise SystemExit(f"{folder.name}: the manifest's id is {plugin_id!r}, not the folder's name")
    if not version:
        raise SystemExit(f"{folder.name}: the manifest has no version")
    DIST.mkdir(exist_ok=True)
    target = DIST / f"{plugin_id}-{version}.zip"
    files = sorted(p for p in folder.rglob("*") if wanted(p, folder))
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            entry = zipfile.ZipInfo(f"{plugin_id}/{path.relative_to(folder).as_posix()}", STAMP)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, path.read_bytes())
    print(f"{target.relative_to(ROOT)}  ({len(files)} files)")
    return target


def main(names: list[str]) -> None:
    found = {p.name: p for p in plugins()}
    unknown = [n for n in names if n not in found]
    if unknown:
        raise SystemExit(f"no such plugin: {', '.join(unknown)} (there are: {', '.join(found)})")
    for name in names or list(found):
        pack(found[name])


if __name__ == "__main__":
    main(sys.argv[1:])
