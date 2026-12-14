"""Desktop monitor delivery. Only a fresh Kata observation admits a wake."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import desktop
import field_status as field

WAIT = 15 * 60
NOTES = {"succeeded": ("Checked outstanding work", "Waiting for the user", "All work verified"),
         "failed": ("Pass could not finish", "Unable to verify progress")}
IDENTITY = ("job_uid", "definition_event_uid", "occurrence_key", "actor", "executor_label", "teammate")


def bind(state: Path, project: str) -> str:
    # Identical state and config paths on two machines still need distinct executors.
    path = state / "kata-target.json"
    if not path.exists():
        field.write_json(path, {"target": "lantern-" + secrets.token_hex(16)})
    target = field.read_json(path, {})["target"]
    start = field.read_json(state / "chat-start.json", {})
    address = start.get("terminal")
    if not address or "/" in address or address.startswith("-"):
        raise RuntimeError("The Lantern monitor needs a local HC_TERMINAL_ID")
    terminal = json.loads(desktop.run([desktop.HC, "get", "--json", address]))
    if terminal["address"] != address or terminal["state"] != "live" or not terminal["created_ms"]:
        raise RuntimeError("Cannot identify the Lantern chat")
    start.update(project=project, target=target, created_ms=terminal["created_ms"])
    field.write_json(state / "chat-start.json", start)
    return target


def home_settings(state: Path) -> dict:
    config = field.read_json(state / "home.json", {}).get("config")
    if not isinstance(config, str) or not config.strip():
        return {}
    return desktop.read_config(Path(config) / "helper.conf")


def task_project(state: Path, task: dict) -> str:
    try:
        bound = field.read_json(state / "chat-start.json", {}).get("project")
        if not bound and not task.get("project"):
            return ""
        settings = home_settings(state)
        if not settings:
            raise ValueError("Missing Kata configuration")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        raise ValueError("Cannot read Kata settings for this task") from None
    mode = settings.get("HELPER_KATA_RUNTIME")
    if not mode:
        return ""
    project = settings.get("HELPER_KATA_PROJECT", "")
    if mode != "lantern" or not project.strip() or bound != project:
        raise ValueError("Check the Kata project and restart the Lantern chat")
    return project


def closed_done(project: str, task: dict, last_close: str | None = None) -> datetime:
    ref = task["id"]
    if (task.get("project") != project or not task.get("registered_at")
            or not re.fullmatch("[a-z0-9]{4,}", ref)):
        raise ValueError("Register the Kata ref as the task ID; Complete not recorded")
    try:
        issue = Kata(project, 10).request("show", ref)["issue"]
        if not isinstance(issue, dict):
            raise ValueError()
        closed = field.parse_schedule_time(issue["closed_at"])
        fresh = closed > field.parse_schedule_time(task["registered_at"])
        if last_close is not None:
            fresh = fresh and closed > field.parse_schedule_time(last_close)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise ValueError("Kata did not answer; Complete not recorded") from None
    if (not fresh or issue.get("short_id") != ref or issue.get("status") != "closed"
            or issue.get("closed_reason") != "done" or not isinstance(issue.get("labels"), list)
            or "lantern-task" not in issue["labels"]):
        raise ValueError(f"Kata has no new done close for {ref}; Complete not recorded")
    return closed


class Conflict(ValueError):
    pass


class Kata:
    def __init__(self, project, timeout):
        self.project = project
        self.expired = None
        self.deadline = time.monotonic() + timeout

    def remaining(self):
        seconds = self.deadline - time.monotonic()
        if seconds <= 0:
            raise ValueError("Kata deadline expired")
        return seconds

    def __call__(self, *args, body=None):
        return self.request("cron", *args, body=body)

    def request(self, *args, body=None):
        argv = ["kata", "--project=" + self.project, *args, "--json"]
        options = {"stdin": subprocess.DEVNULL} if body is None else {"input": json.dumps(body).encode()}
        result = subprocess.run(desktop.native_command(argv), capture_output=True, timeout=self.remaining(), **options)
        if result.returncode:
            if body and result.stderr and json.loads(result.stderr).get("error", {}).get("code") == "cron_conflict":
                raise Conflict("Run already recorded or settled")
            raise ValueError("Kata request failed")
        return json.loads(result.stdout)

    def catalog(self):
        data = self("job", "list")
        if not isinstance(data["jobs"], list):
            raise ValueError("Invalid Kata catalog")
        active = []
        for job in data["jobs"]:
            definition = job["definition"]
            if type(definition["version"]) is not int or definition["version"] != 1:
                raise ValueError("Unknown Kata definition")
            if definition["enabled"] is False or job.get("deleted_at"):
                continue
            if definition["enabled"] is not True or not job["uid"]:
                raise ValueError("Invalid Kata job")
            active.append(job)
        data["jobs"] = active
        return data

    def authority(self):
        data = self("capabilities")
        policy = data.get("execution")
        if (type(data.get("kata_api_version")) is not int or data["kata_api_version"] != 1
                or policy != {"replica": False, "mode": "all", "source": "local"}
                or policy["replica"] is not False or "member_actor" in data
                or not isinstance(data.get("event_features"), list) or "cron_v1" not in data["event_features"]
                or not isinstance(data.get("project_uid"), str) or not data["project_uid"].strip()
                or "project_pause" not in data):
            raise ValueError("Unsupported Kata authority")
        return data["project_uid"], data["project_pause"] is not None

    def finish(self, run, status, message):
        body = {key: run.get(key) for key in IDENTITY}
        body.update(status=status, summary={"version": 1, "message": message},
                    expected_revision=run["revision"], started_at=run["started_at"], ended_at=stamp())
        reply = self("run", "observe", run["uid"], "--json-input", "-", body=body)
        if reply["run"]["status"] != status or reply["run"]["uid"] != run["uid"]:
            raise ValueError("Kata did not settle this run")


def stamp():
    return datetime.fromtimestamp(time.time(), timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def run_uid(project_uid, target, key):
    # Recreating the one monitor during a minute must not buy another wake.
    minute = int(key.removeprefix("minute:"))
    digest = hashlib.sha256("\0".join(("lantern-monitor", project_uid, target, key)).encode()).digest()
    value = (minute * 60000 << 80) | int.from_bytes(digest[:10], "big")
    return "".join("0123456789ABCDEFGHJKMNPQRSTVWXYZ"[(value >> i) & 31] for i in range(125, -1, -5))


def ours(run, target, project_uid):
    return (run.get("actor") == "lantern" and run.get("executor_label") == target
            and run["status"] == "running" and run.get("teammate") is None
            and run["uid"] == run_uid(project_uid, target, run["occurrence_key"]))


def report(state, args):
    if (len(args) != 3 or not re.fullmatch("[0-7][0-9A-HJKMNP-TV-Z]{25}", args[0])
            or args[2] not in NOTES.get(args[1], ())):
        raise RuntimeError("Expected kata-report RUN succeeded|failed and an approved monitor note")
    uid, status, message = args
    start = field.read_json(state / "chat-start.json", {})
    config = desktop.read_config(desktop.config_dir() / "helper.conf")
    if (config.get("HELPER_KATA_RUNTIME") != "lantern" or start.get("project") != config.get("HELPER_KATA_PROJECT")
            or not start.get("terminal") or start["terminal"] != os.environ.get("HC_TERMINAL_ID")):
        raise RuntimeError("This chat has no active Lantern monitor")
    kata = Kata(start["project"], 15)
    project_uid, _ = kata.authority()
    run = kata("run", "show", uid)["run"]
    if run["uid"] != uid or run["revision"] != 1 or not ours(run, start["target"], project_uid):
        raise RuntimeError("Not an outstanding wake for this Lantern")
    kata.finish(run, status, message)


def monitor_job(data, target, legacy):
    if data["project_pause"] is not None:
        return None, "project paused"
    matches = []
    for job in data["jobs"]:
        definition = job["definition"]
        options = definition.get("options", {})
        if options.get("adapter") == "herdr-kata" and options.get("persistent_agent") in (target, legacy):
            return None, "herdr-kata is delivering"
        if options.get("adapter") == "lantern" and options.get("executor") == target:
            matches.append(job)
    if len(matches) != 1:
        return None, "more than one Lantern job" if matches else ""
    job = matches[0]
    definition = job["definition"]
    trigger, action = definition["trigger"], definition["action"]
    if (definition["kind"] != "job" or trigger["kind"] != "cron" or trigger["cron"] != "* * * * *"
            or definition["overlap"] != "forbid" or definition["catchup"] != "skip"
            or action.get("kind") != "execute" or set(action) != {"kind", "prompt"}
            or not isinstance(action["prompt"], str) or not action["prompt"].strip()
            or not job["definition_event_uid"]):
        return None, "unsupported monitor"
    return job, ""


def runs(kata, statuses):
    cursor = []
    for _ in range(10):
        page = kata("run", "list", "--status=" + statuses, "--limit=100", *cursor)
        if not isinstance(page["runs"], list):
            raise ValueError("Invalid run list")
        yield from page["runs"]
        if not page.get("next_before_uid"):
            return
        cursor = ["--before-uid=" + page["next_before_uid"]]
    if statuses == "running":
        raise ValueError("Incomplete run list")


def alerts(kata, target):
    # A paused or deleted job can still have an unanswered wake. A later success clears it.
    if kata.expired:
        return [f"Lantern monitor: wake at {field.schedule_time(kata.expired)} got no report"]
    for run in runs(kata, "failed,succeeded"):
        if run.get("actor") != "lantern" or run.get("executor_label") != target:
            continue
        if run["status"] == "succeeded":
            break
        summary = run.get("summary") or {}
        if (type(summary.get("version")) is int and summary["version"] == 1
                and summary.get("message") == "reason: no_result"):
            if time.time() - field.parse_schedule_time(run["ended_at"]).timestamp() < 3600:
                return [f"Lantern monitor: wake at {field.schedule_time(run['created_at'])} got no report"]
            break
    return []


def sweep(kata, target, project_uid):
    waiting = False
    for run in list(runs(kata, "running")):
        if ours(run, target, project_uid):
            began = field.parse_schedule_time(run["started_at"])
            if time.time() - began.timestamp() < WAIT:
                waiting = True
            else:
                try:
                    kata.finish(run, "failed", "reason: no_result")
                    kata.expired = run["created_at"]
                except Conflict:
                    # The chat may have won the revision race.
                    if kata("run", "show", run["uid"])["run"]["status"] == "running":
                        raise
    return waiting


def idle(state, start, kata):
    home = field.read_json(state / "home.json", {})
    address = start.get("terminal")
    if (not address or home.get("terminal") != address or "/" in address or address.startswith("-")
            or not home.get("instance")
            or field.read_json(state / "chat-start.json", {}) != start):
        return "restart the Lantern chat"
    terminal = json.loads(desktop.run([desktop.HC, "get", "--json", address], timeout=kata.remaining()))
    labels = terminal["labels"]
    if "herdr-kata.agent" in labels:
        return "herdr-kata is delivering"
    if (terminal["address"] != address or terminal["created_ms"] != start["created_ms"]
            or terminal["state"] != "live"
            or labels.get("lantern.desktop") != "home" or labels.get("lantern.instance") != home["instance"]):
        return "home not idle"
    if terminal.get("reported") is not True:
        return "helper must report idle (no status)"
    reported = terminal["status"]["state"]
    if reported == "done":
        return "helper must report idle (reports done)"
    return "" if reported == "idle" else "home not idle"


def admit(kata, project_uid, job, target, minute):
    key = f"minute:{minute}"
    uid = run_uid(project_uid, target, key)
    body = dict(job_uid=job["uid"], definition_event_uid=job["definition_event_uid"], occurrence_key=key,
                actor="lantern", executor_label=target, teammate=None, status="running",
                summary={"version": 1}, started_at=stamp(), expected_revision=0)
    try:
        result = kata("run", "observe", uid, "--json-input", "-", body=body)
    except Conflict:
        return None
    if result["replayed"] is not False:
        return None
    event, = result["events"]
    expected = {key: body[key] for key in IDENTITY}
    expected.update(uid=uid, status="running", revision=1)
    if event["type"] != "cron.run.observed" or event["project_uid"] != project_uid:
        raise ValueError("Wrong Kata event")
    for record in (result["run"], json.loads(event["payload"])):
        if type(record["revision"]) is not int or any(record.get(k) != v for k, v in expected.items()):
            raise ValueError("Wrong Kata observation")
    return result["run"]


def tick(kata, state, data, target, due):
    project_uid, paused = kata.authority()
    waiting = sweep(kata, target, project_uid)
    if paused:
        return "project paused"
    legacy = "lantern-" + field.read_json(state / "home.json", {})["instance"][:16]
    job, block = monitor_job(data, target, legacy)
    if not job or waiting:
        return block or ("waiting for report" if waiting else "")
    start = field.read_json(state / "chat-start.json", {})
    if start.get("target") != target or start.get("project") != kata.project:
        return "restart the Lantern chat"
    if not due:
        return ""
    block = idle(state, start, kata)
    if block or int(time.time() // 60) != due:
        return block
    run = admit(kata, project_uid, job, target, due)
    if not run:
        return ""

    def not_delivered():
        # The recheck may have spent the entire poll budget.
        Kata(kata.project, 3).finish(run, "failed", "reason: not_delivered")

    # Kata accepts observations even after a pause or a definition change.
    try:
        config = desktop.read_config(Path(field.read_json(state / "home.json", {})["config"]) / "helper.conf")
        data.update(kata.catalog())
        fresh, block = monitor_job(data, target, legacy)
        if (kata.authority() != (project_uid, False) or fresh != job
                or config.get("HELPER_KATA_PROJECT") != kata.project or config.get("HELPER_KATA_RUNTIME") != "lantern"):
            block = block or "schedule changed"
        block = block or idle(state, start, kata)
        line = f"Lantern monitor wake {run['uid']}. Read $LANTERN_MONITOR_PROMPT (kata-runtime.md) for this pass."
        argv = desktop.native_command([desktop.HC, "send", "--json", "--if", "idle", start["terminal"], line])
        timeout = kata.remaining()
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        not_delivered()
        raise
    if block or int(time.time() // 60) != due:
        not_delivered()
        return block
    result = subprocess.run(argv, capture_output=True, timeout=timeout)
    if result.returncode:
        if json.loads(result.stderr)["error"]["kind"] not in ("status_mismatch", "blocked", "not_found", "finished"):
            raise ValueError("Uncertain wake")
        not_delivered()
        return "not delivered"
    return ""
