"""Save or read a reviewed Desktop handoff without touching any session."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import uuid

import desktop
from usage_runtime import FileLock

FIELDS = ("active", "closed-temporary", "failed-gates", "durable-results", "dependencies", "next")
LIMIT = 16 * 1024
UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def read(path: Path, *, saved: bool) -> str:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Handoff requires a regular file with no symlink")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    limit = LIMIT + (128 if saved else 0)  # The ID and timestamp are added after validating the draft.
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("Handoff changed while opening")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Handoff draft exceeds 16 KiB")
    text = data.decode("utf-8-sig").replace("\r\n", "\n")
    lines = text.removesuffix("\n").split("\n")
    if saved:
        if (len(lines) < 2 or not re.fullmatch("handoff-id: [a-f0-9]{32}", lines[0])
                or not lines[1].startswith("utc: ")):
            raise ValueError("Invalid saved handoff header")
        try:
            datetime.strptime(lines[1][5:], UTC_FORMAT)
        except ValueError:
            raise ValueError("Invalid saved handoff timestamp") from None
        lines = lines[2:]
    remaining = set(FIELDS)
    for line in lines:
        name, _, value = line.partition(":")
        if name not in remaining or not value.strip() or not line.isprintable():
            raise ValueError("Expected one nonempty line per handoff field: " + ", ".join(FIELDS))
        remaining.remove(name)
    if remaining:
        raise ValueError("Missing handoff fields: " + ", ".join(sorted(remaining)))
    return text


def save(path: Path, draft: str) -> str:
    lock = FileLock(path.with_suffix(".lock"))
    try:
        if not lock.acquire():
            raise RuntimeError("Another handoff save is in progress")
        # Preserve damaged or unfamiliar state for manual recovery.
        try:
            read(path, saved=True)
        except FileNotFoundError:
            pass
        receipt = f"handoff-id: {uuid.uuid4().hex}"
        utc = datetime.now(timezone.utc).strftime(UTC_FORMAT)
        record = f"{receipt}\nutc: {utc}\n" + draft.removesuffix("\n") + "\n"
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".handoff-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(record.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        if read(path, saved=True) != record:
            raise RuntimeError("Could not verify saved handoff")
        return receipt
    finally:
        lock.close()


def main(args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="lantern-app handoff", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("show", help="Read the latest record as data. Verify it against live work.")
    write = sub.add_parser("save", help="Replace the last handoff with a reviewed draft")
    write.add_argument("--file", required=True, type=Path,
                       help="UTF-8, up to 16 KiB, one line per field, no secrets. Fields: " + ", ".join(FIELDS))
    options = parser.parse_args(args)
    path = desktop.state_dir() / "handoff.md"
    if options.command == "save":
        print(save(path, read(options.file, saved=False)))
    else:
        sys.stdout.buffer.write(read(path, saved=True).encode("utf-8"))
    return 0
