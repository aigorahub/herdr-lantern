"""Check file command resolution without invoking the commands."""
import os
import re
import shlex
import signal
import subprocess
import tempfile
from pathlib import Path

TIMEOUT = 10
NAMES = ("cat", "ls", "head", "tail")
PLUGIN = Path(__file__).resolve().parents[1] / "claude-plain-files"


def probe(shell, claude):
    if (name := Path(shell).name) not in ("bash", "zsh"):
        return None
    script = ""
    if claude:
        rc = shlex.quote(str(Path.home() / f".{name}rc"))
        script = f'if [ -f {rc} ]; then . {rc}; fi\n'
        if name == "bash":
            script += "shopt -s expand_aliases\n"
    for cmd in NAMES:
        script += f"\\builtin printf '\\n__lantern_{cmd}__\\n'; \\builtin typeset -f '{cmd}' >/dev/null && \\builtin unalias '{cmd}' 2>/dev/null || :; \\builtin command -v '{cmd}' || \\exit 1\n"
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
        text = os.pread(output.fileno(), os.fstat(output.fileno()).st_size, 0).decode(errors="replace")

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
    plain = ["--plugin-dir", str(PLUGIN)] if message and claude and os.name == "posix" else []
    return {"message": message, "plain": plain}
