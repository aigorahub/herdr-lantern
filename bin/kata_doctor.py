"""Read-only diagnostics for Lantern's desktop Kata integration."""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

import desktop
import field_status as field
import kata_runtime as runtime


def probe(label, read, *, prerequisite=False):
    try:
        return read()
    except runtime.RequestFailed as exc:
        if exc.code in ("unauthorized", "forbidden", "permission_denied", "scoped_operation_forbidden",
                        "cron_permission_denied"):
            reason = "access denied. Check Kata credentials and project access."
        elif exc.exit_code == 4 or exc.code in ("not_found", "project_not_found"):
            reason = "not found. Check the project name or issue ID."
        elif exc.exit_code == 7 or exc.code == "daemon_unavailable":
            reason = "unreachable. Check the selected Kata daemon."
        else:
            reason = "request failed. Check Kata access and version."
    except subprocess.TimeoutExpired:
        reason = "timed out. Check the service and retry."
    except runtime.DeadlineExpired:
        reason = "skipped because the diagnostic deadline expired. Retry."
    except (OSError, RuntimeError, subprocess.SubprocessError):
        reason = "unavailable. Check settings and restart the affected service."
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        reason = "invalid data. Check settings and versions."
    print(label + ":", reason + (" Dependent checks skipped." if prerequisite else ""))


def chat_drift_status(config, state):
    """Read the saved chat identity without private-dir setup or other writes."""
    try:
        home = desktop.read_state(state / "home.json")
        start = desktop.read_state(state / "chat-start.json")
        address = home.get("terminal")
        saved = start.get("kata")
        if (not address or address != start.get("terminal") or not isinstance(saved, dict)
                or not all(isinstance(saved.get(key), str) for key in ("project", "runtime"))
                or home.get("instance") not in (None, desktop.instance_id(state))):
            return ""
        terminal = json.loads(desktop.run([runtime.executable("hc"), "get", "--json", address], timeout=5))
        if (terminal.get("address") == address and terminal.get("state") == "live"
                and ("created_ms" not in start or start["created_ms"] == terminal.get("created_ms"))
                and desktop.active_helper(terminal, config, home.get("helper_binary"))
                and saved != desktop.kata_settings(config)):
            return "restart to apply"
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        pass
    return ""


def diagnose(conf, state, ref):
    config = probe("settings", lambda: runtime.read_settings(conf) if runtime.configured(conf) else {}, prerequisite=True)
    if config is None:
        return
    try:
        desktop.validate_record_mode(config)
    except RuntimeError as exc:
        print("settings: invalid.", exc)
        return
    settings = desktop.kata_settings(config)
    project, mode = settings["project"], settings["runtime"]
    chat_status = chat_drift_status(config, state)
    if not mode:
        if project.strip():
            print("settings: external monitor. Run herdr-kata doctor.")
        else:
            if chat_status == "restart to apply":
                print("settings: Kata is off. Start a new Lantern chat to apply disabled settings.")
                print("chat: restart to apply")
            else:
                print("settings: Kata is off. Use lantern-app kata on --project NAME to enable it.")
        return
    print("settings: Kata record")
    print("Kenn:", "on" if settings.get("kenn") else "off")
    if chat_status == "restart to apply":
        print("chat: restart to apply")
    if not runtime.installed():
        print("CLI: missing. Install Kata on PATH. Other checks skipped.")
        return
    kata = runtime.Kata(None, 20)
    cli = probe("CLI", lambda: kata.read("version"), prerequisite=True)
    if not cli:
        return
    if not isinstance(cli.get("version"), str) or not cli["version"].strip():
        print("CLI: missing version. Update Kata. Other checks skipped.")
        return
    print("CLI: available")
    health = probe("daemon", lambda: kata.read("health"), prerequisite=True)
    if not health:
        return
    selected = health.get("selected")
    if health.get("ok") is not True or not isinstance(selected, dict) or selected.get("state") != "ready":
        print("daemon: not ready. Check the selected Kata daemon. Other checks skipped.")
        return
    kind = selected.get("kind")
    location = "remote" if kind == "remote" else "local" if kind in ("local", "local_profile") else "unknown location"
    if location != "local":
        print(f"daemon: {location}. Select a local Kata daemon. Other checks skipped.")
        return
    print(f"daemon: ready ({location})")
    result = probe("project", lambda: kata.read("projects", "show", operand=project), prerequisite=True)
    if result is None:
        return
    record = result.get("project")
    if (not isinstance(record, dict) or record.get("active") is not True or record.get("name") != project
            or not isinstance(record.get("uid"), str) or not record["uid"].strip()):
        print("project: inactive or mismatched. Select an active project by name. Other checks skipped.")
        return
    uid = kata.project_uid = record["uid"]
    if (config.get("HELPER_KATA_PROJECT_UID") or uid) != uid:
        print("project: changed. Verify the project and run lantern-app kata on again. Other checks skipped.")
        return
    print("project: active")
    kata.project = project
    for label, args in (("open issues", ("list", "--status", "open")), ("ready issues", ("ready",))):
        rows = probe(label, lambda args=args: runtime.issues_by_uid(kata.read(*args, "--limit", "1"), kata))
        if rows is not None:
            print(label + ":", "readable" if rows else "empty")
    if ref is not None:
        probe("issue", lambda: issue_checks(kata, ref, state))
    local = probe("authority", lambda: authority_checks(kata, uid), prerequisite=True)
    probe("Field Status", lambda: watcher_check(kata, state))
    target = probe("target", lambda: field.read_json(state / "kata-target.json", {}).get("target"))
    if not isinstance(target, str) or not target or not target.isprintable():
        print("target: missing. Restart the Lantern chat. Chat, job and run checks skipped.")
        return
    probe("chat", lambda: chat_check(kata, state, target, settings))
    catalog = probe("jobs", kata.catalog) if local else None
    if catalog is None:
        print("runs: indeterminate. The job catalog is needed to distinguish Lantern wakes from native jobs.")
        return
    probe("jobs", lambda: job_checks(catalog, state, target, uid))
    run_checks(kata, target)


