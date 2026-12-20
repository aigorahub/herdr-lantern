#!/usr/bin/env python3
"""Compact, persistent Herdr field view and reviewed-session cleanup for Lantern."""
from __future__ import annotations

import argparse
import calendar
import hashlib
import uuid
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from terminal_readout import Readout, fit as fit_cells

if TYPE_CHECKING:
    from desktop import World

CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
ANSI = {"yellow": "\x1b[33m", "green": "\x1b[32m", "blue": "\x1b[34m", "red": "\x1b[31m", "purple": "\x1b[35m"}
RESET = "\x1b[0m"
ORDER = {"working": 0, "blocked": 1, "error": 1, "done": 2, "idle": 3, "unknown": 4}
# An agent in one of these states has stopped its turn and awaits review.
STOPPED = ("done", "idle", "blocked", "error")
OUTCOME_STATUSES = ("complete", "incomplete", "blocked", "cancelled", "superseded")
HISTORY_LIMIT = 50
LOAD_WARN_DEFAULT = 2.0
DONE_WARN_DEFAULT = 20.0
AGENT_PROGRAMS = {
    "codex": {"codex"},
    "claude": {"claude"},
    "grok": {"grok", "grok-build"},
    "agy": {"agy", "antigravity"},
    "cursor": {"agent", "cursor-agent"},
    "devin": {"devin"},
    "pi": {"pi"},
    "omp": {"omp", "oh-my-pi"},
    "gemini": {"gemini"},
}
SHELL_PROGRAMS = {"sh", "bash", "zsh", "dash", "fish", "nu", "pwsh", "powershell", "cmd"}


class Field(NamedTuple):
    rows: list[dict]
    agents: list[dict]
    home_pane_id: str
    home_terminal: str
    world: World | None


def clean(value: object, limit: int | None = 90) -> str:
    text = CONTROL.sub(" ", str(value or ""))
    text = " ".join(text.split())
    return text[: limit - 1] + "…" if limit is not None and len(text) > limit else text


def eastern(now: datetime) -> datetime:
    try:
        return now.astimezone(ZoneInfo("America/New_York"))
    except ZoneInfoNotFoundError:
        # Windows Python may lack the optional tzdata package. US Eastern DST
        # starts at 07:00 UTC on the second Sunday in March, ends at 06:00 UTC
        # on the first Sunday in November.
        year = now.year
        march = 8 + (6 - calendar.weekday(year, 3, 8)) % 7
        november = 1 + (6 - calendar.weekday(year, 11, 1)) % 7
        start = datetime(year, 3, march, 7, tzinfo=timezone.utc)
        end = datetime(year, 11, november, 6, tzinfo=timezone.utc)
        offset = -4 if start <= now.astimezone(timezone.utc) < end else -5
        return now.astimezone(timezone(timedelta(hours=offset), "ET"))


def read_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"invalid field status state: {path}")
    return data


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError(f"refusing symlinked field status state: {path}")
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def resolve_herdr(explicit: str) -> str:
    for candidate in (explicit, os.environ.get("HERDR_REAL"), os.environ.get("HERDR_BIN_PATH"), "herdr"):
        if not candidate:
            continue
        if os.path.dirname(candidate) and Path(candidate).is_file():
            return candidate
        if executable := shutil.which(candidate):
            return os.path.abspath(executable)
    raise RuntimeError("Herdr binary unavailable")


def herdr_command(binary: str, args: list[str]) -> list[str]:
    """Run Lantern's extensionless shell wrapper through Git sh on Windows."""
    if os.name == "nt" and Path(binary).suffix == "":
        shell = shutil.which("sh")
        if not shell:
            raise RuntimeError("Git sh unavailable for Lantern's Herdr wrapper")
        return [shell, binary, *args]
    return [binary, *args]


def herdr_environment(binary: str) -> dict[str, str]:
    env = os.environ.copy()
    if os.name == "nt" and Path(binary).suffix == "":
        # Git Bash exports this as C:/... to native Python. Passing that form
        # back to sh makes bin/herdr mistake itself for the real binary.
        env.pop("HERDR_BIN_PATH", None)
    return env


def herdr_list(binary: str, item: str, timeout: float) -> list[dict]:
    try:
        proc = subprocess.run(herdr_command(binary, [item, "list"]), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=False,
                              env=herdr_environment(binary))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Herdr {item} list unavailable: {exc}") from exc
    if proc.returncode:
        raise RuntimeError(f"Herdr {item} list failed ({proc.returncode})")
    try:
        result = json.loads(proc.stdout)["result"][item + "s"]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"Herdr {item} list returned invalid JSON") from exc
    if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
        raise RuntimeError(f"Herdr {item} list returned invalid rows")
    return result


def snapshot(binary: str, timeout: float) -> tuple[list[dict], list[dict], list[dict]]:
    # Fail closed: an unavailable source must never turn a live tab into a
    # fictitious closed agent or overwrite a valid prior snapshot.
    import desktop
    if desktop.reads(binary):
        view = desktop.read_world(timeout).view
        return view["tabs"], view["agents"], view["workspaces"]
    return (herdr_list(binary, "tab", timeout), herdr_list(binary, "agent", timeout),
            herdr_list(binary, "workspace", timeout))


class HerdrTimeout(RuntimeError):
    # Plan Usage can retain a verified binding when only the Herdr read timed out.
    checked = None
    provider = None


def control(binary: str, args: list[str], timeout: float) -> dict:
    """Use Lantern's gated Herdr wrapper for layout changes."""
    command = herdr_command(binary, args)
    env = herdr_environment(binary)
    if args[:2] in (["pane", "run"], ["pane", "split"], ["pane", "move"],
                    ["pane", "rename"], ["pane", "send-keys"], ["pane", "close"], ["tab", "create"]):
        env["HERDR_HELPER_OK"] = "1"
    try:
        proc = subprocess.run(command, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              env=env, check=False)
    except subprocess.TimeoutExpired:
        raise HerdrTimeout(f"Herdr {' '.join(args[:2])} timed out after {timeout:g}s") from None
    except OSError as exc:
        raise RuntimeError(f"Herdr {' '.join(args[:2])} unavailable: {exc}") from exc
    if proc.returncode:
        raise RuntimeError(f"Herdr {' '.join(args[:2])} failed ({proc.returncode}): {clean(proc.stderr, 180)}")
    if args[:2] in (["pane", "run"], ["pane", "send-keys"], ["pane", "close"]) and not proc.stdout.strip():
        # These operations can succeed without a JSON result.
        return {}
    try:
        result = json.loads(proc.stdout)["result"]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"Herdr {' '.join(args[:2])} returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise RuntimeError(f"Herdr {' '.join(args[:2])} returned invalid result")
    return result


def shell_quote(path: Path) -> str:
    value = path.as_posix()
    return "'" + value.replace("'", "'\"'\"'") + "'"


def powershell_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def watcher_command(plugin_root: Path, state_dir: Path, *, shell: str, python: str) -> str:
    """Build the text pane run will type into the new pane's own shell."""
    if shell == "sh":
        script = plugin_root / "bin" / "field-status"
        return f"sh {shell_quote(script)} --state-dir {shell_quote(state_dir)} watch"
    if shell == "powershell":
        # Windows panes start in PowerShell. POSIX quotes never reach sh.
        # Keep backslashes on every host so the typed command does not depend
        # on which OS built the string.
        script = str(plugin_root / "bin" / "field_status.py").replace("/", "\\")
        state = str(state_dir).replace("/", "\\")
        return (
            f"& {powershell_quote(python)} {powershell_quote(script)} "
            f"--state-dir {powershell_quote(state)} watch"
        )
    raise RuntimeError(f"unsupported Field Status pane shell: {shell}")


def pane_shell() -> str:
    return "powershell" if os.name == "nt" else "sh"


def start_watcher(binary: str, pane_id: str, plugin_root: Path, state_dir: Path, timeout: float) -> None:
    command = watcher_command(
        plugin_root, state_dir, shell=pane_shell(), python=sys.executable
    )
    control(binary, ["pane", "run", pane_id, command], timeout)


