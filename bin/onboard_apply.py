"""Serialize edits across all state roots that share one config."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from model_catalog import gemini_route_info
from usage_runtime import FileLock

ROOT = Path(__file__).resolve().parent.parent


def apply(conf: Path, kind: str, model: str, effort: str) -> None:
    if kind == "gemini":
        gemini_route_info(f"{model} {effort}".strip())
    pairs = {"HELPER_SPAWN_KIND": kind, "HELPER_SPAWN_MODEL": model, "HELPER_SPAWN_EFFORT": effort}
    edit_config(conf, pairs if kind else {})


def edit_config(conf: Path, pairs: dict[str, str], guard=None) -> None:
    lock = FileLock(conf.parent / ".lantern" / "apply.lock")
    try:
        if not lock.acquire():
            raise RuntimeError("another apply is already running")
        if guard:
            guard(conf)
        # Only the lock owner can publish. A shell that outlives this process
        # can finish editing its private copy without changing the live file.
        with tempfile.TemporaryDirectory(dir=conf.parent) as directory:
            draft = Path(directory) / "helper.conf"
            shutil.copyfile(conf if conf.exists() else ROOT / "helper.conf.example", draft)
            script = '. "$1" && helper_parse_conf "$2" || exit 1; shift; '
            if pairs:
                script += 'helper_conf_set_keys "$@"'
            crlf = b"\r\n" in draft.read_bytes()
            subprocess.run(["sh", "-c", script, "onboard", (ROOT / "lib.sh").as_posix(),
                            draft.as_posix(), *(arg for pair in pairs.items() for arg in pair)], check=True)
            if pairs and crlf:
                draft.write_bytes(draft.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            if pairs or not conf.exists():
                draft.replace(conf)
    finally:
        lock.close()


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]), *sys.argv[2:])
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"onboard apply: {exc}")
