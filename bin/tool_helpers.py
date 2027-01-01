"""Advisory activity for direct children recorded by a local AgentsView."""
import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from contextlib import suppress
from urllib.parse import quote

import desktop
import field_status as field
from usage_sources import quota_read

FAILURES = (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, TypeError, LookupError, AttributeError,
            OverflowError)


def parent_session(agent, terminal, claude_sessions):
    if agent.get("legacy_binary"):
        session = agent.get("agent_session") or {}
        return session.get("value") if session.get("kind") == "id" else None
    process = desktop.native_process(terminal)
    if agent["agent"] == "claude" and (pid := process.get("pid")):
        # An unlisted process raises, so the lead reads "Couldn't check" instead of clear.
        return {s.get("pid"): s for s in claude_sessions(pid)}[pid]["sessionId"]
    if agent["agent"] == "codex":
        args = process.get("argv") or []
        if "resume" in args:
            uuid = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
            return next((arg for arg in args[args.index("resume") + 1:] if re.fullmatch(uuid, arg)), None)


def activity(parent, tool, program, deadline):
    if time.monotonic() >= deadline:
        raise ValueError
    command = [program, "session", "get", parent, "--local", "--json"]
    reply = json.loads(desktop.run(command, deadline - time.monotonic(), env=dict(os.environ, AGENTSVIEW_NO_DAEMON="1")))
    # No command lists one parent's children with their state, so find the server and ask it.
    base = reply["web_url"].rpartition("/sessions/")[0]
    if reply["id"] != parent or not re.fullmatch(
            r"https?://(?:127[.]0[.]0[.]1|localhost|\[::1\])(?::[0-9]+)?(?:/[^?#]*)?", base):
        raise ValueError
    children = quota_read(f"{base}/api/v1/sessions/{quote(parent, safe='')}/children", {}, deadline, threading.Event())
    if not isinstance(children, list):
        raise ValueError
    # Only awaiting_user proves a finished turn. A running helper can also read "clean".
    pending = [c for c in children if c["relationship_type"] == "subagent"
               and c.get("termination_status") != "awaiting_user"]
    if pending:
        latest = max((c["ended_at"] for c in pending if c.get("ended_at")), key=field.parse_schedule_time, default=None)
        when = f"last active {field.schedule_time(latest)} ET" if latest else "time unknown"
        return f"Check {field.helper_label(pending)} inside {tool}: no finish recorded, {when}"


def read(leads, timeout):
    """One line per lead that needs a check. A lead with no line is clear or its session is unknown."""
    deadline = time.monotonic() + timeout
    program = desktop.tool("agentsview")
    if program == "agentsview":  # Not installed, and it's optional.
        return {}
    results = {key: f"Couldn't check for helpers inside {a['agent'].capitalize()}" for key, (a, _) in leads.items()}
    pending, listed, locks = deque(leads.items()), {}, {}

    def listing(profile):
        with locks.setdefault(profile, threading.Lock()):  # Per profile, so no lead waits on another's list.
            if profile not in listed and time.monotonic() < deadline:
                listed[profile] = ()  # Stays empty after a failure, so no lead asks again.
                env = {k: v for k, v in {**os.environ, "CLAUDE_CONFIG_DIR": profile}.items() if v is not None}
                with suppress(*FAILURES):
                    command = [desktop.tool("claude"), "agents", "--json"]
                    listed[profile] = json.loads(desktop.run(command, deadline - time.monotonic(), env=env))
        return listed.get(profile, ())

    def claude_sessions(pid):
        sessions = listing(os.environ.get("CLAUDE_CONFIG_DIR"))
        if time.monotonic() >= deadline or any(s.get("pid") == pid for s in sessions):
            return sessions
        return listing(desktop.runtime.process_environment(pid).get("CLAUDE_CONFIG_DIR"))

    def work():
        with suppress(IndexError):  # No leads left.
            while time.monotonic() < deadline:
                key, (agent, terminal) = pending.popleft()
                tool = agent["agent"].capitalize()
                with suppress(*FAILURES):
                    parent = parent_session(agent, terminal, claude_sessions)
                    session = "codex:" + parent if parent and tool == "Codex" else parent
                    results[key] = session and activity(session, tool, program, deadline)

    # Not a pool: Python joins pool workers at exit, so a stalled lookup would delay it.
    workers = [threading.Thread(target=work, daemon=True) for _ in range(min(4, len(leads)))]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    return results
