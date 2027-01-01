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
REVIEW_SECTIONS = ("VERIFICATION PENDING", "NOT COMPLETE")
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
    unlinked: tuple[str, ...] = ()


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
            agent_identity = clean(agent_name)
            if len(occupants) > 1 and not agent.get("name"):
                agent_name = f"{agent_name} · {agent.get('pane_id') or occupant_index + 1}"
            rows.append({
                "tab_id": tab_id,
                "pane_id": clean(agent.get("pane_id")),
                "terminal_id": clean(agent.get("terminal_id")),
                "workspace": clean(workspace.get("label") or tab.get("workspace_id") or "?"),
                "tab": clean(tab.get("label") or tab_id),
                "agent": clean(agent_name),
                "agent_identity": agent_identity,
                "unnamed": bool(agent) and not agent.get("name"),
                "raw_status": raw_status,
                "state_change_seq": agent.get("state_change_seq"),
                "completion_seq": agent.get("completion_seq"),
                "agent_session": agent.get("agent_session"),
                "has_agent": bool(agent),
                "sort_index": index * 1000 + occupant_index,
            })
    return rows


def session_identity(row: dict) -> dict:
    return {"tab_id": row.get("tab_id"), "terminal_id": row.get("terminal_id"),
            "agent_session": row.get("agent_session"), "agent": row.get("agent_identity", row.get("agent"))}


def reconcile(live: list[dict], previous: dict, now: datetime) -> list[dict]:
    old = {row.get("pane_id"): row for row in previous.get("rows", [])}
    for row in live:
        prior = old.get(row.get("pane_id"), {})
        previous_identity = session_identity(prior)
        # Older shared rows bound the review token to the pane-suffixed display name.
        # Retain that identity for this session even after the other occupant leaves.
        if row.get("unnamed") and row.get("pane_id") and prior.get("unnamed", "agent_identity" not in prior):
            legacy = f"{row['agent_identity']} · {row['pane_id']}"
            if dict(session_identity(row), agent=legacy) == previous_identity:
                row["agent_identity"] = legacy
        same_session = session_identity(row) == previous_identity
        epoch = prior.get("work_epoch", 0) if same_session else 0
        if not same_session or (row["raw_status"] == "working" and prior.get("raw_status") != "working"):
            epoch += 1
        row["work_epoch"] = epoch
        row["session_epoch"] = prior.get("session_epoch") if same_session else None
        if not row["session_epoch"]:
            row["session_epoch"] = uuid.uuid4().hex
    return live


def acceptance_state(state_dir: Path) -> dict:
    data = read_json(state_dir / "field-status-outcomes.json", {"tasks": {}, "outcomes": {}})
    if not isinstance(data.get("tasks"), dict) or not isinstance(data.get("outcomes"), dict):
        raise ValueError("invalid field status outcomes")
    return data


def outcome_token(row: dict, task: dict) -> str:
    # Bind to both the provider turn and the observed work cycle. New task
    # registrations invalidate an outcome even when the provider stays idle.
    identity = session_identity(row)
    identity.update({key: row.get(key) for key in ("pane_id", "state_change_seq", "completion_seq",
                                                  "work_epoch", "session_epoch", "raw_status")})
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


def helper_label(addresses):
    return f"{len(addresses)} helper{'s' if len(addresses) != 1 else ''}"


def helper_text(row):
    helpers = row.get("helpers", {})
    parts = []
    if working := helpers.get("working"):
        parts.append(f"{helper_label(working)} still working or waiting ({', '.join(working)})")
    if unclear := helpers.get("unclear"):
        parts.append(f"Check {helper_label(unclear)}, state unclear ({', '.join(unclear)})")
    if detail := row.get("tool_helpers"):
        parts.append(detail)
    return ". ".join(parts)


def unlinked_warning(addresses):
    verb, pronoun = ("belongs", "it") if len(addresses) == 1 else ("belong", "them")
    return (f"Can't tell which lead {helper_label(addresses)} {verb} to ({', '.join(addresses)}). "
            f"Check {pronoun} before closing.")


