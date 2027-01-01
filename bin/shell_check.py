"""Check file command resolution without invoking the commands."""
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

TIMEOUT = 10
NAMES = ("cat", "ls", "head", "tail")
PLUGIN = Path(__file__).resolve().parents[1] / "claude-plain-files"


def probe(shell, claude):
    name = Path(shell).name
    if name not in ("bash", "zsh"):
        return None
    script = ""
    if claude:
        script = f'if [ -f "$HOME/.{name}rc" ]; then . "$HOME/.{name}rc"; fi\n'
        if name == "bash":
            script += "shopt -s expand_aliases\n"
    for cmd in NAMES:
        script += f"\\builtin printf '\\n__lantern_{cmd}__\\n'; \\typeset -f '{cmd}' >/dev/null && \\unalias '{cmd}' 2>/dev/null || :; \\command -v '{cmd}' || \\exit 1\n"
    # A background job from a startup file can keep a pipe open after the shell exits.
    with tempfile.TemporaryFile() as output, subprocess.Popen(
            [shell, "-lc", script], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL) as child:
        try:
            if child.wait(timeout=TIMEOUT):
                return None
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            return None
        size = os.fstat(output.fileno()).st_size
        text = os.pread(output.fileno(), 65536, max(0, size - 65536)).decode(errors="replace")

    shortcuts = []
    for cmd in NAMES:
        _, marker, result = text.rpartition(f"\n__lantern_{cmd}__\n")
        if not marker:
            return None
        value = result.partition("\n")[0]
        if value == cmd:
            shortcuts.append(f"{cmd} (function)")
        elif value.startswith(f"alias {cmd}="):
            if cmd != "ls" or not re.fullmatch(r"alias ls=('?)ls(?: +--?[\w-]+(?:=[\w-]+)?)*\1", value):
                shortcuts.append(f"{cmd} (alias)")
        elif not value.startswith("/"):
            return None
    return shortcuts


def check(provider):
    claude = provider == "claude"
    shortcuts = None
    if os.name == "posix":
        try:
            if claude:
                shortcuts = probe(os.getenv("CLAUDE_CODE_SHELL") or os.getenv("SHELL", ""), True)
            elif provider == "codex":
                import pwd
                shortcuts = probe(pwd.getpwuid(os.getuid()).pw_shell, False)
        except (KeyError, OSError):
            pass
    message = ""
    if shortcuts is None:
        message = "Lantern did not check file commands. A shell shortcut could stall the agent."
    elif shortcuts:
        message = "These shell shortcuts could stall the agent: " + ", ".join(shortcuts)
    supported = os.name == "posix" and sys.platform in ("darwin", "linux")
    plain = ["--plugin-dir", str(PLUGIN)] if message and claude and supported else []
    return {"message": message, "plain": plain}
