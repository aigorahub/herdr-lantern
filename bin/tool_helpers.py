"""Advisory activity for direct children recorded by a local AgentsView."""
import json
import os
import re
import subprocess
import threading
import time
from urllib.parse import quote

import desktop
import field_status as field
from usage_sources import quota_read


def parent_session(agent, terminal, claude_sessions):
    if agent.get("legacy_binary"):
        session = agent.get("agent_session") or {}
        return session.get("value") if session.get("kind") == "id" else None
    process = desktop.native_process(terminal)
    if agent["agent"] == "claude" and (pid := process.get("pid")):
        return next((s["sessionId"] for s in claude_sessions() if s.get("pid") == pid), None)
    if agent["agent"] == "codex":
        argv = process.get("argv") or []
        launcher = field.is_codex_launcher(argv)
        if not argv or not launcher and field.executable(argv[0]) != "codex":
            return None
        args = argv[2:] if launcher else argv[1:]
        if "resume" in args:
            uuid = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
            return next((arg for arg in args[args.index("resume") + 1:] if re.fullmatch(uuid, arg)), None)


def activity(parent, tool, program, deadline):
    if time.monotonic() >= deadline or not isinstance(parent, str) or parent.startswith("-"):
        raise ValueError
    command = [program, "session", "get", parent, "--local", "--json"]
    reply = json.loads(desktop.run(command, deadline - time.monotonic(), env=dict(os.environ, AGENTSVIEW_NO_DAEMON="1")))
    base, marker, _ = reply["web_url"].rpartition("/sessions/")
    if reply["id"] != parent or not marker or not re.fullmatch(
            r"https?://(?:127[.]0[.]0[.]1|localhost|\[::1\])(?::[0-9]+)?(?:/[^?#]*)?", base):
        raise ValueError
    children = quota_read(f"{base}/api/v1/sessions/{quote(parent, safe='')}/children", {}, deadline, threading.Event())
    if not isinstance(children, list):
        raise ValueError
    pending = [c for c in children if c["relationship_type"] == "subagent"
               and c.get("termination_status") != "awaiting_user"]
    if pending:
        latest = max((c["ended_at"] for c in pending if c.get("ended_at")), key=field.parse_schedule_time, default=None)
        when = f"last active {field.schedule_time(latest)} ET" if latest else "time unknown"
        return f"Check {field.helper_label(pending)} inside {tool}: no finish recorded, {when}"


def read(leads, timeout, *, report_errors=True):
    deadline = time.monotonic() + timeout
    program = desktop.tool("agentsview")
    if program == "agentsview":
        return {}
    sessions = ...

    def claude_sessions():
        nonlocal sessions
        if sessions is ... and time.monotonic() < deadline:
            sessions = None  # A failed lookup also consumes the one call for this refresh.
            command = [desktop.tool("claude"), "agents", "--json"]
            sessions = json.loads(desktop.run(command, deadline - time.monotonic()))
        if not isinstance(sessions, list):
            raise ValueError
        return sessions

    results = {}
    for key, (agent, terminal) in leads.items():
        tool = agent["agent"].capitalize()
        try:
            if parent := parent_session(agent, terminal, claude_sessions):
                session = "codex:" + parent if tool == "Codex" else parent
                results[key] = activity(session, tool, program, deadline)
        except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, TypeError, LookupError,
                AttributeError, OverflowError):
            if report_errors:
                results[key] = f"Couldn't check for helpers inside {tool}"
    return results