def authority_checks(kata, uid):
    caps = kata.read("cron", "capabilities")
    if caps.get("project_uid") != uid:
        print("authority: project changed. Check the selected project. Grant, job and run checks skipped.")
        return None
    try:
        _, paused = kata.parse_authority(caps)
    except ValueError:
        policy = caps.get("execution")
        replica = isinstance(policy, dict) and policy.get("replica") is True
        print("authority:", "replica." if replica else "unsupported.", "Use local execution in all mode. Jobs skipped.")
        local = False
    else:
        print("authority: local", "(paused). Check the project pause." if paused else "(active)")
        local = True
    access = caps.get("access")
    for grant in ("define", "observe"):
        value = access.get(grant) if isinstance(access, dict) else None
        if value is True:
            print(grant + ": allowed")
        else:
            print(grant + ":", "denied." if value is False else "unknown.", "Ask the project owner to check cron access.")
    return local


def watcher_running(kata, state):
    home = field.read_json(state / "home.json", {})
    address = home.get("field", {}).get("terminal")
    if address and not address.startswith("-") and "/" not in address:
        terminal = json.loads(desktop.run([runtime.executable("hc"), "get", "--json", address], timeout=kata.remaining()))
        if terminal.get("address") == address and terminal.get("state") == "live":
            fg = desktop.readout_process(terminal, state, "field")
            if desktop.current_watcher({"foreground_processes": [fg]}, desktop.ROOT, state, "field"):
                return True
    return False


def watcher_check(kata, state):
    if watcher_running(kata, state):
        print("Field Status: running")
    else:
        print("Field Status: missing or outdated. Reopen Lantern to start the watcher.")


def chat_check(kata, state, target, settings):
    start = field.read_json(state / "chat-start.json", {})
    home = field.read_json(state / "home.json", {})
    if (start.get("project") != kata.project or start.get("target") != target or start.get("kata") != settings
            or start.get("project_uid") != kata.project_uid
            or home.get("instance") != desktop.instance_id(state)
            or Path(home["config"]).resolve() != desktop.config_dir().resolve()):
        print("chat: restart the Lantern chat to apply settings.")
        return
    block = runtime.idle(state, start, kata)
    print("chat:", block + ". Check the chat before expecting a wake." if block else "idle")


def job_checks(catalog, state, target, uid):
    legacy = "lantern-" + desktop.instance_id(state)[:16]
    monitor, specs, reasons, block = runtime.schedules(state, catalog, target, uid, legacy)
    if block:
        print("jobs:", block + ". Check the project and monitor settings.")
        if block == "herdr-kata is delivering":
            return
    duplicates = "more than one Lantern job"
    if duplicates in reasons.values():
        print("monitor: duplicate monitors. Keep only one Lantern monitor.")
    else:
        print("monitor:", "configured" if monitor else "missing. Ask Lantern to monitor unfinished work if needed.")
    print("schedules:", "approved" if specs else "none approved")
    if any(reason != duplicates for reason in reasons.values()):
        print("jobs: some rejected. Check schedule definitions and local approvals.")
    if any("tzdata" in reason for reason in reasons.values()):
        print("jobs: time zone unavailable. Install Python tzdata.")


