"""Restrict Kata access for a worker and its descendants on macOS."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

import desktop
from kata_runtime import Kata, project_binding, read_settings

SANDBOX = "/usr/bin/sandbox-exec"


def unsupported(provider):
    if provider not in ("claude", "codex"):
        return "Lantern has not verified it"
    if sys.platform != "darwin":
        system = {"linux": "Linux", "win32": "Windows"}.get(sys.platform, sys.platform)
        return f"requires macOS (running on {system})"
    if not os.access(SANDBOX, os.X_OK):
        return "sandbox-exec is unavailable"


def profile():
    config = read_settings(desktop.config_dir() / "helper.conf")
    if config.get("HELPER_KATA_RUNTIME") != "lantern":
        raise ValueError("Requires HELPER_KATA_RUNTIME=lantern")
    uid = project_binding(desktop.state_path(), config)
    if not uid:
        raise ValueError("No saved Kata project UID")
    kata = Kata.local(config["HELPER_KATA_PROJECT"], 5, uid)
    status = kata.read("daemon", "status")
    selected = status.get("selected") or {}
    if selected.get("state") != "ready" or any(
            not selected.get(key) or selected[key] != kata.selected.get(key) for key in ("home", "endpoint")):
        raise ValueError("Cannot identify the selected Kata daemon")
    home = Path(selected["home"]).resolve()
    if not kata.db_path or home not in Path(kata.db_path).resolve().parents:
        raise ValueError("Kata database is outside its home")

    params = []
    # macOS refuses setuid programs in a sandbox, and status hooks need ps.
    rules = ["(version 1)", "(allow default)", '(allow process-exec (literal "/bin/ps") (with no-sandbox))']

    def parameter(path):
        key = f"P{len(params)}"
        params.extend(["-D", f"{key}={os.path.realpath(path)}"])
        return f'(param "{key}")'

    for folder in {home, Path(os.getenv("KATA_HOME") or Path.home() / ".kata").resolve()}:
        rules.append(f"(deny file-read* file-write* (subpath {parameter(folder)}))")
    tools = {desktop.HC, desktop.APP}
    aliases = {"kata": "kata", "hc": "herdr-core", "herdr-app": "Herdr", "herdr": "Herdr"}
    for folder in os.get_exec_path():
        tools.update(os.path.join(folder, name) for name in aliases)
    for tool in tools:
        if os.path.isfile(tool):
            name, target = Path(tool).name, Path(tool).resolve()
            if target.name not in (name, aliases.get(name)):
                raise ValueError(f"{name} resolves to a possible shared launcher: {target.name}")
            rules.append(f"(deny process-exec (literal {parameter(target)}))")

    config_home = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    app = Path(os.getenv("HERDR_APP_HOME") or config_home / "herdr-app")
    codex = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    control = codex / "app-server-control" / "app-server-control.sock"
    sockets = [app / "herdr-app.sock", control, os.getenv("HC_TERMINAL_SOCKET")]
    # The control symlink may only appear after the sandbox starts.
    for provider in ("codex", "cc"):
        runtime = f"/private/tmp/{provider}-daemon-{os.getuid()}"
        rules.append(f"(deny network-outbound (remote unix-socket (subpath {parameter(runtime)})))")
    listeners = {(selected["endpoint"], selected.get("pid"))}
    listeners.update((d.get("address", ""), d.get("pid")) for d in status.get("daemons") or [])
    for address, pid in listeners:
        url = urlsplit(address if "://" in address else "//" + address)
        if url.scheme == "unix" and url.path.startswith("/"):
            sockets.append(url.path)
        elif not url.port:
            raise ValueError("Cannot identify the Kata listener")
        else:
            rules.append(f'(deny network-outbound (remote ip "localhost:{url.port}"))')
        if type(pid) is not int or pid <= 0:
            raise ValueError("Cannot identify the Kata daemon PID")
        command = ["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=3)
        if result.returncode and (result.returncode != 1 or result.stdout or result.stderr):
            raise ValueError("lsof could not identify the Kata listeners")
        for line in result.stdout.splitlines():
            if line.startswith("n"):
                port = int(line.rsplit(":", 1)[-1])
                rules.append(f'(deny network-outbound (remote ip "localhost:{port}"))')
    for path in sockets:
        if path:
            rules.append(f"(deny network-outbound (remote unix-socket (literal {parameter(path)})))")
    return [SANDBOX, *params, "-p", "\n".join(rules)]


def launch(argv):
    if not argv:
        reason = unsupported("claude")
        if not reason:
            try:
                if subprocess.run(profile() + ["/usr/bin/true"], capture_output=True, timeout=3).returncode:
                    reason = "sandbox probe failed"
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
                reason = desktop.field.clean(exc, 400)
        for name in desktop.HELPERS:
            problem = unsupported(name) or (reason if shutil.which(name) else "not installed")
            print(f"{name}: " + (f"unavailable, {problem}" if problem else "supported"))
        return

    provider = os.path.basename(argv[0])
    if reason := unsupported(provider):
        raise ValueError(reason)
    flags = argv[1:argv.index("--") if "--" in argv else None]
    if provider == "codex":
        for flag in ("--no-daemon", "--dangerously-bypass-approvals-and-sandbox"):
            if flag not in flags:
                raise ValueError(f"Codex requires {flag}")
    else:
        for flag in flags:
            if flag.partition("=")[0] in ("--bg", "--background", "--cloud"):
                raise ValueError(f"Claude cannot run with {flag}")
    command = profile()
    # hc could use this token to resume the provider outside the sandbox.
    os.environ.pop("OSC7577_TOKEN", None)
    os.environ["CLAUDE_CODE_DISABLE_AGENT_VIEW"] = "1"
    os.execv(SANDBOX, command + argv)
