"""Restrict Kata access for a worker and its descendants on macOS."""
import os
from pathlib import Path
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
    uid = project_binding(desktop.state_path(), config)
    if not uid:
        raise ValueError("No saved Kata project UID")
    kata = Kata.local(config["HELPER_KATA_PROJECT"], 5, uid)
    selected = kata.selected
    if selected["kind"] == "local_profile":
        raise ValueError("unavailable with a Kata local profile")
    daemons = kata.read("daemon", "status").get("daemons") or []
    daemon = next((d for d in daemons if d.get("address") == selected.get("endpoint")), None)
    if not daemon or not daemon.get("address") or not selected.get("home"):
        raise ValueError("Cannot identify the selected Kata daemon")
    home = Path(selected["home"]).resolve()
    if not daemon.get("db_path") or home not in Path(daemon["db_path"]).resolve().parents:
        raise ValueError("Kata database is outside its home")

    params = []
    rules = ["(version 1)", "(allow default)", '(allow process-exec (literal "/bin/ps") (with no-sandbox))']

    def parameter(path):
        key = f"P{len(params)}"
        params.extend(["-D", f"{key}={os.path.realpath(path)}"])
        return f'(param "{key}")'

    rules.append(f"(deny file-read* file-write* (subpath {parameter(home)}))")
    tools = {desktop.HC, desktop.APP}
    for folder in os.get_exec_path():
        tools.update(os.path.join(folder, name) for name in ("kata", "hc", "herdr-app", "herdr"))
    for tool in tools:
        if os.path.isfile(tool):
            rules.append(f"(deny process-exec (literal {parameter(tool)}))")

    config_home = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    app = Path(os.getenv("HERDR_APP_HOME") or config_home / "herdr-app")
    codex = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    control = codex / "app-server-control" / "app-server-control.sock"
    sockets = [app / "herdr-app.sock", control, os.getenv("HC_TERMINAL_SOCKET")]
    # The control symlink may only appear after the sandbox starts.
    runtime = f"/private/tmp/codex-daemon-{os.getuid()}"
    rules.append(f"(deny network-outbound (remote unix-socket (subpath {parameter(runtime)})))")
    for address in (daemon["address"], daemon.get("web_url")):
        if not address:
            continue
        url = urlsplit(address if "://" in address else "//" + address)
        if url.scheme == "unix" and url.path.startswith("/"):
            sockets.append(url.path)
        elif url.port:
            rules.append(f'(deny network-outbound (remote ip "localhost:{url.port}"))')
        else:
            raise ValueError("Cannot identify the Kata listener")
    for path in sockets:
        if path:
            rules.append(f"(deny network-outbound (remote unix-socket (literal {parameter(path)})))")
    return [SANDBOX, *params, "-p", "\n".join(rules)]


def launch(argv):
    if not argv:
        reason = unsupported("claude")
        if not reason:
            try:
                profile()
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
                reason = desktop.field.clean(exc, 400)
        for name in desktop.HELPERS:
            problem = unsupported(name) or reason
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
    os.environ.pop("OSC7577_TOKEN", None)
    os.execv(SANDBOX, command + argv)
