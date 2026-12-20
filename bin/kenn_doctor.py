"""Project-scoped Kenn preflight. Never install tools or create delivery receipts."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess

import desktop
import kata_doctor
import kata_runtime as runtime


ROW_STATES = {"ready", "missing", "unconfigured", "unreachable", "unauthorized", "incompatible", "stale", "unknown"}
PROBE_ERRORS = (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError)
TOOLS = (
    ("roborev", (("kata", "comment", "--help"), ("--confirm", "--refute")),
     (("config", "validate", "--global"), ())),
    ("kwt", (("changes", "--help"), ("--expected-repository", "--expected-generation", "--json")),
     (("list", "--help"), ("--json",))),
)
WAKE_FAILURES = {
    "daemon": ("unreachable", "Select a ready local Kata daemon"),
    "project": ("stale", "Verify the project name and saved UID"),
    "paused": ("incompatible", "Check the Kata project pause"),
    "replica": ("incompatible", "Choose a local execution project instead of a replica"),
    "mode": ("incompatible", "Select a project with execution mode all"),
    "source": ("incompatible", "Verify that the scheduler is local"),
    "define": ("unauthorized", "Check the cron define grant"),
    "observe": ("unauthorized", "Check the cron observe grant"),
    "cron": ("incompatible", "Check cron_v1 support"),
    "authority": ("unknown", "Check the execution policy and both cron grants"),
}


def safe_text(value):
    # Adapters supply short operator guidance, never raw CLI errors or response bodies.
    if not isinstance(value, str) or not value.isprintable() or len(value) > 240 or re.search(
        r"(?i)://|bearer\s|(?:token|secret|password|api[_-]?key)\s*[:=]|(?:^|\s)(?:~?/[^ ]+/|[a-z]:\\)", value
    ):
        return "Detail withheld"
    return value


def make_row(id, required, state, detail, next_action, *, checked_at=None):
    if state not in ROW_STATES or not isinstance(required, bool):
        raise ValueError("Invalid Kenn diagnostic row")
    when = checked_at or datetime.now(timezone.utc)
    return dict(id=id, required=required, state=state, detail=safe_text(detail), next_action=safe_text(next_action),
                checked_at=when.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"))


def tool_check(name, *checks, now):
    # RoboRev doctor may launch MCP servers. kwt list without --help may register a checkout.
    state = "incompatible"
    for args, flags in checks:
        try:
            result = subprocess.run([runtime.executable(name), *args], stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=3, encoding="utf-8", errors="replace")
            if result.returncode or any(not re.search(r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", result.stdout)
                                        for flag in flags):
                break
        except FileNotFoundError:
            state = "missing"
            break
        except (OSError, subprocess.SubprocessError):
            state = "unreachable"
            break
    else:
        detail = ("Typed replies supported and global configuration valid" if name == "roborev"
                  else "Repository listing and guarded checkout inspection supported")
        return make_row(name, True, "ready", detail, "", checked_at=now)
    return make_row(name, True, state, "Required capability or configuration unavailable",
                    "Check " + name + " " + " ".join(args), checked_at=now)


def valid_target(target):
    return isinstance(target, str) and re.fullmatch(r"lantern-[0-9a-f]{32}", target) is not None


def monitor_check(project, uid, state, now):
    kata = runtime.Kata(project, 5)
    kata.project_uid = uid
    legacy = "lantern-" + desktop.instance_id(state)[:16]
    try:
        binding = state / "kata-target.json"
        target = legacy
        if binding.exists():
            target = desktop.field.read_json(binding, {}).get("target")
            if not valid_target(target):
                raise ValueError("Invalid saved target")
        else:
            # A new installation has no target until the first chat starts.
            # A previously bound chat must never fall back to a different executor.
            start = desktop.field.read_json(state / "chat-start.json", {})
            if start.get("project_uid") == uid and start.get("project") == project and start.get("target"):
                return make_row("monitor", True, "stale", "The saved chat target is missing",
                                "Verify the original monitor before restarting Lantern", checked_at=now), {}
        catalog = kata.catalog()
        monitor, _, reasons, block = runtime.schedules(state, catalog, target, uid, legacy)
        # A user schedule can run once. Only the monitor proves continuing delivery.
        approved = {monitor["uid"]: monitor["definition_event_uid"]} if monitor else {}
    except PROBE_ERRORS:
        return make_row("monitor", True, "unknown", "Cannot verify schedule ownership",
                        "Check the saved target and Kata job catalog", checked_at=now), {}
    if block or reasons:
        return make_row("monitor", True, "incompatible", "Project paused or conflicting schedule",
                        "Verify one scheduler and review rejected jobs for this chat", checked_at=now), {}
    detail = "One monitor configured" if monitor else "No conflicting monitor"
    action = "" if approved else "No active monitor. Check disabled or deleted jobs before scheduling."
    return make_row("monitor", True, "ready", detail, action, checked_at=now), approved


def prerequisites(project, uid, directory, now):
    rows, approved = [], {}
    try:
        if not runtime.installed():
            raise FileNotFoundError
        facts = runtime.preflight_wake(project, uid)
        if not facts.get("project_uid") or uid and facts["project_uid"] != uid:
            raise ValueError("Project changed")
    except PROBE_ERRORS as exc:
        state = "incompatible"
        if isinstance(exc, FileNotFoundError):
            state = "missing"
        elif isinstance(exc, (OSError, subprocess.TimeoutExpired, runtime.DeadlineExpired)):
            state = "unreachable"
        elif isinstance(exc, runtime.RequestFailed):
            state = "unauthorized" if exc.code in ("unauthorized", "forbidden", "permission_denied",
                                                    "cron_permission_denied", "scoped_operation_forbidden") else "unknown"
        action = "Install the Kata CLI" if state == "missing" else "Check the project UID, local execution and cron grants"
        if isinstance(exc, runtime.WakePreflightError):
            state, action = WAKE_FAILURES.get(exc.reason, (state, action))
        rows.append(make_row("kata", True, state, "Project or wake authority unavailable", action, checked_at=now))
    else:
        rows.append(make_row("kata", True, "ready", "Active local project with wake authority", "", checked_at=now))
        monitor, approved = monitor_check(project, facts["project_uid"], directory, now)
        rows.append(monitor)
    rows.extend(tool_check(*tool, now=now) for tool in TOOLS)
    return rows, approved


def require_enrollment(project, uid):
    rows, _ = prerequisites(project, uid, desktop.state_path(), datetime.now(timezone.utc))
    failed = [row["id"] for row in rows if row["state"] != "ready"]
    if failed:
        raise RuntimeError("Kenn unavailable (" + ", ".join(failed) + "). Run lantern-app kata doctor --kenn --project NAME.")


def live_gate(config, start, home, *, action, state=None, kata=None):
    """Check the original helper for writes. Only wake delivery needs an idle turn."""
    state = state or desktop.state_path()
    try:
        project = config["HELPER_KATA_PROJECT"]
        target = desktop.read_state(state / "kata-target.json")["target"]
        if (action not in ("wake", "assign", "report") or not valid_target(target) or start.get("target") != target
                or not start.get("project_uid") or start.get("project") != project
                or config.get("HELPER_KATA_PROJECT_UID") != start["project_uid"]
                or config.get("HELPER_KATA_KENN") != "1" or config.get("HELPER_KATA_RUNTIME") != "lantern"
                or start.get("kata") != desktop.kata_settings(config)
                or home.get("instance") != desktop.instance_id(state, Path(home["config"]).resolve())):
            return False, "Check the project and restart the Lantern chat"
        if action == "assign":
            # A project may have been replaced under the same name since chat start.
            kata = runtime.Kata.local(project, 5, start["project_uid"])
            runtime.require_wake_authority(kata.wake_authority(), start["project_uid"])
        kata = kata or runtime.Kata(project, 5)
        block = runtime.idle(state, start, kata, require_idle=action == "wake")
        return not block, block
    except PROBE_ERRORS:
        return False, "Cannot verify the current Lantern chat"


def delivery(config, state, now, approved):
    def blocked(condition, detail, action):
        return "configured", make_row("chat", True, condition, detail, action, checked_at=now)

    project, uid = config["HELPER_KATA_PROJECT"], config["HELPER_KATA_PROJECT_UID"]
    kata = runtime.Kata(project, 5)
    kata.project_uid = uid
    try:
        start = desktop.read_state(state / "chat-start.json")
        home = desktop.read_state(state / "home.json")
        target = desktop.read_state(state / "kata-target.json").get("target")
        if (not valid_target(target) or start.get("target") != target
                or start.get("project_uid") != uid or start.get("project") != project
                or start.get("kata") != desktop.kata_settings(config)
                or home.get("instance") != desktop.instance_id(state)
                or Path(home["config"]).resolve() != desktop.config_dir().resolve()):
            return blocked("stale", "No matching Kenn chat", "Start a fresh Lantern chat")
        if not kata_doctor.watcher_running(kata, state):
            return blocked("missing", "Field Status is not running", "Reopen Lantern")
        if runtime.idle(state, start, kata):
            return blocked("unknown", "No verified idle chat", "Check the original chat and wait for idle")
    except PROBE_ERRORS:
        return blocked("unknown", "Chat identity unavailable", "Check Herdr Desktop")
    if not approved:
        return blocked("unconfigured", "Idle chat without an active monitor",
                       "Check the Lantern monitor for this chat")
    try:
        if runtime.has_proven_wake(state, start, kata, approved):
            return "proven", make_row("chat", True, "ready", "Matching chat and successful wake report", "", checked_at=now)
    except PROBE_ERRORS:
        pass
    return "ready", make_row("chat", True, "ready", "Matching idle chat and Field Status",
                             "Verify a scheduled wake before relying on delivery", checked_at=now)


def core(config, state, project, now):
    saved = config.get("HELPER_KATA_PROJECT")
    project = project or saved
    if not project:
        raise RuntimeError("Use --project NAME before enrollment")
    uid = config.get("HELPER_KATA_PROJECT_UID") if saved == project else None
    enrolled = bool(uid and config.get("HELPER_KATA_KENN") == "1" and config.get("HELPER_KATA_RUNTIME") == "lantern")
    rows, approved = prerequisites(project, uid, state, now)
    can_enable = all(row["state"] == "ready" for row in rows)
    phase = "configured" if enrolled or can_enable else "off"
    if enrolled and can_enable:
        phase, chat = delivery(config, state, now, approved)
    else:
        chat = make_row("chat", False, "unconfigured", "Delivery not checked",
                        "Check prerequisites, enable Kenn and start a fresh chat", checked_at=now)
    rows.append(chat)
    # Enrollment identifies a Kata project, not the repository selected for a future assignment.
    rows.append(make_row("hooks", False, "unknown", "Repository review coverage unverified",
                         "Check the assigned repository and hook destination before dispatch", checked_at=now))
    rows.append(make_row("checkout", False, "unknown", "No checkout verified by enrollment",
                         "Verify the repository, generation and HEAD at handoff", checked_at=now))
    return dict(phase=phase, can_enable=can_enable, rows=rows)


def diagnose(config, state, *, project=None, now=None, optional=None):
    from kenn_services import check_optional

    now = now or datetime.now(timezone.utc)
    report = core(config, state, project, now)
    # Enrollment has no build revision or run IDs. Only a specific assignment
    # can require a benchmark report, so this command probes health alone.
    report["rows"].extend(check_optional(config, project_policy={}, now=now, adapters=optional))
    return report


def status(config, state, current):
    if not current or not config.get("HELPER_KATA_PROJECT_UID"):
        return "configured"
    return core(config, state, None, datetime.now(timezone.utc))["phase"]


def command(conf, state, args):
    usage = "Usage: lantern-app kata doctor --kenn [--project NAME] [--json]"
    seen = set()
    project = None
    while args:
        option, *args = args
        if option not in ("--project", "--kenn", "--json") or option in seen:
            raise RuntimeError(usage)
        seen.add(option)
        if option == "--project":
            if not args:
                raise RuntimeError(usage)
            project, *args = args
            if not project.strip() or project.startswith("-") or not project.isprintable():
                raise RuntimeError(usage)
    try:
        config = runtime.read_settings(conf)
        desktop.validate_record_mode(config)
    except PROBE_ERRORS:
        raise RuntimeError("Check the saved Lantern settings before running Kenn diagnostics") from None
    if not project and config.get("HELPER_KATA_KENN") != "1":
        raise RuntimeError(usage)
    report = diagnose(config, state, project=project)
    if "--json" in seen:
        print(json.dumps(report, allow_nan=False))
        return
    desktop.kata_print("Kenn: " + report["phase"] + (" · can enable" if report["can_enable"] else " · cannot enable"))
    for row in report["rows"]:
        role = "required" if row["required"] else "optional"
        parts = [row["id"] + " (" + role + ")", row["state"], row["detail"], row["next_action"]]
        desktop.kata_print(" · ".join(part for part in parts if part))