def watcher_occupancy(info: object) -> str:
    """Return running or idle. An unrelated foreground process is an error."""
    if not isinstance(info, dict):
        raise RuntimeError("Field Status pane process state unavailable")
    processes = info.get("foreground_processes")
    if not isinstance(processes, list):
        raise RuntimeError("Field Status pane process state unavailable")
    if any(
        isinstance(proc, dict)
        and "field_status.py" in str(proc.get("cmdline", ""))
        and "watch" in str(proc.get("cmdline", ""))
        for proc in processes
    ):
        return "running"
    shell_pid = info.get("shell_pid")
    if any(isinstance(proc, dict) and proc.get("pid") != shell_pid for proc in processes):
        raise RuntimeError("Field Status pane is occupied by another process")
    return "idle"


def open_pane(state_dir: Path, plugin_root: Path, binary: str, timeout: float) -> tuple[str, bool]:
    """Open or reuse the dedicated Field Status tab."""
    from lantern_views import open_view
    return open_view(state_dir, plugin_root, binary, timeout, "field")


def rows_for(tabs: list[dict], agents: list[dict], workspaces: list[dict]) -> list[dict]:
    by_tab: dict[str, list[dict]] = {}
    for agent in agents:
        if agent.get("tab_id"):
            by_tab.setdefault(str(agent["tab_id"]), []).append(agent)
    by_workspace = {str(workspace.get("workspace_id")): workspace for workspace in workspaces}
    rows = []
    for index, tab in enumerate(tabs):
        tab_id = clean(tab.get("tab_id"))
        if not tab_id:
            continue
        workspace = by_workspace.get(str(tab.get("workspace_id")), {})
        occupants = by_tab.get(tab_id) or [{}]
        for occupant_index, agent in enumerate(occupants):
            # A shared tab can report a different occupant's status.
            tab_status = tab.get("agent_status") if len(occupants) == 1 else None
            raw_status = clean(agent.get("agent_status") or tab_status or "unknown").lower()
            if raw_status not in ORDER:
                raw_status = "unknown"
            if not agent:
                raw_status = "idle"  # A shell is kept, never called done.
            agent_name = agent.get("name") or agent.get("agent") or "shell"
            if len(occupants) > 1 and not agent.get("name"):
                agent_name = f"{agent_name} · {agent.get('pane_id') or occupant_index + 1}"
            rows.append({
                "tab_id": tab_id,
                "pane_id": clean(agent.get("pane_id")),
                "terminal_id": clean(agent.get("terminal_id")),
                "workspace": clean(workspace.get("label") or tab.get("workspace_id") or "?"),
                "tab": clean(tab.get("label") or tab_id),
                "agent": clean(agent_name),
                "raw_status": raw_status,
                "state_change_seq": agent.get("state_change_seq"),
                "completion_seq": agent.get("completion_seq"),
                "agent_session": agent.get("agent_session"),
                "has_agent": bool(agent),
                "sort_index": index * 1000 + occupant_index,
            })
    return rows


def reconcile(live: list[dict], previous: dict, now: datetime, *, tracked_epochs: set[str] | None = None) -> list[dict]:
    old = {row.get("pane_id"): row for row in previous.get("rows", [])}
    for row in live:
        prior = old.get(row.get("pane_id"), {})
        keys = ("tab_id", "terminal_id", "agent_session", "agent")
        # Preserve pre-upgrade reviews on first observation. A tracked epoch must
        # already have a matching seat before its history can cross that boundary.
        if "desktop_seat" in prior or (tracked_epochs and prior.get("session_epoch") in tracked_epochs):
            keys += ("desktop_seat",)
        same_session = all(row.get(key) == prior.get(key) for key in keys)
        epoch = prior.get("work_epoch", 0) if same_session else 0
        if not same_session or (row["raw_status"] == "working" and prior.get("raw_status") != "working"):
            epoch += 1
        row["work_epoch"] = epoch
        row["session_epoch"] = prior.get("session_epoch") if same_session else None
        if not row["session_epoch"]:
            row["session_epoch"] = uuid.uuid4().hex
    return live


def seat_identity(world: World | None, pane: str) -> dict | None:
    """Bind the local registration to a Core lifetime, not a status update."""
    if world is None or not all(world.server.get(k) for k in ("key", "lifetime")):
        return None
    matches = [a for a in world.view["agents"] if a.get("pane_id") == pane]
    if len(matches) != 1:
        return None
    agent = matches[0]
    keys = ["pane_id", "terminal_id", "agent"]
    if "legacy_pane_id" in agent:
        keys.extend(["legacy_pane_id", "legacy_binary", "agent_session"])
    if any(not isinstance(agent.get(k), str) or not agent[k] for k in keys):
        return None
    terminal = world.terminals.get(agent["terminal_id"], {})
    created = terminal.get("created_ms")
    if terminal.get("state") != "live" or type(created) is not int or created <= 0:
        return None
    return dict(server=world.server, created_ms=created, **{k: agent[k] for k in keys})


def acceptance_state(state_dir: Path) -> dict:
    data = read_json(state_dir / "field-status-outcomes.json", {"tasks": {}, "outcomes": {}})
    if not isinstance(data.get("tasks"), dict) or not isinstance(data.get("outcomes"), dict):
        raise ValueError("invalid field status outcomes")
    return data


def outcome_token(row: dict, task: dict) -> str:
    # Bind to both the provider turn and the observed work cycle. New task
    # registrations invalidate an outcome even when the provider stays idle.
    identity = {key: row.get(key) for key in ("tab_id", "pane_id", "terminal_id", "agent_session",
                "agent", "state_change_seq", "completion_seq", "work_epoch", "session_epoch", "raw_status")}
    if identity["raw_status"] == "idle":
        identity["raw_status"] = "done"  # Legacy Herdr uses idle after someone views the completed turn.
    identity["task"] = task
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def apply_outcomes(rows: list[dict], data: dict) -> None:
    for row in rows:
        task = data["tasks"].get(row.get("pane_id"), {})
        row["task"] = task.get("id")
        row["outcome_token"] = outcome_token(row, task)
        row["outcome"] = None
        outcome = data["outcomes"].get(row.get("pane_id"), {})
        if outcome.get("token") == row["outcome_token"]:
            row["outcome"] = outcome


def pending_rows(rows: list[dict], home_pane_id: str = "") -> list[dict]:
    return [{"pane_id": row["pane_id"], "tab_id": row["tab_id"], "task": row.get("task"),
             "token": row["outcome_token"], "state": row["raw_status"]} for row in rows
            if section_for(row, {}, home_pane_id) == "VERIFICATION PENDING"]


def find_agent(rows: list[dict], pane: str) -> dict:
    matches = [row for row in rows if row.get("pane_id") == pane and row.get("has_agent")]
    if len(matches) != 1:
        raise ValueError(f"live agent {pane!r} unavailable")
    return matches[0]


def record_outcome(row: dict, data: dict, task_id: str, token: str,
                   status: str, evidence: str, summary: str) -> None:
    task = data["tasks"].get(row["pane_id"], {})
    if task.get("id") != task_id or not task_id:
        raise ValueError("task is not registered for this pane")
    if row["raw_status"] not in STOPPED:
        raise ValueError("agent has not stopped")
    if status == "complete" and row["raw_status"] in ("blocked", "error"):
        raise ValueError(f"an agent stopped as {row['raw_status']} cannot be complete")
    if not (row.get("terminal_id") or row.get("agent_session")) or all(
            row.get(key) is None for key in ("completion_seq", "state_change_seq")):
        raise ValueError("source cannot identify the stopped turn; keep verification pending")
    if token != outcome_token(row, task):
        raise ValueError("stale outcome token; read pending again")
    if not evidence.strip() or not summary.strip():
        raise ValueError("outcome requires evidence and summary")
    previous = data["outcomes"].get(row["pane_id"], {})
    outcome = {"token": token, "task": task_id, "status": status,
               "evidence": evidence.strip(), "summary": clean(summary, 180)}
    if "closed_at" in previous:
        outcome["closed_at"] = previous["closed_at"]
    data["outcomes"][row["pane_id"]] = outcome


