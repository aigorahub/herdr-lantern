"""Quote argv for cmd.exe /d /s /c.

list2cmdline quotes for CreateProcess. cmd.exe still treats an unquoted
& | < > ^ % as syntax, so a path such as C:\\Work\\R&D is split before the
batch shim runs.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def quote_for_cmd(arg: str) -> str:
    """Return one argument safe inside a cmd.exe /d /s /c command string."""
    rendered = subprocess.list2cmdline([arg])
    if rendered.startswith('"') and rendered.endswith('"') and rendered.count('"') == 2:
        inner = rendered[1:-1]
        if "%" not in inner:
            return rendered
        return '"' + inner.replace("%", '"^%"') + '"'
    return "".join("^" + ch if ch in "&|<>^%" else ch for ch in rendered)


def cmd_command_line(argv: list[str]) -> str:
    return " ".join(quote_for_cmd(arg) for arg in argv)


def cmd_argv(argv: list[str], comspec: str) -> list[str]:
    return [comspec, "/d", "/s", "/c", cmd_command_line(argv)]


def batch_command(path: str) -> bool:
    return os.name == "nt" and Path(path).suffix.lower() in {".cmd", ".bat"}


def native_command(argv: list[str], comspec: str | None = None) -> list[str] | str:
    """argv for Popen, with a batch file run through cmd.exe and its arguments quoted for cmd."""
    if not batch_command(argv[0]):
        return argv
    *prefix, command = cmd_argv(argv, comspec or os.environ.get("COMSPEC", "cmd.exe"))
    # cmd parses the text after /c itself. CRT argument escaping would
    # turn the command's quotes into literal backslashes.
    return subprocess.list2cmdline(prefix) + ' "' + command + '"'
