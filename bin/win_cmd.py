"""Quote argv for cmd.exe /d /s /c.

list2cmdline quotes for CreateProcess. cmd.exe still treats an unquoted
& | < > ^ % as syntax, so a path such as C:\\Work\\R&D is split before the
batch shim runs.
"""

from __future__ import annotations

import shutil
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


def batch_file(path: str) -> bool:
    return Path(path).suffix.lower() in {".cmd", ".bat"}


def windows_start_command(argv: list[str], comspec: str) -> list[str] | str:
    # cmd.exe cuts a batch argument at the first line break. npm also installs a PowerShell shim.
    if not batch_file(argv[0]) or not any("\n" in arg or "\r" in arg for arg in argv[1:]):
        return windows_command(argv, comspec)
    script = Path(argv[0]).with_suffix(".ps1")
    if not script.is_file():
        raise ValueError(f"{argv[0]} is a batch file and cannot take an argument with a line break")
    shell = shutil.which("pwsh") or "powershell.exe"
    return [shell, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(script), *argv[1:]]


def windows_command(argv: list[str], comspec: str) -> list[str] | str:
    """Popen's argument on Windows: a batch file runs through cmd.exe with its arguments quoted for cmd."""
    if not batch_file(argv[0]):
        return argv
    *prefix, command = cmd_argv(argv, comspec)
    # cmd parses the text after /c itself. CRT argument escaping would
    # turn the command's quotes into literal backslashes.
    return subprocess.list2cmdline(prefix) + ' "' + command + '"'
