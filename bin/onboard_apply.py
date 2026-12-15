"""Serialize spawn defaults across all state roots that share one config."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from usage_runtime import FileLock

ROOT = Path(__file__).resolve().parent.parent


def apply(conf: Path, kind: str, model: str, effort: str) -> None:
    lock = FileLock(conf.parent / ".lantern" / "apply.lock")
    try:
        if not lock.acquire():
            raise RuntimeError("another apply is already running")
        # Only the lock owner can publish. A shell that outlives this process
        # can finish editing its private copy without changing the live file.
        with tempfile.TemporaryDirectory(dir=conf.parent) as directory:
            draft = Path(directory) / "helper.conf"
            shutil.copyfile(conf if conf.exists() else ROOT / "helper.conf.example", draft)
            script = 'HELPER_SPAWN_KIND=; . "$1" && helper_parse_conf "$2" || exit 1; shift; '
            if kind:
                script += 'helper_conf_set_keys "$@" || exit 1; '
            # Check the resulting default under the same lock, including --keep.
            script += 'printf "%s" "$HELPER_SPAWN_KIND"'
            selected = subprocess.check_output([
                "sh", "-c", script, "onboard", (ROOT / "lib.sh").as_posix(), draft.as_posix(),
                "HELPER_SPAWN_KIND", kind, "HELPER_SPAWN_MODEL", model, "HELPER_SPAWN_EFFORT", effort])
            if selected.lower() == b"gemini":
                raise ValueError("Gemini seats are unsupported on Desktop. Choose a different spawn kind.")
            if kind or not conf.exists():
                draft.replace(conf)
    finally:
        lock.close()


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]), *sys.argv[2:])
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"onboard apply: {exc}")