def pending_rows(rows: list[dict], home_pane_id: str = "") -> list[dict]:
    return [{"pane_id": row["pane_id"], "tab_id": row["tab_id"], "task": row.get("task"),
             "token": row["outcome_token"], "state": row["raw_status"],
             **({"helpers": text} if (text := helper_text(row)) else {})} for row in rows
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
    if status == "complete" and row.get("helpers", {}).get("working"):
        retry = "it stops" if len(row["helpers"]["working"]) == 1 else "they stop"
        raise ValueError(f"{helper_text(row)}. Complete not recorded; retry when {retry}")
    if not evidence.strip() or not summary.strip():
        raise ValueError("outcome requires evidence and summary")
    previous = data["outcomes"].get(row["pane_id"], {})
    outcome = {"token": token, "task": task_id, "status": status,
               "evidence": evidence.strip(), "summary": clean(summary, 180)}
    if "closed_at" in previous:
        outcome["closed_at"] = previous["closed_at"]
    data["outcomes"][row["pane_id"]] = outcome


def free_gate_id(key: str, important: dict, aliases: dict, gates: dict) -> str:
    reserved = set(important).union(gates, aliases, aliases.values())
    number = 1
    while True:
        suffix = "-review" if number == 1 else f"-review-{number}"
        target = key[:90 - len(suffix)] + suffix
        if target not in reserved:
            return target
        number += 1


def notes(state_dir: Path, *, important_set: str | None = None) -> dict:
    data = read_json(state_dir / "field-status-notes.json", {"important": {}, "needs_you": {}, "keep": {}, "done": {}})
    for key in ("important", "needs_you", "review_gates", "review_gate_aliases", "keep", "done"):
        if key not in data:
            continue
        if not isinstance(data.get(key), dict):
            raise ValueError(f"invalid {key} notes")
    # Existing review-gate notes remain visible under Important. The legacy
    # note command remains an alias while running Lantern sessions update.
    # The next note write persists the migration.
    important = data.get("important", {}).copy()
    gates = data.get("review_gates", {})
    aliases = data.get("review_gate_aliases", {})
    if any(not isinstance(target, str) for target in aliases.values()):
        raise ValueError("invalid review gate alias")
    for key, text in gates.items():
        target = key
        if key in important or key in aliases.values():
            # Reserve even the gate ids we have yet to migrate.
            target = free_gate_id(key, important, aliases, gates)
        aliases[key] = target
        important[target] = text
    # A persisted ID is an edit. A new ID must not take over a gate imported
    # in this write or a cleared gate that an older session may retry.
    if important_set is not None and important_set not in data.get("important", {}):
        for gate, target in aliases.items():
            if target == important_set:
                replacement = free_gate_id(gate, important, aliases, {})
                aliases[gate] = replacement
                if target in important:
                    important[replacement] = important.pop(target)
                break
    return {"important": important,
            **({"review_gate_aliases": aliases} if aliases else {}),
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
                        colors: bool, extra=(), columns=88) -> None:
    lines.append(color(title, shade, colors))
    if not actions and not extra:
        lines.append("• None")
    for action in actions.values():
        prefix = "• "
        for part in wrap_cells(clean(action, 180), max(2, columns - 2)):
            lines.append(prefix + part)
            prefix = "  "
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
    append_note_section(lines, "IMPORTANT", important, "red", colors, columns=columns)
    append_note_section(lines, "NEEDS YOU", note_data.get("needs_you", {}), "purple", colors, inbox, columns)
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
                for detail in (done_summary(row, note_data), helper_text(row)):
                    lines.extend(textwrap.wrap("  " + detail, width=width,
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


def kata_text(value: object, limit: int | None = 90) -> str:
    return clean("".join(c if c.isprintable() else " " for c in str(value or "")), limit)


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


def next_time(spec, trigger, *, monitor=False):
    now = time.time()
    local = spec.next_after(now)
    if local is None:
        return "no later time"
    if monitor:
        return "next " + eastern(local).strftime("%H:%M ET")
    if trigger["kind"] == "cron":
        pattern = "%a %b %d %H:%M" if local.timestamp() - now >= 6 * 86400 else "%a %H:%M"
        return "next " + local.strftime(pattern) + " " + kata_text(trigger["timezone"])
    return "next " + schedule_time(local.isoformat()) + " ET"


def kata_display(state_dir: Path, binary: str, *, raise_timeout=False) -> tuple[str | None, bool | None, str, str]:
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
                uid = kata_runtime.project_binding(state_dir, settings)
                return project, mode == "lantern", settings.get("HELPER_KATA_INBOX", ""), uid
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            if raise_timeout and isinstance(exc, subprocess.TimeoutExpired):
                raise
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

    try:
        project, runtime, address, uid = kata_display(
            state_dir, binary, raise_timeout=bool(feed and feed.runtime and feed.due))
    except subprocess.TimeoutExpired:
        feed.observe(None, True, "", "")
        feed.pending = True
        return ["unknown: Kata did not answer"]
    if feed:
        feed.observe(project, runtime, address, uid)
        if not project or not runtime:
            feed.specs.clear()
    if runtime is None:
        return ["invalid Kata settings: check HELPER_KATA_RUNTIME and HELPER_KATA_PROJECT"]
    if project is None:
        return ["unknown: Kata did not answer"] if runtime else None
    if feed:
        feed.runtime = runtime
        feed.pending = feed.deferred = feed.retry_on_timeout = False
    if not project:
        if feed:
            feed.alerts = []
        return None
    try:
        target = block = ""
        if feed and runtime:
            target = read_json(state_dir / "kata-target.json", {}).get("target")
            feed.retry_on_timeout = bool(target and feed.due)
        kata = kata_runtime.Kata.local(project, 3 * timeout, uid) if runtime else kata_runtime.Kata(project, 3 * timeout)
        data = kata.catalog()
        if target:
            block = kata_runtime.tick(kata, state_dir, data, target, feed)
            feed.retry_on_timeout = False
        elif feed and feed.runtime:
            feed.specs.clear()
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
                elif block == kata_runtime.CHECKING:
                    detail = "blocked: " + block
                elif job["uid"] in feed.reasons:
                    detail = kata_text(feed.reasons[job["uid"]])
                elif job["uid"] in feed.specs:
                    detail = next_time(feed.specs[job["uid"]], definition["trigger"], monitor=job is feed.monitor)
                    if block:
                        detail += " · blocked: " + block
                elif block:
                    detail = "blocked: " + block
            suffix = f" · {detail}" if detail else ""
            rows.append(f"{kata_text(job['name'])} · {kata_text(schedule)}{suffix} · {last}")
        if feed:
            feed.alerts = kata_runtime.alerts(kata, target) if target else []
        return rows
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        # A read can time out before admission. The retry checks the project, event
        # and discard cutoff again before reusing a verified preview.
        if feed:
            if isinstance(exc, (kata_runtime.DeadlineExpired, subprocess.TimeoutExpired)):
                feed.pending = feed.pending or feed.retry_on_timeout
            else:
                feed.specs.clear()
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
        self.runtime = self.pending = self.deferred = False
        self.specs = {}
        self.monitor = None
        self.preview_attempts = {}
        self.short_poll = None
        self.checked_monitor = None
        self.attempted_admissions = {}
        self.reasons = {}
        self.alerts = []
        self.due = None
        self.last_poll = time.time()
        self.window_start = self.started = self.last_poll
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
            self.next_read = self.now() + (min(delay, 5) if self.pending or self.deferred else delay)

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
        # A gap on the next poll must not change the window this worker is checking.
        self.window_start = self.started
        self.due = minute if minute * 60 > self.window_start else None
        super().start()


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
    rows = reconcile(live, previous, now)
    apply_outcomes(rows, acceptance_state(state_dir))
    home_pane_id = clean(read_json(state_dir / "views.json", {}).get("home_pane_id"))
    if previous.get("rows") != rows:
        write_json(path, {"schema": 1, "rows": rows})
    unlinked = attach_helpers(rows, world) if world else ()
    return Field(rows, agents, home_pane_id, home_terminal, world, unlinked)


class HelperFeed(MinuteFeed):
    def lookup(self, leads, timeout):
        if self.worker is None or not self.worker.is_alive():
            self.leads, self.timeout = leads, timeout
        return self.poll() or {}

    def update(self):
        import tool_helpers
        self.rows = tool_helpers.read(self.leads, self.timeout)
        self.next_read = self.now() + 60


def attach_tool_helpers(field, timeout, feed=None, sections=REVIEW_SECTIONS):
    if not field.world:
        return
    agents = {a.get("terminal_id"): a for a in field.agents if a.get("agent") in ("claude", "codex")}
    leads = {(address, row["outcome_token"]): (agents[address], field.world.terminals[address])
             for section in sections for row in field.rows if (address := row["terminal_id"]) in agents
             and address in field.world.terminals and section_for(row, {}, field.home_pane_id) == section}
    if not leads:
        return
    import tool_helpers
    details = feed.lookup(leads, timeout) if feed else tool_helpers.read(leads, timeout)
    for row in field.rows:
        if detail := details.get((row["terminal_id"], row["outcome_token"])):
            # Cleanup skips a lead with an unfinished helper, but a failed check is only a hint.
            if sections == ("DONE",) and detail.startswith("Couldn't check"):
                row["helper_hint"] = f": {detail}"
            else:
                row["tool_helpers"] = detail


def refresh(state_dir: Path, binary: str, timeout: float, now: datetime, colors: bool,
            schedules: list[str] | None = None, alerts=(), tasks: bool = False, project=None, inbox=None, helpers=None) -> str:
    with state_lock(state_dir):
        note_data = notes(state_dir)
        field = live_field(state_dir, binary, timeout, now)
    attach_tool_helpers(field, timeout, helpers, sections=(*REVIEW_SECTIONS, "DONE"))
    # The viewport clips at the measured width even below render's layout floor.
    columns = shutil.get_terminal_size((88, 24)).columns
    if field.unlinked and any(section_for(row, note_data, field.home_pane_id) in REVIEW_SECTIONS
                              for row in field.rows):
        alerts = [*alerts, unlinked_warning(field.unlinked)]
    return render(field.rows, note_data, now, colors, columns, field.home_pane_id,
                  warning=machine_warning(field.rows, width=columns), schedules=schedules, alerts=alerts, tasks=tasks,
                  project=project, inbox=inbox)


def ancestors(address, terminals):
    visited = {address}
    parent = terminals[address].get("parent")
    while (isinstance(parent, str) and parent and parent not in visited
           and ("/" not in parent or parent in terminals)):
        yield parent
        visited.add(parent)
        terminal = terminals.get(parent)
        parent = terminal.get("parent") if isinstance(terminal, dict) else None


def effective_state(terminal):
    """hc's word for a terminal: the root status, else a blocked child record."""
    status, records = terminal.get("status"), terminal.get("records")
    if isinstance(status, dict):
        return status.get("state")
    # A child can block, on a trust dialog say, before the root session reports.
    blocked = isinstance(records, dict) and any(
        isinstance(record, dict) and record.get("state") == "blocked" for record in records.values())
    return "blocked" if blocked else None


def attach_helpers(rows, world):
    agents = {row["terminal_id"]: row for row in rows if row["has_agent"]}
    programs = set.union(*AGENT_PROGRAMS.values())
    unlinked = []
    for address, terminal in world.terminals.items():
        if terminal.get("state") != "live" or agents.get(address, {}).get("task"):
            continue
        state = effective_state(terminal)
        if not state:
            foreground = terminal.get("foreground")
            if not isinstance(foreground, dict) or not (
                    identities(foreground) & programs or is_codex_launcher(foreground.get("argv"))):
                continue
        if state in ("idle", "done"):
            continue
        kind = "working" if state in ("working", "blocked") else "unclear"
        linked = False
        for parent in ancestors(address, world.terminals):
            if parent not in world.terminals:
                if not linked and address not in agents:
                    unlinked.append(clean(address))
                break
            if lead := agents.get(parent):
                linked = True
                lead.setdefault("helpers", {}).setdefault(kind, []).append(clean(address))
                if lead.get("task"):
                    break
    return tuple(unlinked)


def running_children(terminals: dict[str, dict]) -> dict[str, str]:
    children = {}
    for address, terminal in terminals.items():
        if "/" in address or terminal.get("state") != "live":
            continue
        for parent in ancestors(address, terminals):
            if parent in terminals:
                children.setdefault(parent, address)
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
            agent = agents.get(row["pane_id"], {})
            reason = reap_skip_reason(row, agent, field, keep, children)
            row = dict(row, cwd=agent.get("foreground_cwd") or agent.get("cwd"))
            plan.append((row, "skip" if reason else "close", reason))
    return plan


def executable(value: str) -> str:
    name = Path(value).name
    return name.lower().removesuffix(".exe") if sys.platform == "win32" else name


def identities(process: dict) -> set[str]:
    argv = process.get("argv")
    first_arg = argv[0] if isinstance(argv, list) and argv else None
    return {executable(value)
            for value in (first_arg, process.get("argv0"), process.get("name"))
            if isinstance(value, str) and value}


def is_codex_launcher(argv) -> bool:
    return (isinstance(argv, list) and len(argv) >= 2 and all(isinstance(arg, str) for arg in argv)
            and executable(argv[0]) == "node" and os.path.normcase(Path(argv[1]).name) in {"codex", "codex.js"})


def codex_launcher_matches(process: dict, processes: list[dict], desktop_pane: bool) -> bool:
    import desktop

    argv = process.get("argv")
    if not is_codex_launcher(argv):
        return False

    def native_codex(args: list[str]) -> bool:
        return executable(args[0]) == "codex" and args[1:] == argv[2:]

    # Desktop reports only the launcher. Legacy must report the same child we verify.
    if desktop_pane:
        return desktop.matching_child(process.get("pid"), native_codex) is not None
    parent = process.get("pid")
    listed = [p for p in processes if identities(p) == {"codex"}]
    if sys.platform != "win32":
        pids = {p["pid"] for p in listed if type(p.get("pid")) is int}
        return bool(pids) and desktop.matching_child(parent, native_codex) in pids

    # Windows cannot read live argv. Bind Herdr's listed arguments to one verified child.
    from kata_runtime import windows_parent

    if len(listed) != 1 or type(parent) is not int or parent <= 0:
        return False
    pid, args = listed[0].get("pid"), listed[0].get("argv")
    if (type(pid) is not int or pid <= 0 or pid == parent or not isinstance(args, list)
            or not args or not isinstance(args[0], str) or not native_codex(args)):
        return False
    try:
        start = desktop.runtime.process_start(pid)
        return (bool(start) and windows_parent(pid) == parent
                and executable(desktop.runtime.windows_program(pid)) == "codex"
                and desktop.runtime.process_start(pid) == start)
    except (OSError, RuntimeError, ValueError, OverflowError):
        return False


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
        if provider.casefold() == "codex" and "node" in names:
            if not codex_launcher_matches(process, processes, field.world is not None):
                return False
            found_agent = True
            continue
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


def checkout_hint(cwd: object, timeout: float, hints: dict[str, str]) -> str:
    unavailable = ": could not check for uncommitted changes"
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return unavailable
    if cwd in hints:
        return hints[cwd]
    root = cwd
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, env=env,
                             capture_output=True, check=True, timeout=timeout)
        root = os.fsdecode(top.stdout.removesuffix(b"\n"))
        if root not in hints:
            changes = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                                      "status", "--porcelain", "--untracked-files=normal"], cwd=root, env=env,
                                     capture_output=True, check=True, timeout=timeout)
            if changes.stdout:
                hints[root] = ": uncommitted changes in checkout"
            else:
                hints[root] = unavailable if changes.stderr else ""
    except (OSError, ValueError, subprocess.SubprocessError):
        hints[root] = unavailable
    hints[cwd] = hints[root]
    return hints[cwd]


