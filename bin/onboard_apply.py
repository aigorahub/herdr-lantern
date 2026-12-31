"""Serialize edits across all state roots that share one config."""
from __future__ import annotations

from codecs import BOM_UTF8
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from model_catalog import gemini_route_info
from usage_runtime import FileLock

ROOT = Path(__file__).resolve().parent.parent


def apply(conf: Path, kind: str, model: str, effort: str) -> None:
    if kind == "gemini":
        gemini_route_info(f"{model} {effort}".strip())
    pairs = {"HELPER_SPAWN_KIND": kind, "HELPER_SPAWN_MODEL": model, "HELPER_SPAWN_EFFORT": effort}
    edit_config(conf, pairs if kind else {})


@contextmanager
def config_lock(conf: Path):
    lock = FileLock(conf.parent / ".lantern" / "apply.lock")
    try:
        if not lock.acquire():
            raise RuntimeError("another apply is already running")
        yield
    finally:
        lock.close()


def edit_config(conf: Path, pairs: dict[str, str], guard=None, *, shell="sh", remove=()) -> None:
    with config_lock(conf):
        target = conf.resolve()
        original = target.read_bytes() if target.exists() else None
        # Only the lock owner can publish. A shell that outlives this process
        # can finish editing its private copy without changing the live file.
        with tempfile.TemporaryDirectory(dir=target.parent) as directory:
            draft = Path(directory) / "helper.conf"
            source = original if original is not None else (ROOT / "helper.conf.example").read_bytes()
            # Key replacement and removal match at byte zero.
            source = source.removeprefix(BOM_UTF8)
            if remove:
                keys = tuple(key.encode() + b"=" for key in remove)
                source = b"\n".join(line for line in source.split(b"\n") if not line.startswith(keys))
            draft.write_bytes(source)
            if guard:
                guard(draft)
            script = '. "$1" && helper_parse_conf "$2" || exit 1; shift; '
            if sys.platform != "win32" and "HELPER_KATA_PROJECT" in pairs:
                script = "export LC_ALL=C; " + script
            if pairs:
                script += 'helper_conf_set_keys "$@"'
            subprocess.run([shell, "-c", script, "onboard", (ROOT / "lib.sh").as_posix(),
                            draft.as_posix(), *(arg for pair in pairs.items() for arg in pair)], check=True)
            if pairs and b"\r\n" in (original or source):
                draft.write_bytes(draft.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            if pairs or remove or original is None:
                # A manual editor does not take apply.lock.
                current = target.read_bytes() if target.exists() else None
                if current != original or conf.resolve() != target:
                    raise RuntimeError("helper.conf changed during the edit. Retry with the new settings.")
                draft.replace(target)


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]), *sys.argv[2:])
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"onboard apply: {exc}")