def history_records(data: dict) -> list[dict]:
    history = data.get("assignment_history", [])
    if (not isinstance(history, list) or len(history) > HISTORY_LIMIT
            or any(not isinstance(item, dict) or not item.get("generation") for item in history)):
        raise ValueError("invalid assignment history")
    return history


def remember_outcome(data: dict, row: dict, now: datetime, *, kata_verified: bool) -> None:
    pane = row["pane_id"]
    task = data["tasks"][pane]
    outcome = data["outcomes"][pane]
    epoch = task.get("history_epoch")
    generation = task.get("generation")
    started = task.get("history_started_at")
    if (not epoch or epoch != row.get("session_epoch") or not generation or not started
            or outcome.get("token") != outcome_token(row, task)):
        return
    elapsed = now - parse_schedule_time(started)
    entry = {"epoch": epoch, "generation": generation, "status": outcome["status"],
             "accepted_at": now.isoformat(), "kata_verified": kata_verified}
    if elapsed >= timedelta():
        entry["elapsed_seconds"] = int(elapsed.total_seconds())
    history = [item for item in history_records(data) if item["generation"] != generation]
    history.append(entry)
    data["assignment_history"] = history[-HISTORY_LIMIT:]


def assignment_history(state_dir: Path, pane: str) -> dict:
    unavailable = {"status": "unavailable"}
    history = history_records(acceptance_state(state_dir))
    rows = read_json(state_dir / "field-status-rows.json", {}).get("rows", [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("invalid assignment history")
    matches = [row for row in rows if row.get("pane_id") == pane]
    if not pane or len(matches) != 1:
        return unavailable
    row = matches[0]
    epoch = row.get("session_epoch")
    if (row.get("desktop_seat") == "" or row.get("has_agent") is not True
            or not (row.get("terminal_id") or row.get("agent_session"))
            or not isinstance(epoch, str) or not epoch.strip()
            or sum(row.get("session_epoch") == epoch for row in rows) != 1):
        return unavailable

    generations = set()
    outcomes = {}
    verified = timed = seconds = 0
    last = None
    for item in history:
        generation = item["generation"]
        status = item["status"]
        checked = item["kata_verified"]
        elapsed = item.get("elapsed_seconds", 0)
        accepted = parse_schedule_time(item["accepted_at"])
        if (not isinstance(generation, str) or not generation.strip()
                or not isinstance(item["epoch"], str) or not item["epoch"].strip()
                or status not in OUTCOME_STATUSES or type(checked) is not bool
                or type(elapsed) is not int or elapsed < 0 or accepted.utcoffset() != timedelta()):
            raise ValueError("invalid assignment history")
        if generation in generations or (checked and status != "complete"):
            return unavailable
        generations.add(generation)
        if item["epoch"] != epoch:
            continue
        outcomes[status] = outcomes.get(status, 0) + 1
        verified += checked
        timed += "elapsed_seconds" in item
        seconds += elapsed
        if last is None or accepted > last:
            last = accepted
    if last is None:
        return unavailable
    return {"status": "cached", "sample": sum(outcomes.values()), "outcomes": outcomes,
            "kata_verified": verified, "timed": timed, "elapsed_seconds": seconds,
            "last_accepted_at": last.isoformat(), "possibly_truncated": len(history) == HISTORY_LIMIT}


def notes(state_dir: Path) -> dict:
    data = read_json(state_dir / "field-status-notes.json", {"important": {}, "needs_you": {}, "keep": {}, "done": {}})
    for key in ("important", "needs_you", "review_gates", "keep", "done"):
        if key not in data:
            continue
        if not isinstance(data.get(key), dict):
            raise ValueError(f"invalid {key} notes")
    # Existing review-gate notes remain visible under Important. The legacy
    # note command remains an alias while running Lantern sessions update.
    # The next note write persists the migration.
    return {"important": {**data.get("review_gates", {}), **data.get("important", {})},
            "needs_you": data.get("needs_you", {}), "keep": data.get("keep", {}),
            "done": data.get("done", {})}


def color(text: str, shade: str, enabled: bool) -> str:
    return f"{ANSI[shade]}{text}{RESET}" if enabled else text


def fit(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def _warn_threshold(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if math.isfinite(value) and value >= 0 else default


def machine_warning(rows: list[dict], load: Optional[float] = None,
                    cores: Optional[int] = None, *,
                    load_factor: Optional[float] = None,
                    done_limit: Optional[float] = None,
                    width: Optional[int] = None) -> Optional[str]:
    if load_factor is None:
        load_factor = _warn_threshold("LANTERN_LOAD_WARN", LOAD_WARN_DEFAULT)
    if done_limit is None:
        done_limit = _warn_threshold("LANTERN_DONE_WARN", DONE_WARN_DEFAULT)

    reasons = []
    if load_factor > 0:
        if load is None:
            getloadavg = getattr(os, "getloadavg", None)
            if getloadavg is not None:
                try:
                    load = getloadavg()[0]
                except OSError:
                    pass
        if load is not None and cores is None:
            cores = os.cpu_count()
        if load is not None and cores is not None and cores > 0 and load > load_factor * cores:
            per_core = f"{load / cores:.1f}"
            reasons.append((f"load {per_core} per core", f"load {per_core}/core", f"{per_core}/core"))

    if done_limit > 0:
        count = sum(1 for row in rows if row.get("raw_status") == "done")
        if count >= done_limit:
            agents = "agent" if count == 1 else "agents"
            reasons.append((f"{count} finished {agents} still open",
                            f"{count} done still open", f"{count} done open"))

    if not reasons:
        return None

    tiers = [", ".join(clauses) for clauses in zip(*reasons)]
    candidates = [
        f"{prefix}{clauses}.{advice}"
        for advice in (" Close verified helpers to free memory.", " Close verified helpers.", "")
        for prefix in ("Machine busy: ", "Busy: ")
        for clauses in tiers
    ]
    if width is None:
        return candidates[0]
    width = max(1, width)
    for candidate in candidates:
        if len(candidate) <= width:
            return candidate
    return fit(candidates[-1], width)


def display_name(row: dict) -> str:
    workspace = clean(row.get("workspace"))
    if workspace.casefold() == "🔥 lantern":
        return "Lantern"
    if workspace and workspace != "?" and not re.fullmatch(r"w\d+", workspace):
        return workspace
    tab = clean(row.get("tab"))
    return tab or clean(row.get("agent")) or "Unnamed session"


def useful_tab_detail(tab: str, name: str) -> bool:
    normalized = tab.casefold()
    return bool(tab and normalized != name.casefold()
                and not tab.isdigit()
                and not normalized.startswith("home · codex")
                and not normalized.startswith(name.casefold() + " · codex"))


def row_identity(row: dict) -> dict:
    return {key: row.get(key) for key in ("tab_id", "pane_id", "terminal_id", "agent", "state_change_seq")}


def is_lantern_home(row: dict, home_pane_id: str) -> bool:
    if home_pane_id:
        return row.get("pane_id") == home_pane_id
    if not row.get("pane_id") or row.get("raw_status") != "working" or display_name(row) != "Lantern":
        return False
    tab = str(row.get("tab", "")).casefold()
    return tab.startswith("home") or "lantern home" in tab


def section_for(row: dict, note_data: dict, home_pane_id: str) -> str | None:
    if is_lantern_home(row, home_pane_id):
        return "KEEP"
    if row.get("raw_status") == "working":
        return "IN MOTION"
    if row.get("has_agent") and row.get("raw_status") in STOPPED:
        outcome = row.get("outcome") or {}
        if outcome.get("status") == "complete":
            return "DONE"
        if outcome:
            return "NOT COMPLETE"
        return "VERIFICATION PENDING"
    keep = note_data.get("keep", {})
    if row.get("pane_id") in keep or row.get("tab_id") in keep:
        return "KEEP"
    return None


def done_summary(row: dict, note_data: dict) -> str:
    outcome = row.get("outcome") or {}
    summary = clean(outcome.get("summary"), 180)
    if summary:
        return summary
    return "Stopped with an error" if row.get("raw_status") == "error" else "Outcome not yet verified"


def append_note_section(lines: list[str], title: str, actions: dict, shade: str,
                        width: int, colors: bool, extra=(), columns=88) -> None:
    lines.append(color(title, shade, colors))
    if not actions and not extra:
        lines.append("• None")
    for action in actions.values():
        lines.extend(textwrap.wrap("• " + clean(action, 180), width=width,
                                   subsequent_indent="  ", break_long_words=False))
    lines.extend(fit_cells("• " + row, columns) for row in extra or ())
    lines.append("")


def wrap_cells(text, width):
    while text:
        part = fit_cells(text, width)
        if not part:
            return
        if len(part) < len(text) and text[len(part)] != " ":
            part = part.rpartition(" ")[0] or part
        yield part.rstrip()
        text = text[len(part):].lstrip()


def render(rows: list[dict], note_data: dict, now: datetime, colors: bool = True,
           width: int = 88, home_pane_id: str = "", *, warning: Optional[str] = None,
           schedules: Optional[list[str]] = None, alerts=(), tasks: bool = False, project=None, inbox=None) -> str:
    columns = width
    schedule_width = max(2, width - 2)
    width = max(38, width)
    local_time = eastern(now)
    stamp = local_time.strftime("%a %b %d, %Y · %I:%M %p ET")
    scope = "LOCAL " if os.environ.get("LANTERN_VIEW_SCOPE") == "local" else ""
    heading = f"{scope}FIELD STATUS  {stamp}"
    if len(heading) > width:
        separator = ": " if scope else " · "
        heading = f"{scope}FIELD STATUS{separator}{local_time.strftime('%b %d %I:%M %p ET')}"
    lines = [heading]
    warning_text = clean(warning, 240)
    if warning_text:
        lines.append(color(fit(warning_text, width), "red", colors))
    lines.append("")
    important = dict(note_data.get("important", {}))
    important.update(enumerate(alerts))
    append_note_section(lines, "IMPORTANT", important, "red", width, colors)
    append_note_section(lines, "NEEDS YOU", note_data.get("needs_you", {}), "purple", width, colors, inbox, columns)
    if schedules is not None:
        lines.append(color("SCHEDULES", "blue", colors))
        if not schedules:
            lines.append("• None")
        for schedule in schedules:
            prefix = "• "
            for part in wrap_cells(schedule, schedule_width):
                lines.append(prefix + part)
                prefix = "  "
        lines.append("")
    if project:
        lines.extend(color(line, "blue", colors) for line in wrap_cells(project[0], columns))
        lines.extend(fit_cells(row, columns) for row in project[1:])
        lines.append("")
    ordered = sorted(rows, key=lambda item: (ORDER.get(item["raw_status"], 4), item["sort_index"]))
    for title, shade, selected in (
        ("IN MOTION", "yellow", [row for row in ordered if section_for(row, note_data, home_pane_id) == "IN MOTION"]),
        ("VERIFICATION PENDING", "yellow", [row for row in ordered if section_for(row, note_data, home_pane_id) == "VERIFICATION PENDING"]),
        ("NOT COMPLETE", "red", [row for row in ordered if section_for(row, note_data, home_pane_id) == "NOT COMPLETE"]),
        ("DONE", "green", [row for row in ordered if section_for(row, note_data, home_pane_id) == "DONE"]),
        ("KEEP", "blue", [row for row in ordered if section_for(row, note_data, home_pane_id) == "KEEP"]),
    ):
        lines.append(color(title, shade, colors))
        if not selected:
            lines.append("• None")
        for row in selected:
            name = display_name(row)
            stopped = title in ("DONE", "NOT COMPLETE", "VERIFICATION PENDING")
            suffix = ""
            if stopped and tasks and row.get("task"):
                suffix = " · " + fit(clean(row["task"]), width // 2)
            label = fit(name, width - 2 - len(suffix)) + suffix
            lines.append(f"• {color(label, 'yellow', colors)}")
            tab = clean(row.get("tab"))
            if useful_tab_detail(tab, name):
                lines.append("  " + fit(tab, width - 2))
            if stopped:
                lines.extend(textwrap.wrap("  " + done_summary(row, note_data), width=width,
                                           subsequent_indent="  ", break_long_words=False))
        lines.append("")
    return "\n".join(lines) + "\n"


@contextmanager
def state_lock(state_dir: Path):
    from usage_runtime import FileLock
    lock = FileLock(state_dir / "field-status.lock")
    try:
        deadline = time.monotonic() + 5
        while not lock.acquire():
            if time.monotonic() >= deadline:
                raise RuntimeError("Field Status state is busy; retry")
            time.sleep(0.05)
        yield
    finally:
        lock.close()


def kata_text(value: object) -> str:
    return clean("".join(c if c.isprintable() else " " for c in str(value or "")))


def parse_schedule_time(value: str) -> datetime:
    # Older Python requires exactly three or six fractional digits and an explicit offset.
    value = re.sub(r"\.(\d+)", lambda m: "." + m[1][:6].ljust(6, "0"), value)
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Missing schedule time zone")
    return stamp


def schedule_time(value: str) -> str:
    local = eastern(parse_schedule_time(value))
    today = eastern(datetime.now(timezone.utc)).date()
    return local.strftime("%H:%M" if local.date() == today else "%b %d %H:%M")


def duration_text(seconds: int) -> str:
    if type(seconds) is not int or seconds <= 0:
        raise ValueError("Invalid duration")
    return f"{seconds}s" if seconds % 60 else f"{seconds // 60}m"


def schedule_text(trigger: dict) -> str:
    kind = trigger["kind"]
    if kind == "cron":
        expression = trigger["cron"].strip()
        if expression.startswith(("TZ=", "CRON_TZ=")):
            return expression
        clock = re.fullmatch(r"([0-9]{1,2}) ([0-9]{1,2}) \* \* (1-5|\*)", expression)
        if clock:
            days = "daily" if clock[3] == "*" else "weekdays"
            expression = f"{days} {int(clock[2]):02}:{int(clock[1]):02}"
        return expression + " " + (trigger.get("timezone") or "UTC")
    if kind == "interval":
        return "every " + duration_text(trigger["interval_seconds"])
    if kind in ("issue-scheduled", "issue-deadline"):
        lead = trigger.get("lead_seconds")
        prefix = duration_text(lead) + " before " if lead else ""
        return prefix + kind + " " + trigger["issue_uid"]
    if kind == "once":
        return "once " + schedule_time(trigger["at"])
    return kind


def tracked_chat(state_dir: Path, binary: str) -> bool:
    import desktop

    try:
        return desktop.reads(binary) and bool(read_json(state_dir / "chat-start.json", {}).get("project"))
    except (OSError, ValueError):
        return False


def next_time(spec, trigger):
    import kata_runtime
    now = time.time()
    instant = kata_runtime.next_after(spec, now)
    if instant is None:
        return "no later time"
    if trigger["kind"] == "cron":
        local = datetime.fromtimestamp(instant, spec[0])
        pattern = "%a %b %d %H:%M" if instant - now >= 6 * 86400 else "%a %H:%M"
        return "next " + local.strftime(pattern) + " " + kata_text(trigger["timezone"])
    return "next " + schedule_time(datetime.fromtimestamp(instant, timezone.utc).isoformat()) + " ET"


def kata_display(state_dir: Path, binary: str) -> tuple[str | None, bool | None, str, str]:
    import desktop
    import kata_runtime

    if desktop.reads(binary):
        try:
            settings = kata_runtime.home_settings(state_dir, check_opt_in=True, tracked=tracked_chat(state_dir, binary))
            project = settings.get("HELPER_KATA_PROJECT", "")
            mode = settings.get("HELPER_KATA_RUNTIME", "")
            if mode not in ("", "lantern") or (mode and not project.strip()):
                return None, None, "", ""
            if project.strip():
                uid = settings.get("HELPER_KATA_PROJECT_UID", "")
                if mode and not uid:
                    start = desktop.read_state(state_dir / "chat-start.json")
                    if start.get("project") == project:
                        uid = start.get("project_uid", "")
                return project, mode == "lantern", settings.get("HELPER_KATA_INBOX", ""), uid
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            return None, tracked_chat(state_dir, binary), "", ""
    elif binary == str(desktop.READER):
        return None, False, "", ""
    return "", False, "", ""


def native_delivery(delivery: dict) -> str:
    import kata_runtime

    state = delivery.get("state")
    if state not in ("active", "behind", "paused", "error"):
        state = "unknown"
    parts = ["Kata", state]
    reason = delivery.get("reason")
    if reason in ("not_owning_hub", "project_paused", "job_deleted", "disabled",
                  "parent_missing", "parent_deleted", "parent_not_open"):
        parts.append(reason.replace("_", " "))
    if "next_due_at" in delivery:
        try:
            parts.append("next " + schedule_time(delivery["next_due_at"]) + " ET")
        except (TypeError, ValueError, OverflowError, OSError):
            parts.append("next unknown")
    pending = delivery.get("pending")
    if isinstance(pending, dict):
        count = pending.get("count")
        if type(count) is int and 0 <= count <= 2**63 - 1:
            plus = "+" if pending.get("more") is True else ""
            parts.append(f"{count}{plus} pending")
    elif pending is None and state in ("active", "behind"):
        parts.append("0 pending")
    child = delivery.get("last_child")
    if isinstance(child, dict):
        uid = child.get("uid")
        if isinstance(uid, str) and re.fullmatch(kata_runtime.ULID, uid):
            parts.append("last child " + uid)
    return " · ".join(parts)


def kata_schedules(state_dir: Path, binary: str, timeout: float, feed=None) -> list[str] | None:
    import kata_runtime

    project, runtime, address, uid = kata_display(state_dir, binary)
    if feed:
        feed.observe(project, runtime, address, uid)
    if runtime is None:
        return ["invalid Kata settings: check HELPER_KATA_RUNTIME and HELPER_KATA_PROJECT"]
    if project is None:
        return ["unknown: Kata did not answer"] if runtime else None
    if feed:
        feed.runtime = runtime
        feed.pending = False
    if not project:
        if feed:
            feed.alerts = []
        return None
    try:
        kata = kata_runtime.Kata.local(project, 3 * timeout, uid) if runtime else kata_runtime.Kata(project, 3 * timeout)
        target = block = ""
        if feed and runtime:
            target = read_json(state_dir / "kata-target.json", {}).get("target")
        data = kata.catalog()
        if target:
            block = kata_runtime.tick(kata, state_dir, data, target, feed)
        elif feed and feed.runtime:
            block = "restart the Lantern chat"
        rows = ["Project paused"] if data.get("project_pause") is not None else []
        if block and not target:
            rows.append("blocked: " + block)
        for job in data["jobs"]:
            definition = job["definition"]
            schedule = schedule_text(definition["trigger"])
            if not all(isinstance(value, str) and kata_text(value) for value in (job["name"], schedule)):
                raise ValueError("Invalid Kata schedule")
            if job["uid"] in kata.native_jobs and isinstance(job.get("delivery"), dict):
                rows.append(f"{kata_text(job['name'])} · {kata_text(schedule)} · {native_delivery(job['delivery'])}")
                continue
            run = kata.latest(data, job["uid"])
            last = "no runs yet"
            if run is not None:
                label = run["status"]
                if not isinstance(label, str) or not kata_text(label):
                    raise ValueError("Invalid Kata run status")
                summary = run.get("summary") or {}
                version = summary.get("version")
                if (label == "failed" and type(version) is int and version == 1
                        and summary.get("message", "").partition("\n")[0].strip() == "reason: not_delivered"):
                    label = "not delivered"
                last = f"last run {schedule_time(run['created_at'])} {kata_text(label)}"
            detail = ""
            options = definition.get("options", {})
            if feed and feed.runtime and options.get("adapter") == "lantern":
                if not options.get("executor"):
                    detail = "unassigned"
                elif options["executor"] != target:
                    detail = "runs on another Lantern"
                elif job["uid"] in feed.reasons:
                    detail = kata_text(feed.reasons[job["uid"]])
                elif job["uid"] in feed.specs:
                    detail = next_time(feed.specs[job["uid"]], definition["trigger"])
                    if block:
                        detail += " · blocked: " + block
                elif block:
                    detail = "blocked: " + block
                else:
                    detail = "next " + eastern(datetime.now(timezone.utc) + timedelta(minutes=1)).strftime("%H:%M ET")
            suffix = f" · {detail}" if detail else ""
            rows.append(f"{kata_text(job['name'])} · {kata_text(schedule)}{suffix} · {last}")
        if feed:
            feed.alerts = kata_runtime.alerts(kata, target) if target else []
        return rows
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return ["unknown: Kata did not answer"]


class MinuteFeed:
    def __init__(self, now):
        self.now = now
        self.worker = None
        self.rows = None
        self.next_read = 0

    def poll(self) -> list[str] | None:
        if (self.worker is None or not self.worker.is_alive()) and self.now() >= self.next_read:
            self.start()
        return self.rows

    def start(self):
        self.worker = threading.Thread(target=self.update, daemon=True)
        self.worker.start()


class ScopedFeed(MinuteFeed):
    unavailable = None

    def __init__(self, state, binary, timeout, now=time.monotonic):
        super().__init__(now)
        self.state, self.binary, self.timeout = state, binary, timeout
        self.scope = self.good = None
        self.lock = threading.Lock()
        self.generation = 0

    def observe(self, project, runtime, address, uid):
        scope = self.key(project, address, uid) if project and runtime else None
        with self.lock:
            unknown = project is None and (runtime or self.scope is not None or self.rows is self.unavailable)
            if scope != self.scope:
                self.good = None
                self.rows = self.unavailable
                self.scope = scope
                self.generation += 1
            if scope is None:
                self.rows = self.unavailable if unknown else None
            return self.generation, scope

    def update(self, display=None):
        try:
            generation, scope = self.observe(*(display or kata_display(self.state, self.binary)))
            if not scope:
                return
            try:
                rows = self.read(scope)
            except Exception:
                rows = None
            self.observe(*kata_display(self.state, self.binary))
            with self.lock:
                # Schedules can observe a switch away and back during the two reads.
                if generation != self.generation:
                    return
                if rows is not None:
                    self.good = (self.now(), rows)
                    self.good_wall = time.time()
                    self.rows = rows
                else:
                    self.rows = self.stale(scope)
        finally:
            self.next_read = self.now() + 60


class ProjectFeed(ScopedFeed):
    def key(self, project, address, uid):
        return project, uid

    def read(self, scope):
        import kata_runtime
        project, uid = scope
        return kata_runtime.project_rows(project, self.timeout, uid)

    def stale(self, scope):
        project, _ = scope
        rows = [f"PROJECT {kata_text(project)} · unknown: Kata did not answer"]
        if self.good:
            timestamp, previous = self.good
            rows.append(f"  Last read {int((self.now() - timestamp) // 60)}m ago")
            rows.extend(previous[1:])
        return rows


class InboxFeed(ScopedFeed):
    unavailable = ["Kata inbox · unknown"]
    max_age = 120
    refresh_due = False

    def age(self):
        # Linux monotonic time excludes suspend. A backwards wall clock cannot prove freshness.
        wall = time.time() - self.good_wall
        return max(wall, self.now() - self.good[0]) if wall >= 0 else self.max_age

    def poll(self):
        with self.lock:
            if self.good and self.age() >= self.max_age:
                self.generation += 1
                self.good = None
                self.rows = self.stale(self.scope)
                self.refresh_due = True
        # A worker from before suspend may still be setting its next deadline.
        if self.refresh_due and (self.worker is None or not self.worker.is_alive()):
            self.next_read = 0
            self.refresh_due = False
        return super().poll()

    def key(self, project, address, uid):
        return (project, address, uid) if address else None

    def read(self, scope):
        import kata_runtime
        project, address, uid = scope
        return kata_runtime.inbox_rows(project, address, self.timeout, uid)

    def stale(self, scope):
        if self.good:
            age = self.age()
            if age < self.max_age:
                return [f"Kata inbox · last read {int(age // 60)}m ago", *self.good[1]]
        return self.unavailable


class ScheduleFeed(MinuteFeed):
    def __init__(self, read, now=time.monotonic):
        super().__init__(now)
        self.read = read
        self.projects = None
        self.inbox = None
        self.runtime = self.pending = False
        self.specs = {}
        self.reasons = {}
        self.alerts = []
        self.due = None
        self.last_poll = time.time()
        self.started = self.last_poll
        self.read_minute = int(self.started // 60)

    def observe(self, project, runtime, address, uid):
        for feed in (self.projects, self.inbox):
            if feed:
                feed.observe(project, runtime, address, uid)

    def update(self):
        try:
            self.rows = self.read()
        except Exception:
            self.rows = ["unknown: Kata did not answer"]
        finally:
            wall = time.time()
            delay = (1 - wall) % 60 if self.runtime else 60
            if self.runtime and wall // 60 > self.read_minute:
                delay = 0
            self.next_read = self.now() + (min(delay, 5) if self.pending else delay)

    def poll(self) -> list[str] | None:
        wall = time.time()
        if wall - self.last_poll > 15 or wall < self.last_poll:
            self.started = wall
            if self.runtime:
                self.next_read = 0
        self.last_poll = wall
        return super().poll()

    def start(self):
        minute = self.read_minute = int(self.last_poll // 60)
        self.due = minute if minute * 60 > self.started else None
        super().start()


def refresh(state_dir: Path, binary: str, timeout: float, now: datetime, colors: bool,
            schedules: list[str] | None = None, alerts=(), tasks: bool = False, project=None, inbox=None) -> str:
    with state_lock(state_dir):
        return refresh_locked(state_dir, binary, timeout, now, colors, schedules, alerts, tasks, project, inbox)


def live_field(state_dir: Path, binary: str, timeout: float, now: datetime) -> Field:
    import desktop

    world = desktop.read_world(timeout) if desktop.reads(binary) else None
    if world is None:
        tabs, agents, workspaces = snapshot(binary, timeout)
        home_terminal = ""
    else:
        tabs, agents, workspaces = (world.view[key] for key in ("tabs", "agents", "workspaces"))
        home_terminal = desktop.read_state(state_dir / "home.json").get("terminal")
        if not isinstance(home_terminal, str):
            home_terminal = ""
    # Separate list calls can straddle a tab move. Preserve the last complete work cycle.
    def identity(row: dict, key: str) -> str:
        value = row.get(key)
        if not isinstance(value, str) or not value or value != clean(value):
            raise RuntimeError(f"Invalid Field Status {key}. Refresh again.")
        return value

    tab_ids = {identity(tab, "tab_id") for tab in tabs}
    # Legacy readers can report display-only agents. Do not let a partial
    # observation replace an identified turn with an anonymous one.
    known, anonymous_tabs = set(), set()
    for agent in agents:
        tab_id = identity(agent, "tab_id")
        if tab_id not in tab_ids:
            raise RuntimeError("Incomplete Field Status inventory. Refresh again.")
        if agent.get("pane_id") in (None, ""):
            anonymous_tabs.add(tab_id)
            continue
        pane_id = identity(agent, "pane_id")
        if pane_id in known:
            raise RuntimeError("Duplicate Field Status pane. Refresh again.")
        known.add(pane_id)
    if len(tab_ids) != len(tabs):
        raise RuntimeError("Incomplete Field Status inventory. Refresh again.")
    path = state_dir / "field-status-rows.json"
    previous = read_json(path, {"rows": []})
    if any(row.get("pane_id") and row["pane_id"] not in known and row.get("tab_id") in anonymous_tabs
           for row in previous.get("rows", [])):
        raise RuntimeError("Missing pane identity. Refresh again.")
    live = rows_for(tabs, agents, workspaces)
    if any(row["has_agent"] and row["raw_status"] == "unknown" for row in live):
        raise RuntimeError("Missing agent status. Refresh again.")
    data = acceptance_state(state_dir)
    tracked_epochs = set()
    if world is not None:
        from usage_runtime import digest
        tracked_epochs.update(task["history_epoch"] for task in data["tasks"].values()
                              if isinstance(task, dict) and isinstance(task.get("history_epoch"), str))
        history = data.get("assignment_history")
        if isinstance(history, list):
            tracked_epochs.update(item["epoch"] for item in history
                                  if isinstance(item, dict) and isinstance(item.get("epoch"), str))
        for row in live:
            if row["has_agent"]:
                seat = seat_identity(world, row["pane_id"])
                # An empty digest distinguishes an unidentified desktop seat from a legacy reader.
                row["desktop_seat"] = digest(seat) if seat else ""
    rows = reconcile(live, previous, now, tracked_epochs=tracked_epochs)
    apply_outcomes(rows, data)
    home_pane_id = clean(read_json(state_dir / "views.json", {}).get("home_pane_id"))
    if previous.get("rows") != rows:
        write_json(path, {"schema": 1, "rows": rows})
    return Field(rows, agents, home_pane_id, home_terminal, world)


def refresh_locked(state_dir: Path, binary: str, timeout: float, now: datetime, colors: bool,
                   schedules: list[str] | None = None, alerts=(), tasks: bool = False, project=None, inbox=None) -> str:
    note_data = notes(state_dir)
    field = live_field(state_dir, binary, timeout, now)
    # The viewport clips at the measured width even below render's layout floor.
    columns = shutil.get_terminal_size((88, 24)).columns
    return render(field.rows, note_data, now, colors, columns, field.home_pane_id,
                  warning=machine_warning(field.rows, width=columns), schedules=schedules, alerts=alerts, tasks=tasks,
                  project=project, inbox=inbox)


def running_children(terminals: dict[str, dict]) -> dict[str, str]:
    children = {}
    for address, terminal in terminals.items():
        if "/" in address or terminal.get("state") != "live":
            continue
        visited = {address}
        parent = terminal.get("parent")
        while isinstance(parent, str) and "/" not in parent and parent in terminals and parent not in visited:
            children.setdefault(parent, address)
            visited.add(parent)
            parent = terminals[parent].get("parent")
    return children


def reap_skip_reason(row: dict, agent: dict, field: Field, keep: dict, children: dict[str, str]) -> str:
    pane, terminal_id = row["pane_id"], row["terminal_id"]
    terminal = field.world.terminals.get(terminal_id, {}) if field.world is not None else {}
    labels = terminal.get("labels")
    role = labels.get("lantern.desktop") if isinstance(labels, dict) else None
    if (pane and pane == field.home_pane_id or terminal_id and terminal_id == field.home_terminal
            or is_lantern_home(row, field.home_pane_id) or isinstance(role, str) and role):
        return "Lantern home"
    if pane in keep or row["tab_id"] in keep:
        return "pinned keep"
    if not pane or (field.world is not None and not terminal_id):
        return "no pane identity"
    if agent.get("legacy_binary"):
        return "bridged legacy pane"
    if row["raw_status"] != "done":
        return row["raw_status"]
    outcome = row["outcome"]
    if outcome is None:
        return "no Complete outcome"
    if outcome.get("status") != "complete":
        return f'outcome {clean(outcome.get("status")) or "unknown"}'
    if terminal_id in children:
        return f"running child {children[terminal_id]}"
    return ""


def reap_plan(field: Field, keep: dict) -> list[tuple[dict, str, str]]:
    agents = {clean(agent.get("pane_id")): agent for agent in field.agents}
    children = running_children(field.world.terminals) if field.world is not None else {}
    plan = []
    for row in field.rows:
        if row["has_agent"]:
            reason = reap_skip_reason(row, agents.get(row["pane_id"], {}), field, keep, children)
            plan.append((row, "skip" if reason else "close", reason))
    return plan


def identities(process: dict) -> set[str]:
    argv = process.get("argv")
    first_arg = argv[0] if isinstance(argv, list) and argv else None
    return {os.path.normcase(Path(value).name).removesuffix(".exe")
            for value in (first_arg, process.get("argv0"), process.get("name"))
            if isinstance(value, str) and value}


def foreground_matches(field: Field, binary: str, pane: str, timeout: float) -> bool:
    agent = next((agent for agent in field.agents if clean(agent.get("pane_id")) == pane), {})
    provider = agent.get("agent")
    programs = AGENT_PROGRAMS.get(provider.casefold()) if isinstance(provider, str) else None
    if not programs:
        return False

    if field.world is not None:
        import desktop
        info = desktop.boundary_errors(lambda: desktop.process_info(field.world, pane, timeout))
    else:
        info = control(binary, ["pane", "process-info", "--pane", pane], timeout).get("process_info")
        if isinstance(info, dict) and info.get("pane_id", pane) != pane:
            return False
    if not isinstance(info, dict):
        return False
    processes = info.get("foreground_processes")
    if not isinstance(processes, list) or not all(isinstance(process, dict) for process in processes):
        return False

    shell_pid = info.get("shell_pid")
    found_agent = False
    for process in processes:
        names = identities(process)
        if names & programs:
            found_agent = True
        elif not (type(shell_pid) is int and shell_pid > 0 and process.get("pid") == shell_pid
                  and any(name.removeprefix("-") in SHELL_PROGRAMS for name in names)):
            return False
    return found_agent


def close_desktop_pane(row: dict, timeout: float) -> bool:
    import desktop

    def mounted(read_timeout: float) -> tuple[bool, str, str] | None:
        inventory = json.loads(desktop.run([desktop.APP, "ls"], read_timeout))
        location = desktop.locate(inventory, row["terminal_id"])
        if location is None:
            return None
        space, tab, pane = location
        return bool(space.get("machine")), tab["id"], pane["pane"]

    where = desktop.boundary_errors(lambda: mounted(timeout))
    if where != (False, row["tab_id"], row["pane_id"]):
        return False

    reply = desktop.boundary_errors(lambda: desktop.app("pane.close", pane=row["pane_id"]))
    if not isinstance(reply, dict):
        raise RuntimeError("Herdr desktop returned an unexpected close reply")
    end = time.monotonic() + 3
    while (remaining := end - time.monotonic()) > 0:
        try:
            if desktop.boundary_errors(lambda: mounted(min(timeout, remaining))) is None:
                return True
        except HerdrTimeout:
            break
        time.sleep(min(0.05, max(0, end - time.monotonic())))
    raise RuntimeError("close still pending")


def reap_candidate(state_dir: Path, binary: str, timeout: float, listed: dict) -> str:
    pane = listed["pane_id"]
    current = live_field(state_dir, binary, timeout, datetime.now(timezone.utc))
    row = next((row for row, verdict, _ in reap_plan(current, notes(state_dir)["keep"])
                if row["pane_id"] == pane and verdict == "close"
                and row["outcome_token"] == listed["outcome_token"]), None)
    if row is None:
        return "changed since listing"
    if not foreground_matches(current, binary, pane, timeout):
        return "foreground is not the agent"
    if current.world is not None:
        if not close_desktop_pane(row, timeout):
            return "changed since listing"
    else:
        control(binary, ["pane", "close", pane], timeout)
    return ""


def reap(state_dir: Path, binary: str, timeout: float, panes: list[str], yes: bool) -> int:
    with state_lock(state_dir):
        field = live_field(state_dir, binary, timeout, datetime.now(timezone.utc))
        plan = reap_plan(field, notes(state_dir)["keep"])
        warning = machine_warning(field.rows)
        if warning:
            print(warning)
        finished = sum(row["has_agent"] and row["raw_status"] == "done" for row in field.rows)
        print(f"finished agents open: {finished}")

        requested = dict.fromkeys(panes)
        listed_panes = set()
        failed = False
        for row, verdict, reason in plan:
            pane = row["pane_id"]
            listed_panes.add(pane)
            label = f'{pane} {row["agent"]}'
            if verdict == "skip":
                print(f"skipped {pane if pane in requested else label}: {reason}")
            elif not yes or (requested and pane not in requested):
                print(f"would close {label}")
            else:
                try:
                    reason = reap_candidate(state_dir, binary, timeout, row)
                except (RuntimeError, OSError, ValueError, KeyError, TypeError, IndexError,
                        subprocess.SubprocessError) as exc:
                    print(f"failed {label}: {exc}")
                    failed = True
                else:
                    print(f"skipped {label}: {reason}" if reason else f"closed {label}")
        for pane in requested:
            if pane not in listed_panes:
                print(f"skipped {pane}: not found")
        if not any(verdict == "close" for _, verdict, _ in plan):
            print("nothing to close")
        return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", default=os.environ.get("LANTERN_HERD_STATE_DIR", ""))
    parser.add_argument("--herdr", default="")
    parser.add_argument("--timeout", type=float, default=5)
    parser.add_argument("--plain", action="store_true", help="omit ANSI colors")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("refresh", help="refresh and print compact field view")
    reap_cmd = sub.add_parser("reap", help="list or close verified finished agents on this machine")
    reap_cmd.add_argument("--pane", action="append", default=[], metavar="PANE_ID",
                          help="limit closing to this pane, repeatable")
    reap_cmd.add_argument("--yes", action="store_true", help="close eligible agents after rechecking")
    sub.add_parser("pending", help="list stopped agents without a current outcome; exit 3 when any")
    task = sub.add_parser("task", help="register new work and invalidate the previous outcome")
    task.add_argument("pane")
    task.add_argument("task_id")
    task.add_argument("--track-history", action="store_true", help="keep this assignment's accepted outcome locally")
    history = sub.add_parser("history", help="summarize tracked outcomes for the cached agent session")
    history.add_argument("pane")
    outcome = sub.add_parser("outcome", help="record a review against a live stopped turn")
    outcome.add_argument("pane")
    outcome.add_argument("--task", required=True)
    outcome.add_argument("--token", required=True)
    outcome.add_argument("--status", choices=OUTCOME_STATUSES, required=True)
    outcome.add_argument("--evidence", required=True)
    outcome.add_argument("--summary", required=True)
    pane = sub.add_parser("pane", help="open or reuse the Field Status pane")
    pane.add_argument("--setup-timeout", type=float, default=15)
    watch = sub.add_parser("watch", help="redraw only when live field or notes change")
    watch.add_argument("--interval", type=float, default=5)
    note = sub.add_parser("note", help="set or clear an important item, user action, keep pin, or done summary")
    note.add_argument("kind", choices=("important", "needs-you", "review-gate", "keep", "done"))
    note.add_argument("operation", choices=("set", "clear"))
    note.add_argument("id", help="stable monitor or task ID")
    note.add_argument("text", nargs="?", help="exact note or verified task summary; required for set")
    decision = sub.add_parser("decision", help="set or clear a decision the user must make")
    decision.add_argument("operation", choices=("set", "clear"))
    decision.add_argument("id", help="stable decision ID")
    decision.add_argument("ask", nargs="?", help="the ask in a few words; required for set")
    decision.add_argument("--from", dest="source", default="", help="agent or project that needs the decision")
    decision.add_argument("--since", default="", help="ISO-8601 time with offset; default now, or kept on update")
    decision.add_argument("--first", action="store_true", help="list this decision first")
    args = parser.parse_args()
    if not args.state_dir:
        parser.error("--state-dir or LANTERN_HERD_STATE_DIR is required")
    state_dir = Path(args.state_dir)
    try:
        if args.command == "history":
            try:
                print(json.dumps(assignment_history(state_dir, args.pane), sort_keys=True))
            except (ValueError, OSError, KeyError, TypeError, RecursionError):
                raise ValueError("cannot read assignment history") from None
            return 0
        if args.command == "note":
            if args.kind == "done" and args.operation == "set":
                raise ValueError("note done cannot accept a task; use task, pending, and outcome with evidence")
            if args.operation == "set" and not clean(args.text):
                parser.error("note set requires text")
            with state_lock(state_dir):
                data = notes(state_dir)
                group = "needs_you" if args.kind == "needs-you" else (
                    args.kind if args.kind in ("keep", "done") else "important")
                key = clean(args.id)
                if args.operation == "set":
                    if group in ("keep", "done"):
                        rows = read_json(state_dir / "field-status-rows.json", {"rows": []}).get("rows", [])
                        matches = [row for row in rows if isinstance(row, dict) and
                                   (row.get("pane_id") == key or (group == "keep" and row.get("tab_id") == key))]
                        if len(matches) != 1:
                            raise ValueError(f"field status row {key!r} unavailable; refresh first")
                        if group == "done":
                            if matches[0].get("raw_status") != "done":
                                raise ValueError("done summary requires a completed agent")
                            data[group][key] = {"identity": row_identity(matches[0]), "summary": clean(args.text, 180)}
                        else:
                            data[group][key] = clean(args.text, 180)
                    else:
                        data[group][key] = clean(args.text, 180)
                else:
                    data[group].pop(key, None)
                write_json(state_dir / "field-status-notes.json", data)
            return 0
        if args.command == "decision":
            import decisions
            decisions.change(state_dir, args.operation, args.id, args.ask, args.source, args.since, args.first)
            return 0
        if args.command == "pane":
            wrapper = Path(__file__).resolve().with_name("herdr")
            binary = args.herdr or str(wrapper)
            if not Path(binary).is_file():
                raise RuntimeError("Lantern's gated Herdr command unavailable")
            pane_id, created = open_pane(state_dir, Path(__file__).resolve().parent.parent, binary, args.setup_timeout)
            print(f"Field Status pane {pane_id} {'opened' if created else 'reused'}")
            return 0
        binary = resolve_herdr(args.herdr)
        if args.command == "reap":
            return reap(state_dir, binary, args.timeout, args.pane, args.yes)
        if args.command in ("task", "outcome", "pending"):
            import kata_runtime

            def current():
                live = live_field(state_dir, binary, args.timeout, datetime.now(timezone.utc))
                return live.rows, acceptance_state(state_dir)

            def review(rows, data):
                row = find_agent(rows, args.pane)
                record_outcome(row, data, args.task, args.token, args.status, args.evidence, args.summary)
                return row

            path = state_dir / "field-status-outcomes.json"
            project = ""
            if args.command == "task":
                if not args.task_id.strip():
                    raise ValueError("task ID must not be empty")
                task = {"id": args.task_id, "generation": uuid.uuid4().hex}
                bound = kata_runtime.task_project(state_dir, binary, task)
                if bound:
                    task["project"] = bound
                    kata_runtime.register(state_dir, task)
            with state_lock(state_dir):
                rows, data = current()
                if args.command == "pending":
                    home = clean(read_json(state_dir / "views.json", {}).get("home_pane_id"))
                    pending = pending_rows(rows, home)
                    print(json.dumps(pending, sort_keys=True))
                    return 3 if pending else 0
                if args.command == "task":
                    row = find_agent(rows, args.pane)
                    if args.track_history and row.get("desktop_seat") != "":
                        task["history_epoch"] = row["session_epoch"]
                        task["history_started_at"] = datetime.now(timezone.utc).isoformat()
                    if bound != kata_runtime.task_project(state_dir, binary, task):
                        raise ValueError("Project changed. Register the task again.")
                    data["tasks"][args.pane] = task
                    data["outcomes"].pop(args.pane, None)
                else:
                    previous = data["outcomes"].get(args.pane)
                    row = review(rows, data)
                    if args.status == "complete":
                        task = data["tasks"][args.pane]
                        project = kata_runtime.task_project(state_dir, binary, task)
                if not project:
                    if args.command == "outcome":
                        remember_outcome(data, row, datetime.now(timezone.utc), kata_verified=False)
                    write_json(path, data)
                    return 0

            # Release the state lock during Kata I/O, then check the live turn again.
            proof = data["outcomes"][args.pane]["evidence"]
            closed = kata_runtime.closed_done(project, task, proof, (previous or {}).get("closed_at"))
            with state_lock(state_dir):
                rows, data = current()
                if (project != kata_runtime.task_project(state_dir, binary, task)
                        or previous != data["outcomes"].get(args.pane)):
                    raise ValueError("Project or review changed; verify the task again")
                row = review(rows, data)
                # A reassignment can move the same issue to another pane during the read.
                closes = data.setdefault("kata_closes", {}).setdefault(task["project_uid"], {})
                last = closes.get(task["issue_uid"])
                if last and closed <= parse_schedule_time(last):
                    raise ValueError("Kata has no new done close. Complete not recorded")
                closes[task["issue_uid"]] = closed.isoformat()
                data["outcomes"][args.pane]["closed_at"] = closed.isoformat()
                remember_outcome(data, row, datetime.now(timezone.utc), kata_verified=True)
                write_json(path, data)
                return 0
        if args.command == "watch":
            import desktop
            if args.interval <= 0:
                parser.error("--interval must be positive")
            from lantern_views import record_watcher
            record_watcher(state_dir, "field")
            feed = ScheduleFeed(lambda: kata_schedules(state_dir, binary, args.timeout, feed))
            person = None
            if desktop.reads(binary):
                import decisions
                person = decisions.Person(state_dir)
                feed.projects = ProjectFeed(state_dir, binary, args.timeout)
                feed.inbox = InboxFeed(state_dir, binary, args.timeout)
            feed.runtime = tracked_chat(state_dir, binary)
            colors = not args.plain and "NO_COLOR" not in os.environ
            old_body = None
            with Readout() as screen:
                while not screen.stop.is_set():
                    now = datetime.now(timezone.utc)
                    rendered_decisions = False
                    try:
                        name = person() if person else ""
                        if name:
                            # Kata wakes are sent from this poll, so it runs even though the view drops its rows.
                            feed.poll()
                            output = decisions.view(state_dir, name, now, colors, shutil.get_terminal_size((88, 24)).columns)
                            rendered_decisions = True
                        else:
                            output = refresh(state_dir, binary, args.timeout, now, colors, feed.poll(), feed.alerts,
                                             tasks=feed.runtime, project=feed.projects.poll() if feed.projects else None,
                                             inbox=feed.inbox.poll() if feed.inbox else None)
                    except (RuntimeError, ValueError, OSError) as exc:
                        output = f"FIELD STATUS unavailable: {exc}\n"
                    if rendered_decisions:
                        # A resize can change only the decisions clock line.
                        body = output
                    else:
                        body = output.split("\n", 1)[1] if "\n" in output else output
                    signature = (body, eastern(now).strftime("%Y%m%d%H%M"))
                    if signature != old_body:
                        screen.draw(output)
                        old_body = signature
                    screen.wait(args.interval)
        else:
            project, tasks, address, uid = kata_display(state_dir, binary)
            inbox = InboxFeed.unavailable if project is None and tasks else None
            if tasks and address:
                feed = InboxFeed(state_dir, binary, args.timeout)
                feed.update((project, tasks, address, uid))
                inbox = feed.rows
            print(refresh(state_dir, binary, args.timeout, datetime.now(timezone.utc), not args.plain,
                          tasks=tasks, inbox=inbox), end="")
            rows = read_json(state_dir / "field-status-rows.json", {"rows": []})["rows"]
            home = clean(read_json(state_dir / "views.json", {}).get("home_pane_id"))
            if pending_rows(rows, home):
                return 3
        return 0
    except KeyboardInterrupt:
        return 0 if args.command == "watch" else 130
    except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"field-status: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