def reap(state_dir: Path, binary: str, timeout: float, panes: list[str], yes: bool) -> int:
    with state_lock(state_dir):
        field = live_field(state_dir, binary, timeout, datetime.now(timezone.utc))
        plan = reap_plan(field, notes(state_dir)["keep"])
    candidates = [row for row, verdict, _ in plan if verdict == "close"]
    attach_tool_helpers(field._replace(rows=candidates), timeout, sections=("DONE",))
    warning = machine_warning(field.rows)
    if warning:
        print(warning)
    finished = sum(row["has_agent"] and row["raw_status"] == "done" for row in field.rows)
    print(f"finished agents open: {finished}")

    requested = dict.fromkeys(panes)
    hints = {}
    listed_panes = set()
    failed = False
    for row, verdict, reason in plan:
        pane = row["pane_id"]
        listed_panes.add(pane)
        label = f'{pane} {row["agent"]}'
        if verdict == "skip" or (reason := row.get("tool_helpers")):
            print(f"skipped {pane if pane in requested else label}: {reason}")
        elif not yes or (requested and pane not in requested):
            print(f"would close {label}{row.get('helper_hint', '')}{checkout_hint(row['cwd'], timeout, hints)}")
        else:
            row.pop("helper_hint", None)  # Drop the first read's hint, which the recheck below replaces.
            attach_tool_helpers(field._replace(rows=[row]), timeout, sections=("DONE",))
            with state_lock(state_dir):
                try:
                    reason = row.get("tool_helpers") or reap_candidate(state_dir, binary, timeout, row)
                except (RuntimeError, OSError, ValueError, KeyError, TypeError, IndexError,
                        subprocess.SubprocessError) as exc:
                    print(f"failed {label}: {exc}")
                    failed = True
                else:
                    print(f"skipped {label}: {reason}" if reason else f"closed {label}{row.get('helper_hint', '')}")
    for pane in requested:
        if pane not in listed_panes:
            print(f"skipped {pane}: not found")
    if all(row.get("tool_helpers") for row in candidates):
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
    outcome = sub.add_parser("outcome", help="record a review against a live stopped turn")
    outcome.add_argument("pane")
    outcome.add_argument("--task", required=True)
    outcome.add_argument("--token", required=True)
    outcome.add_argument("--status", choices=("complete", "incomplete", "blocked", "cancelled", "superseded"), required=True)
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
        if args.command == "note":
            if args.kind == "done" and args.operation == "set":
                raise ValueError("note done cannot accept a task; use task, pending, and outcome with evidence")
            if args.operation == "set" and not clean(args.text):
                parser.error("note set requires text")
            with state_lock(state_dir):
                key = clean(args.id)
                data = notes(state_dir, important_set=key if args.kind == "important" and args.operation == "set" else None)
                group = "needs_you" if args.kind == "needs-you" else (
                    args.kind if args.kind in ("keep", "done") else "important")
                aliases = data.get("review_gate_aliases", {})
                if args.kind == "review-gate":
                    if key not in aliases and key in aliases.values():
                        if args.operation == "clear":
                            return 0
                        aliases[key] = free_gate_id(key, data["important"], aliases, {})
                    # Keep the alias after clear so a retry cannot delete the original Important note.
                    key = aliases.get(key, key)
                if args.operation == "set":
                    if group == "keep":
                        rows = read_json(state_dir / "field-status-rows.json", {"rows": []}).get("rows", [])
                        matches = [row for row in rows if isinstance(row, dict) and
                                   (row.get("pane_id") == key or row.get("tab_id") == key)]
                        if not matches or (len(matches) > 1 and any(row.get("tab_id") != key for row in matches)):
                            raise ValueError(f"field status row {key!r} unavailable; refresh first")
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
                return live, acceptance_state(state_dir)

            def review(rows, data):
                record_outcome(find_agent(rows, args.pane), data, args.task, args.token,
                               args.status, args.evidence, args.summary)

            completing = args.command == "outcome" and args.status == "complete"
            if args.command == "pending" or completing:
                with state_lock(state_dir):
                    live = live_field(state_dir, binary, args.timeout, datetime.now(timezone.utc))
            if args.command == "pending":
                attach_tool_helpers(live, args.timeout, sections=("VERIFICATION PENDING",))
                pending = pending_rows(live.rows, live.home_pane_id)
                if pending and live.unlinked:
                    print(unlinked_warning(live.unlinked), file=sys.stderr)
                print(json.dumps(pending, sort_keys=True))
                return 3 if pending else 0
            if completing:
                row = find_agent(live.rows, args.pane)
                attach_tool_helpers(live._replace(rows=[row]), args.timeout)
                if detail := row.get("tool_helpers"):
                    print(detail, file=sys.stderr)

            path = state_dir / "field-status-outcomes.json"
            project = ""
            if args.command == "task":
                if not args.task_id.strip():
                    raise ValueError("task ID must not be empty")
                task = {"id": args.task_id, "generation": uuid.uuid4().hex}
                bound = kata_runtime.task_project(state_dir, binary, task)
                if bound:
                    task["project"] = bound
                    claim = kata_runtime.register(state_dir, task)
            with state_lock(state_dir):
                live, data = current()
                rows = live.rows
                if args.command == "task":
                    find_agent(rows, args.pane)
                    if bound != kata_runtime.task_project(state_dir, binary, task):
                        raise ValueError("Project changed. Register the task again.")
                    if bound:
                        # A handoff can leave the original expiry in the future.
                        kata_runtime.register(state_dir, task, expected=claim)
                        task["registered_at"] = kata_runtime.stamp()
                    data["tasks"][args.pane] = task
                    data["outcomes"].pop(args.pane, None)
                else:
                    previous = data["outcomes"].get(args.pane)
                    review(rows, data)
                    if args.status == "complete":
                        task = data["tasks"][args.pane]
                        project = kata_runtime.task_project(state_dir, binary, task)
                if not project:
                    write_json(path, data)
                    return 0

            # Release the state lock during Kata I/O, then check the live turn again.
            proof = data["outcomes"][args.pane]["evidence"]
            closed = kata_runtime.closed_done(project, task, proof, (previous or {}).get("closed_at"))
            with state_lock(state_dir):
                live, data = current()
                rows = live.rows
                if (project != kata_runtime.task_project(state_dir, binary, task)
                        or previous != data["outcomes"].get(args.pane)):
                    raise ValueError("Project or review changed; verify the task again")
                review(rows, data)
                # A reassignment can move the same issue to another pane during the read.
                closes = data.setdefault("kata_closes", {}).setdefault(task["project_uid"], {})
                last = closes.get(task["issue_uid"])
                if last and closed <= parse_schedule_time(last):
                    raise ValueError("Kata has no new done close. Complete not recorded")
                closes[task["issue_uid"]] = closed.isoformat()
                data["outcomes"][args.pane]["closed_at"] = closed.isoformat()
                write_json(path, data)
                return 0
        if args.command == "watch":
            import desktop
            if args.interval <= 0:
                parser.error("--interval must be positive")
            from lantern_views import record_watcher
            record_watcher(state_dir, "field")
            feed = ScheduleFeed(lambda: kata_schedules(state_dir, binary, args.timeout, feed))
            helpers = HelperFeed(time.monotonic)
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
                                             inbox=feed.inbox.poll() if feed.inbox else None, helpers=helpers)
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
