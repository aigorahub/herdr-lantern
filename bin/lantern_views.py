#!/usr/bin/env python3
"""Desktop readout definitions and watcher code fingerprinting."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import field_status as field
from usage_runtime import private_dir

DESKTOP_VIEWS = {
    "field": ("Field Status", "field_status.py"),
    "system": ("Memory & Disk", "system_resources.py"),
    "usage": ("Plan Usage", "plan_usage.py"),
}


def code_stamp(root: Path) -> str:
    """Fingerprint the readout code on disk."""
    digest = hashlib.sha256()
    for path in sorted((root / "bin").glob("*.py")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def record_watcher(state: Path, view: str) -> None:
    """Record the code a starting watcher runs, so setup can replace it after an update."""
    field.write_json(private_dir(state) / f"{view}-watcher.json",
                     {"pid": os.getpid(), "code": code_stamp(Path(__file__).resolve().parent.parent)})


def current_watcher(info: dict, root: Path, state: Path, view: str) -> bool:
    """A running watcher is current only when it recorded the code now on disk."""
    record = field.read_json(state / f"{view}-watcher.json", {})
    return (record.get("code") == code_stamp(root)
            and any(isinstance(proc, dict) and proc.get("pid") == record.get("pid")
                    and matches_watcher(proc, root, state, view)
                    for proc in info.get("foreground_processes") or []))


def matches_watcher(proc: dict, root: Path, state: Path, view: str) -> bool:
    argv = proc.get("argv")
    if not isinstance(argv, list) or "watch" not in argv or "--state-dir" not in argv:
        return False
    try:
        script = root / "bin" / DESKTOP_VIEWS[view][1]
        scope = argv[argv.index("--state-dir") + 1]
        return (any(os.path.normcase(str(Path(str(arg)).resolve())) == os.path.normcase(str(script.resolve()))
                    for arg in argv[1:])
                and os.path.normcase(str(Path(scope).resolve())) == os.path.normcase(str(state.resolve())))
    except (IndexError, TypeError, ValueError):
        return False