def run_checks(kata, target):
    waiting = probe("runs", lambda: pending_reports(kata, target))
    missed = probe("run history", lambda: runtime.missed_wake(kata, target, diagnostic=True) is not None)
    if missed:
        print("runs: a recent wake got no report. Check the chat and Field Status.")
    elif waiting is False and missed is False:
        print("runs: none awaiting a report")
    elif waiting is None:
        print("runs: indeterminate. Check the running observations.")


def pending_reports(kata, target):
    waiting = False
    for run in runtime.runs(kata, "running", target, diagnostic=True):
        if not runtime.ours(run, target, kata.project_uid):
            continue
        if time.time() - field.parse_schedule_time(run["started_at"]).timestamp() >= runtime.WAIT:
            print("runs: no report for at least 15 minutes. Check the chat and Field Status.")
            return True
        waiting = True
    if waiting:
        print("runs: waiting for a report")
    return waiting


def issue_checks(kata, ref, state):
    if not re.fullmatch("[a-z0-9]{4,}", ref):
        print("issue: use the short issue ID.")
        return
    data = kata.read("show", ref)
    issue = data["issue"]
    if (issue["short_id"] != ref or not isinstance(issue["labels"], list)
            or issue.get("project_uid", kata.project_uid) != kata.project_uid
            or data.get("project_uid", kata.project_uid) != kata.project_uid):
        raise ValueError()
    if issue["status"] == "open":
        if issue.get("owner"):
            expires = issue.get("assignment_expires_on")
            if expires:
                active = field.parse_schedule_time(expires).timestamp() > time.time()
                print("take: owned. Wait until the claim expires." if active else "take: owned. Expiry passed. Recheck ownership.")
            else:
                print("take: owned without expiry. Check with the owner.")
        else:
            print("take: open and unowned. Recheck before claiming.")
    else:
        print("take: not open. Choose an open issue.")
    if "lantern-task" not in issue["labels"]:
        print("tracking: missing lantern-task label. Ask Lantern to verify tracking.")
    children = data.get("children", [])
    if any(child["status"] == "open" for child in children):
        print("completion: open children. Finish them first.")
    elif any(child.get("closed_reason") != "done" for child in children):
        print("completion: check children that did not close as done.")
    verification = data.get("verification") or {}
    if verification.get("required") and not verification.get("confirmed"):
        print("completion: independent confirmation required.")
    if verification.get("open_refutations"):
        print("completion: review open refutations.")
    proof = data.get("close_evidence")
    fields = {"commit": "sha", "pr": "url", "test": "command"}
    if isinstance(proof, list) and any(isinstance(item, dict) and item.get("type") in fields
                                      and isinstance(value := item.get(fields[item["type"]]), str) and value.strip()
                                      for item in proof):
        print("proof: available. Verify it against the assignment.")
    else:
        print("proof: unavailable. Supply evidence for a done close.")
    outcomes = field.acceptance_state(state)
    tasks = [(pane, task) for pane, task in outcomes["tasks"].items()
             if task.get("id") == ref and task.get("project") == kata.project]
    if not tasks:
        print("Complete: no local registration. Check the task ID.")
    elif issue.get("status") != "closed" or issue.get("closed_reason") != "done":
        print("Complete: requires a done close after registration.")
    else:
        closed = field.parse_schedule_time(issue["closed_at"])
        for pane, task in tasks:
            if (task.get("project_uid") != kata.project_uid or not task.get("issue_uid")
                    or task["issue_uid"] != issue.get("uid")):
                print("Complete: registration changed. Verify the project and issue before registering again.")
                continue
            previous = (outcomes.get("kata_closes", {}).get(task.get("project_uid"), {}).get(task.get("issue_uid"))
                        or outcomes["outcomes"].get(pane, {}).get("closed_at"))
            if (closed <= field.parse_schedule_time(task["registered_at"])
                    or (previous and closed <= field.parse_schedule_time(previous))):
                print("Complete: stale close. Check the latest registered work.")
            else:
                print("Complete: fresh done close. Verify the current turn and proof.")
