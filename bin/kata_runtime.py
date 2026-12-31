"""Desktop monitor delivery. Only a fresh Kata observation admits a wake."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from codecs import BOM_UTF8
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import desktop
import field_status as field

ULID = r"[0-7][0-9A-HJKMNP-TV-Z]{25}"
WAIT = 15 * 60
NOTES = {"succeeded": ("Checked outstanding work", "Waiting for the user", "All work verified", "Schedule completed"),
         "failed": ("Pass could not finish", "Unable to verify progress", "Schedule failed")}
IDENTITY = ("job_uid", "definition_event_uid", "occurrence_key", "actor", "executor_label", "teammate")


def windows_tool(name):
    # CreateProcess and older shutil.which search the working directory before PATH.
    if name == "hc":
        name = os.environ.get("LANTERN_HC_BIN", name)
    filename = name if name.lower().endswith(".exe") else name + ".exe"
    if Path(filename).is_absolute():
        if Path(filename).is_file():
            return filename
    elif Path(filename).name == filename:
        for folder in os.environ.get("PATH", "").split(os.pathsep):
            path = Path(folder.strip('"')) / filename
            if path.is_absolute() and path.is_file():
                return str(path)
    raise FileNotFoundError(f"Install {filename} on PATH")


def executable(name="kata"):
    if os.name == "nt":
        return windows_tool(name)
    return desktop.HC if name == "hc" else name


def read_settings(path, *, inherit_project=False):
    return desktop.read_config(path, inherit_project=inherit_project, shell=executable("sh"))


def installed():
    try:
        return bool(shutil.which(executable()))
    except FileNotFoundError:
        return False


def bind(state: Path, project: str, expected_uid=None) -> dict:
    project_uid = Kata.local(project, 5).resolve_project()
    if expected_uid and expected_uid != project_uid:
        raise RuntimeError("Kata project changed. Verify it and run lantern-app kata on again.")
    # Identical state and config paths on two machines still need distinct executors.
    path = state / "kata-target.json"
    if not path.exists():
        field.write_json(path, {"target": "lantern-" + secrets.token_hex(16)})
    target = field.read_json(path, {})["target"]
    address = os.environ.get("HC_TERMINAL_ID")
    if not address or "/" in address or address.startswith("-"):
        raise RuntimeError("The Lantern monitor needs a local HC_TERMINAL_ID")
    terminal = json.loads(desktop.run([executable("hc"), "get", "--json", address]))
    if terminal["address"] != address or terminal["state"] != "live" or not terminal["created_ms"]:
        raise RuntimeError("Cannot identify the Lantern chat")
    return dict(project=project, project_uid=project_uid, target=target, created_ms=terminal["created_ms"])


def configured(path, *, tracked=False):
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return False
    keys = (b"HELPER_KATA_PROJECT", b"HELPER_KATA_RUNTIME")
    values = {}
    for line in content.removeprefix(BOM_UTF8).split(b"\n"):
        key, _, value = line.rstrip(b"\r").partition(b"=")
        if key in keys:
            if len(value) >= 2 and value[:1] in (b'"', b"'") and value[:1] == value[-1:]:
                value = value[1:-1]
            values[key] = value.strip() if key == b"HELPER_KATA_PROJECT" else value
    # A tracked chat needs a parse error if a broken file lost all its Kata keys.
    return any(values.values()) or (tracked and not values)


def home_config_dir(home: dict) -> Path | None:
    config = home.get("config")
    return Path(config) if isinstance(config, str) and config.strip() else None


def home_settings(state: Path, *, check_opt_in=False, tracked=False) -> dict:
    directory = home_config_dir(field.read_json(state / "home.json", {}))
    if directory is None:
        return {}
    path = directory / "helper.conf"
    if check_opt_in and not configured(path, tracked=tracked):
        return {}
    return read_settings(path)


def project_binding(state, config):
    uid = config.get("HELPER_KATA_PROJECT_UID")
    if not uid and config.get("HELPER_KATA_RUNTIME") == "lantern":
        start = desktop.read_state(state / "chat-start.json")
        if start.get("project") == config.get("HELPER_KATA_PROJECT"):
            uid = start.get("project_uid")
    return uid or ""


def task_project(state: Path, binary: str, task: dict) -> str:
    if not task.get("project") and not desktop.reads(binary):
        return ""
    try:
        start = desktop.read_state(state / "chat-start.json")
        bound = start.get("project")
        # The chat's environment can establish opt-in for an older home,
        # but record mode still requires a saved home binding.
        directory = home_config_dir(desktop.read_state(state / "home.json"))
        path = (directory or desktop.config_dir()) / "helper.conf"
        if not configured(path, tracked=bool(bound or task.get("project"))):
            return ""
        settings = read_settings(path)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        raise ValueError("Cannot read Kata settings for this task") from None
    mode = settings.get("HELPER_KATA_RUNTIME")
    if not mode:
        return ""
    project = settings.get("HELPER_KATA_PROJECT", "")
    uid = start.get("project_uid")
    if (directory is None or mode != "lantern" or not uid or not project.strip() or bound != project
            or (settings.get("HELPER_KATA_PROJECT_UID") or uid) != uid or task.get("project_uid", uid) != uid):
        raise ValueError("Check the Kata project and restart the Lantern chat")
    return project


def tracked_issue(kata, ref, expected_project):
    uid = kata.resolve_project()
    if not expected_project or uid != expected_project:
        raise ValueError("Kata project changed. Restart the Lantern chat.")
    kata.project_uid = uid
    reply = kata.read("show", ref)
    issue = reply["issue"]
    if (not isinstance(issue, dict) or issue.get("short_id") != ref
            or not isinstance(issue.get("uid"), str) or not issue["uid"].strip()
            or issue.get("project_uid", uid) != uid):
        raise ValueError("Kata issue identity changed")
    return reply


def holds_claim(kata, issue):
    # The status read can already reflect a handoff since show. A spoke's
    # timed claim uses the hub's actor, which may differ from the local one.
    status = kata.read("status", issue["short_id"])
    actor = status.get("timed_claim_actor") or status["actor"]
    return (status["project"] == kata.project and status["issue"] == issue["short_id"]
            and status.get("issue_uid", issue["uid"]) == issue["uid"]
            and status["issue_status"] == issue["status"] == "open" and (
                status["hold"] == "assigned" or (status["hold"] == "active" and status.get("holder") == actor))
            and isinstance(actor, str) and bool(actor.strip()) and status.get("owner") == issue.get("owner") == actor
            and type(status["revision"]) is int and type(issue["revision"]) is int
            and status["revision"] == issue["revision"]
            and status.get("assignment_expires_on") == issue.get("assignment_expires_on") and claim_live(issue))


def claim_live(issue):
    # Kata keeps the owner on an expired claim until its cleanup runs.
    expires = issue.get("assignment_expires_on")
    return bool(expires) and field.parse_schedule_time(expires).timestamp() > time.time()


def claim_owner(issue):
    if issue.get("assignment_expires_on") and not claim_live(issue):
        return ""
    return issue.get("owner")


def register(state, task, *, expected=None):
    ref = task["id"]
    if not re.fullmatch("[a-z0-9]{4,}", ref):
        raise ValueError("Claim a Kata issue and register its ref. A local work key cannot start work.")
    project_uid = task.get("project_uid") or field.read_json(state / "chat-start.json", {}).get("project_uid")
    try:
        # The final read runs under the Field Status lock, whose other callers wait at most five seconds.
        kata = Kata.local(task["project"], 2 if expected is not None else 10)
        issue = tracked_issue(kata, ref, project_uid)["issue"]
        # Kata binds a claim to an actor, so this cannot tell two chats with the same actor apart.
        held = holds_claim(kata, issue)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise ValueError("Cannot verify Kata issue. Do not start work.") from None
    if not held or not isinstance(issue.get("labels"), list) or "lantern-task" not in issue["labels"]:
        raise ValueError(f"{ref} needs to be open, labeled lantern-task and under your live timed claim. Do not start work.")
    if "lantern-parent" in issue["labels"]:
        raise ValueError("Register a child assignment, not its parent.")
    claim = (project_uid, issue["uid"], issue["owner"], issue["revision"], issue["assignment_expires_on"])
    if expected is not None and claim != expected:
        raise ValueError("Kata claim changed before registration. Do not start work.")
    task.update(project_uid=project_uid, issue_uid=issue["uid"])
    return claim


def require_close_proof(entries: object, proof: str) -> None:
    fields = {"commit": "sha", "pr": "url", "test": "command"}
    kind, _, value = proof.partition(":")
    comparable = False
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict):
            continue
        evidence_type = entry.get("type")
        if not isinstance(evidence_type, str) or evidence_type not in fields:
            continue
        stored = entry.get(fields[evidence_type])
        if not isinstance(stored, str) or not stored.strip():
            continue
        comparable = True
        if evidence_type == kind and stored == value:
            return
    if comparable:
        raise ValueError("Kata proof differs; Complete not recorded")
    raise ValueError("Kata has no comparable proof; Complete not recorded")


def closed_done(project: str, task: dict, proof: str, last_close: str | None = None) -> datetime:
    ref = task["id"]
    if (task.get("project") != project or not task.get("registered_at")
            or not re.fullmatch("[a-z0-9]{4,}", ref)):
        raise ValueError("Register the Kata ref as the task ID; Complete not recorded")
    try:
        reply = tracked_issue(Kata.local(project, 10), ref, task["project_uid"])
        issue = reply["issue"]
        if issue["uid"] != task["issue_uid"]:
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
    require_close_proof(reply.get("close_evidence"), proof)
    return closed


class Conflict(ValueError):
    pass


class DeadlineExpired(ValueError):
    pass


class RequestFailed(ValueError):
    def __init__(self, result):
        super().__init__("Kata request failed")
        try:
            error = json.loads(result.stderr)["error"]
            self.code = error.get("code") or error.get("kind")
            if self.code == "usage" and error.get("message") == "unknown flag: --sort":
                self.code = "unknown_sort_flag"
        except (ValueError, TypeError, KeyError, AttributeError):
            self.code = None
        self.exit_code = result.returncode


def valid_last_run(run, uid):
    if (not isinstance(run, dict) or run.get("job_uid") != uid
            or not isinstance(run.get("uid"), str) or not run["uid"].strip()
            or not isinstance(run.get("status"), str) or not field.kata_text(run["status"])):
        return False
    summary = run.get("summary", {})
    if not isinstance(summary, dict) or not isinstance(summary.get("message", ""), str):
        return False
    try:
        field.parse_schedule_time(run.get("created_at")).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return False
    return True


def native_job(job):
    definition = job["definition"]
    return ((definition.get("action") or {}).get("kind") == "notify"
            and not (definition.get("options") or {}).get("adapter")
            and ((definition.get("issue") or {}).get("kind") == "per-run" or "delivery" in job))


class Kata:
    def __init__(self, project, timeout):
        self.project = project
        self.project_uid = None
        self.expired = None
        self.native_jobs = set()
        self.deadline = time.monotonic() + timeout

    @classmethod
    def local(cls, project, timeout, expected_uid=None):
        kata = cls(None, timeout)
        health = kata.read("health")
        selected = health.get("selected")
        if (health.get("ok") is not True or not isinstance(selected, dict)
                or selected.get("state") != "ready" or selected.get("kind") not in ("local", "local_profile")):
            raise ValueError("Select a ready local Kata daemon before using Kata record mode")
        kata.project = project
        if expected_uid:
            kata.project_uid = kata.resolve_project()
            if kata.project_uid != expected_uid:
                raise ValueError("Kata project changed. Verify it and run lantern-app kata on again.")
        return kata

    def resolve_project(self):
        record = Kata(None, self.remaining()).read("projects", "show", operand=self.project).get("project")
        if (not isinstance(record, dict) or record.get("active") is not True or record.get("name") != self.project
                or not isinstance(record.get("uid"), str) or not record["uid"].strip()):
            raise ValueError("Select an active local Kata project by name")
        return record["uid"]

    def remaining(self):
        seconds = self.deadline - time.monotonic()
        if seconds <= 0:
            raise DeadlineExpired("Kata deadline expired")
        return seconds

    def __call__(self, *args, body=None):
        return self.read("cron", *args, body=body)

    def read(self, *args, operand=None, body=None):
        data = self.request(*args, operand=operand, body=body)
        version = data.get("kata_api_version") if isinstance(data, dict) else None
        if type(version) is not int or version != 1:
            raise ValueError("Unsupported Kata reply")
        self.check_project(data)
        return data

    def check_project(self, record):
        if self.project_uid and record.get("project_uid", self.project_uid) != self.project_uid:
            raise ValueError("Kata project changed during read")

    def request(self, *args, body=None, operand=None):
        scope = [] if self.project is None else ["--project=" + self.project]
        argv = [executable(), *scope, *args, "--json"]
        if operand is not None:
            argv.extend(["--", operand])
        options = {"stdin": subprocess.DEVNULL} if body is None else {"input": json.dumps(body).encode()}
        result = subprocess.run(desktop.native_command(argv), capture_output=True, timeout=self.remaining(), **options)
        if result.returncode:
            failure = RequestFailed(result)
            if body and failure.code == "cron_conflict":
                raise Conflict("Run already recorded or settled")
            raise failure
        return json.loads(result.stdout)

    def catalog(self):
        data = self("job", "list")
        if not isinstance(data["jobs"], list):
            raise ValueError("Invalid Kata catalog")
        active = []
        self.native_jobs.clear()
        for job in data["jobs"]:
            definition = job["definition"]
            if type(definition["version"]) is not int or definition["version"] != 1:
                raise ValueError("Unknown Kata definition")
            # Run scans also cover disabled jobs. A matching executor label
            # and run identity do not give Lantern ownership of a native job.
            if native_job(job):
                self.native_jobs.add(job["uid"])
            if definition["enabled"] is False or job.get("deleted_at"):
                continue
            if definition["enabled"] is not True or not job["uid"]:
                raise ValueError("Invalid Kata job")
            active.append(job)
        data["jobs"] = active
        # In Kata's map a missing job has never run. Keep that as an explicit
        # None so only unavailable or invalid entries need a separate read.
        latest = data.get("last_runs")
        data["last_runs"] = {}
        if isinstance(latest, dict):
            for job in active:
                uid = job["uid"]
                if uid not in latest or valid_last_run(latest[uid], uid):
                    data["last_runs"][uid] = latest.get(uid)
        return data

    def latest(self, data, uid):
        latest = data["last_runs"]
        if uid not in latest:
            runs = self("run", "list", "--job-uid=" + uid, "--limit=1")["runs"]
            if not isinstance(runs, list) or (runs and runs[0]["job_uid"] != uid):
                raise ValueError("Invalid Kata run list")
            latest[uid] = runs[0] if runs else None
        return latest[uid]

    def authority(self):
        return self.parse_authority(self("capabilities"))

    @staticmethod
    def parse_authority(data):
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
        return reply["run"]


def work_metadata(issue):
    # Recovery can offer unflagged work, but malformed flags need a manual check.
    meta = issue.get("metadata")
    if meta is None:
        return {}, ""
    if not isinstance(meta, dict):
        return {}, None
    signal = meta.get("work.attention", "")
    return meta, signal if isinstance(signal, str) else None


def remaining_work(meta, limit=90, fallback=""):
    parts = [field.kata_text(meta.get("work.attention_msg"), limit) or fallback]
    steps = meta.get("checklist")
    if isinstance(steps, list) and steps and all(isinstance(step, dict) for step in steps):
        left = [step for step in steps if step.get("done") is not True]
        parts.append(f"{len(steps) - len(left)}/{len(steps)} steps"
                     + (", next " + field.kata_text(left[0].get("text"), limit) if left else ""))
    return " · ".join(filter(None, parts))


def blocked_text(issue):
    refs = [field.kata_text(link.get("qualified_id") or link.get("short_id")) for link in issue.get("blocked_by") or ()
            if isinstance(link, dict) and link.get("status") == "open"]
    if len(refs) > 1:
        return f"blocked (open links: {', '.join(refs)})"
    return "blocked by " + refs[0] if refs else "blocked"


def child_progress(issue):
    children = issue.get("child_counts")
    if not children:
        return ""
    size, remaining = children["total"], children["open"]
    if type(size) is not int or type(remaining) is not int or not 0 <= remaining <= size:
        raise ValueError("Invalid Kata child counts")
    return f"{size - remaining}/{size}" if size else ""


def issues_by_uid(data, kata):
    issues = data.get("issues")
    if not isinstance(issues, list):
        raise ValueError("Missing Kata issue list")
    result = {}
    for issue in issues:
        if (not isinstance(issue, dict) or not all(isinstance(issue.get(k), str) for k in ("uid", "short_id", "title"))
                or not issue["uid"].strip() or issue["uid"] in result):
            raise ValueError("Invalid or duplicate Kata issue")
        kata.check_project(issue)
        result[issue["uid"]] = issue
    return result


READY_LIMIT = 16


def ready_issues(kata):
    try:
        page = kata.read("ready", "--sort", "priority", "--limit", str(READY_LIMIT))
        limit = READY_LIMIT
    except RequestFailed as exc:
        if exc.code not in ("daemon_api_too_old", "unknown_sort_flag"):
            raise
        # A limit without priority sorting can hide old urgent work.
        page = kata.read("ready")
        limit = None
    return page, issues_by_uid(page, kata), limit


def project_rows(project, timeout, uid=None):
    kata = Kata.local(project, timeout, uid)
    page = kata.read("list", "--status", "open", "--sort", "created", "--limit", "100", "--include-total")
    opened = issues_by_uid(page, kata)
    ready_page, ready, limit = ready_issues(kata)
    ready_total = ready_page.get("total")
    ready_known = type(ready_total) is int and ready_total >= len(ready)
    ready_partial = (ready_page.get("complete") is False or ready_page.get("truncated")
                     or ready_page.get("next_cursor") or (ready_known and ready_total > len(ready))
                     or (not ready_known and limit is not None and len(ready) >= limit))
    ready_count = str(ready_total) if ready_known else str(len(ready)) + ("+" if ready_partial else "")
    total = page.get("total")
    open_partial = (page.get("complete") is False or page.get("truncated") or page.get("next_cursor")
                    or (type(total) is int and total > len(opened)))
    # Old requests can be outside both the recent list and the priority page.
    if open_partial:
        for signal in ("needs-human", "stuck"):
            requests = kata.read("list", "--status", "open", "--meta", "work.attention=" + signal, "--limit", "8")
            opened.update(issues_by_uid(requests, kata))
    uids = opened.keys() | ready.keys()
    minimum = max(len(uids), ready_total if ready_known else 0)
    known = type(total) is int and total >= minimum
    partial = open_partial or minimum > len(uids) or (not known and ready_partial)
    plus = "+" if partial else ""
    count = str(total) if known else f"{minimum}{plus}"
    blocked = attention = 0
    rows = []
    for uid in uids:
        issue = ready.get(uid, {}) | opened.get(uid, {})
        meta, signal = work_metadata(issue)
        needs, stuck, gated = signal == "needs-human", signal == "stuck", issue.get("blocked") is True
        blocked += stuck or gated
        attention += needs
        progress = child_progress(issue)
        blocker = blocked_text(issue) if gated else "blocked" if stuck else ""
        state = " · ".join(filter(None, ("needs you" if needs else "", blocker)))
        parent = "lantern-parent" in (issue.get("labels") or ())
        if not state and not progress and parent:
            state = "check planned assignments"
        if not state and not progress:
            if uid not in ready:
                continue
            state = "ready"
        remains = remaining_work(meta)
        parts = [f"  {field.kata_text(issue['short_id'])}  {field.kata_text(issue['title'])}", progress,
                 "" if remains else state]
        owner = field.kata_text(claim_owner(issue))
        if owner:
            parts.append(owner)
        priority = ready.get(uid, {}).get("priority")
        if type(priority) is not int or priority not in range(5):
            priority = 5
        if needs or stuck:
            group = 0 if needs else 1
        elif gated:
            group = 4
        else:
            group = 2 if parent or progress else 3
        lines = [" · ".join(filter(None, parts))]
        if remains:
            # A long title would push this past the edge of a narrow pane.
            label = "needs you" if needs else state or "remains"
            lines.append(f"        {label}: {remains}")
            if needs and blocker:
                lines.append(f"        {blocker}")
        pr_state = field.kata_text(meta.get("work.pr_state"))
        pr_url = field.kata_text(meta.get("work.pr_url"), None)
        if pr_state or pr_url:
            advice = " · check first" if pr_url and not owner else ""
            lines.append(f"        PR state: {pr_state or 'unknown'}{advice}")
        rows.append((group, priority if group == 3 else 0, uid, lines))
    header = (f"PROJECT {field.kata_text(project)} · {count} open · {ready_count} ready · "
              f"{blocked}{plus} blocked · {attention}{plus} needs you")
    if ready_partial:
        header += " · partial ready list"
    return [header, *(line for row in sorted(rows)[:8] for line in row[-1])]


def recover(conf, state):
    """List open assignments and what each needs next. Reads only."""
    config = read_settings(conf)
    project = config.get("HELPER_KATA_PROJECT", "")
    if config.get("HELPER_KATA_RUNTIME") != "lantern" or not project.strip():
        raise RuntimeError("Recovery needs Kata record mode. Run lantern-app kata on --project NAME.")
    kata = Kata.local(project, 15, project_binding(state, config))
    page = kata.read("list", "--status", "open", "--label", "lantern-task", "--limit", "20", "--include-total")
    issues = issues_by_uid(page, kata)
    panes = {}
    for pane, task in field.acceptance_state(state)["tasks"].items():
        panes.setdefault(task.get("issue_uid"), []).append(pane)
    total = page.get("total")
    partial = (page.get("complete") is False or page.get("truncated") or page.get("next_cursor")
               or (type(total) is int and total > len(issues)))
    rows = [f"{field.kata_text(project)} · {len(issues)} open assignments"
            + (" shown, more in Kata" if partial else "")]
    for uid, issue in issues.items():
        meta, signal = work_metadata(issue)
        progress = child_progress(issue)
        expires, owner = issue.get("assignment_expires_on"), claim_owner(issue)
        claim = "unclaimed"
        if owner:
            claim = f"claimed by {field.kata_text(owner)} " + (
                "until " + field.schedule_time(expires) + " ET" if expires else "without expiry")
        gated = issue.get("blocked") is True
        parent = "lantern-parent" in (issue.get("labels") or ())
        pr_url = field.kata_text(meta.get("work.pr_url"), None)
        retry = (signal == "needs-human" and not gated and not progress and not parent
                 and meta.get("work.attention_msg") == "claim expired without hand-off")
        if owner:
            # Claims carry an actor, not a session (kenn-io/kata#2638), so a matching name proves nothing.
            step = "leave it until the claim is released or expires, even if the name is yours"
        elif signal is None:
            step = "check the assignment in Kata before continuing"
        elif retry:
            step = "check the previous agent has stopped"
        elif signal == "needs-human":
            step = "this needs your decision"
        elif signal == "stuck" or gated:
            step = "clear what blocks it first"
        elif progress:
            step = ("check the open children" if issue["child_counts"]["open"]
                    else "check every planned assignment is linked and closed as done before closing the parent")
        elif parent:
            step = "check the planned assignments and link the missing children"
        else:
            step = ""
        if not owner and pr_url:
            check = "check the PR for finished work"
            if retry:
                step += " and " + check
            elif step:
                step += f". Also {check}"
            else:
                step = check + " before asking Lantern to take it"
        if not owner and retry:
            step += " before asking Lantern to take it again"
        if not step:
            step = "ask Lantern to take it"
        parts = [f"{field.kata_text(issue['short_id'])}  {field.kata_text(issue['title'])}",
                 progress and progress + " children closed", claim, gated and blocked_text(issue),
                 uid in panes and "registered to " + ", ".join(map(field.kata_text, panes[uid]))]
        rows.append(" · ".join(filter(None, parts)))
        label = {"needs-human": "needs you", "stuck": "blocked"}.get(signal, "remains")
        reason = remaining_work(meta, None, fallback="no reason recorded" if label != "remains" else "")
        details = ((label, reason), ("PR", pr_url),
                   ("PR state", field.kata_text(meta.get("work.pr_state"))), ("next", step))
        rows.extend(f"  {name}: {text}" for name, text in details if text)
    return rows


def inbox_rows(project, address, timeout, uid=None):
    if not project or not desktop.valid_inbox(address):
        raise ValueError("Missing project or invalid Kata inbox")
    kata = Kata.local(project, timeout, uid)
    argv = [executable(), "--project=" + project, "inbox", "--for=" + address, "--json"]
    # Kata has no inbox limit. Warnings about skipped requests also invalidate the snapshot.
    limit = 1024 * 1024
    with subprocess.Popen(desktop.native_command(argv), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        timer = threading.Timer(max(0, kata.deadline - time.monotonic()), proc.kill)
        timer.start()
        try:
            output = proc.stdout.read(limit + 1)
            if len(output) > limit:
                proc.kill()
                raise ValueError("Kata inbox too large")
            if proc.wait():
                raise ValueError("Kata inbox unavailable")
        finally:
            timer.cancel()
    data = json.loads(output)
    if (not isinstance(data, dict) or type(data.get("kata_api_version")) is not int or data["kata_api_version"] != 1
            or data.get("recipient") != address or data.get("all_projects") or not isinstance(data.get("requests"), list)):
        raise ValueError("Invalid Kata inbox")
    kata.check_project(data)
    rows = []
    for request in data["requests"]:
        if (not isinstance(request, dict)
                or not all(isinstance(request.get(k), str) for k in ("ref", "title", "from", "message"))
                or not all(isinstance(request.get(k, ""), str) for k in ("teammate", "re", "kind"))
                or not isinstance(request.get("broadcast", False), bool)):
            raise ValueError("Invalid Kata request")
        kata.check_project(request)
        ref, sender, message = (field.kata_text(request[k]) for k in ("ref", "from", "message"))
        if not ref or not sender or not message:
            raise ValueError("Incomplete Kata request")
        if len(rows) < 5:
            rows.append(f"Kata {ref} · {sender} · {message}")
    if len(data["requests"]) > 5:
        rows.append(f"+{len(data['requests']) - 5} more")
    return rows


def stamp():
    return datetime.fromtimestamp(time.time(), timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def run_uid(project_uid, target, key, job_uid):
    # Recreating the one monitor during a minute must not buy another wake.
    monitor = key.startswith("minute:")
    seconds = int(key.split(":")[1]) * (60 if monitor else 1)
    scope = "lantern-monitor" if monitor else job_uid
    digest = hashlib.sha256("\0".join((scope, project_uid, target, key)).encode()).digest()
    value = (seconds * 1000 << 80) | int.from_bytes(digest[:10], "big")
    return "".join("0123456789ABCDEFGHJKMNPQRSTVWXYZ"[(value >> i) & 31] for i in range(125, -1, -5))


def ours(run, target, project_uid, statuses=("running",)):
    actor, executor, teammate = run.get("actor"), run.get("executor_label"), run.get("teammate")
    if (isinstance(actor, str) and actor.strip() and actor != "lantern"
            or isinstance(executor, str) and executor.strip() and executor != target
            or isinstance(teammate, str) and teammate.strip()):
        return False
    # A ULID timestamp holds at most 12 decimal digits of epoch seconds.
    key, job, uid = run.get("occurrence_key"), run.get("job_uid"), run.get("uid")
    if (actor != "lantern" or executor != target or teammate is not None or run.get("status") not in statuses
            or not isinstance(job, str) or not job.strip() or not isinstance(uid, str) or not uid.strip()
            or not isinstance(key, str) or not re.fullmatch(r"(minute|at):[0-9]{1,12}", key)):
        # History is advisory. An ambiguous running row could be the wake we are waiting for.
        if "running" in statuses:
            raise ValueError("Incomplete running wake identity")
        return False
    return uid == run_uid(project_uid, target, key, job)


def chat(state):
    start = field.read_json(state / "chat-start.json", {})
    config = read_settings(desktop.config_dir() / "helper.conf")
    if (config.get("HELPER_KATA_RUNTIME") != "lantern" or start.get("project") != config.get("HELPER_KATA_PROJECT")
            or not start.get("terminal") or start["terminal"] != os.environ.get("HC_TERMINAL_ID")):
        raise RuntimeError("This chat has no active Lantern monitor")
    kata = Kata.local(start["project"], 15)
    project_uid, _ = kata.authority()
    if project_uid != start.get("project_uid") or (config.get("HELPER_KATA_PROJECT_UID") or project_uid) != project_uid:
        raise RuntimeError("Kata project changed. Restart the Lantern chat.")
    return start, kata, project_uid


def report(state, args):
    if (len(args) != 3 or not re.fullmatch(ULID, args[0])
            or args[2] not in NOTES.get(args[1], ())):
        raise RuntimeError("Expected kata-report RUN succeeded|failed and an approved monitor note")
    uid, status, message = args
    start, kata, project_uid = chat(state)
    run = kata("run", "show", uid)["run"]
    if run["uid"] != uid or run["revision"] != 1 or not ours(run, start["target"], project_uid):
        raise RuntimeError("Not an outstanding wake for this Lantern")
    job_uid = run["job_uid"]
    if not isinstance(job_uid, str) or not job_uid or job_uid.startswith("-"):
        raise RuntimeError("Invalid wake job")
    try:
        job = kata("job", "show", job_uid)["job"]
    except RequestFailed as exc:
        # A job can disappear between admission and the chat's report.
        if exc.code != "not_found":
            raise
    else:
        if job["uid"] != job_uid or native_job(job):
            raise RuntimeError("Not a Lantern wake job")
    kata.finish(run, status, message)


class Unsupported(ValueError):
    pass


def check_action(job, target):
    definition = job["definition"]
    if definition.get("options") != {"adapter": "lantern", "executor": target}:
        raise Unsupported("use only adapter and executor options for this Lantern")
    if definition.get("version") != 1 or definition.get("kind") != "job":
        raise Unsupported("expected a job for this Lantern")
    if definition.get("checkout_key") or definition.get("secret_refs"):
        raise Unsupported("cannot resolve checkouts or secrets")
    action = definition["action"]
    if (set(action) != {"kind", "prompt"} or action["kind"] != "execute"
            or not isinstance(action["prompt"], str) or not action["prompt"].strip()):
        raise Unsupported("only prompt actions")
    if definition.get("catchup") != "skip" or definition.get("overlap") != "forbid":
        raise Unsupported("requires catchup skip and overlap forbid")


def supported(job, target):
    check_action(job, target)
    trigger = job["definition"]["trigger"]
    kind = trigger["kind"]
    if kind == "cron":
        match = re.fullmatch(r"([0-9]{1,2}) ([0-9]{1,2}) \* \* (\*|[0-7](?:-[0-7])?(?:,[0-7](?:-[0-7])?)*)",
                             " ".join(trigger["cron"].split()))
        if not match or int(match[1]) > 59 or int(match[2]) > 23:
            raise Unsupported("use fixed minute and hour or an interval")
        days = set()
        for part in ("0-6" if match[3] == "*" else match[3]).split(","):
            if part[0] > part[-1]:
                raise Unsupported("invalid weekday range")
            days.update(day % 7 for day in range(int(part[0]), int(part[-1]) + 1))
        name = trigger.get("timezone")
        if not name or name == "Local":
            raise Unsupported("requires an explicit time zone")
        try:
            zone = timezone.utc if name == "UTC" else field.ZoneInfo(name)
        except (ValueError, field.ZoneInfoNotFoundError):
            raise Unsupported(f"time zone {name} unavailable; install Python tzdata") from None
        return zone, int(match[2]), int(match[1]), days
    if kind not in ("interval", "once"):
        raise Unsupported("use cron, interval or once")
    try:
        anchor = field.parse_schedule_time(trigger["at"] if kind == "once" else job["created_at"]).timestamp()
    except (KeyError, ValueError, OverflowError):
        raise Unsupported("requires an instant with an offset") from None
    if kind == "once":
        return anchor, 0
    seconds = trigger.get("interval_seconds")
    if type(seconds) is not int or seconds < 60:
        raise Unsupported("minimum interval is 60 seconds")
    return anchor, seconds


def next_after(spec, after):
    if len(spec) == 2:
        anchor, seconds = spec
        if not seconds:
            return anchor if anchor > after else None
        return anchor + max(1, int((after - anchor) // seconds) + 1) * seconds
    zone, hour, minute, days = spec
    today = datetime.fromtimestamp(after, zone).date()
    for offset in range(-1, 9):
        date = today + timedelta(days=offset)
        if date.isoweekday() % 7 not in days:
            continue
        wall = datetime(date.year, date.month, date.day, hour, minute, tzinfo=zone)
        for fold in (0, 1):
            instant = wall.replace(fold=fold).timestamp()
            # Kata shifts a spring gap forward. Only a real repeat gets a second pass.
            if instant > after and (not fold or datetime.fromtimestamp(instant, zone) == wall):
                return instant


def fingerprint(job, project_uid):
    definition = dict(job["definition"])
    definition.pop("enabled")
    if "issue" in definition:
        definition["issue"] = {k: v for k, v in definition["issue"].items() if k != "title"}
    encoded = json.dumps([project_uid, job["uid"], job.get("created_at"), definition], sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


def trust(state, args):
    if len(args) != 3 or not re.fullmatch(ULID, args[0]):
        raise RuntimeError("Expected kata-schedule JOB JOB_FILE REQUEST_FILE")
    uid, source, local = args
    request = Path(local).read_text(encoding="utf-8").rstrip("\r\n")
    if not request.strip() or not request.isprintable():
        raise RuntimeError("Expected a single printable request")
    start, kata, project_uid = chat(state)
    job = kata("job", "show", uid)["job"]
    expected = field.read_json(Path(source), {})["definition"]
    if (job["uid"] != uid or job.get("deleted_at") or job["definition"]["enabled"] is not False
            or json.dumps(job["definition"], sort_keys=True) != json.dumps(expected, sort_keys=True)):
        raise RuntimeError("Expected the disabled job exactly as authored")
    spec = supported(job, start["target"])
    path = state / "kata-schedules.json"
    with field.state_lock(state):
        approvals = field.read_json(path, {})
        approvals[uid] = dict(request=request, fingerprint=fingerprint(job, project_uid))
        field.write_json(path, approvals)
    print(field.next_time(spec, job["definition"]["trigger"]))


def schedules(state, data, target, project_uid, legacy):
    approvals = field.read_json(state / "kata-schedules.json", {})
    monitors, specs, reasons = [], {}, {}
    for job in data["jobs"]:
        definition = job["definition"]
        options = definition.get("options", {})
        if options.get("adapter") == "herdr-kata" and options.get("persistent_agent") in (target, legacy):
            return None, {}, {}, "herdr-kata is delivering"
        if options.get("adapter") != "lantern" or options.get("executor") != target:
            continue
        uid = job["uid"]
        trigger = definition["trigger"]
        cutoff = (data.get("passovers") or {}).get(uid)
        if cutoff is not None and (cutoff.get("invalid") or not cutoff.get("through")):
            reasons[uid] = "blocked: invalid discard cutoff"
            continue
        try:
            if (uid not in approvals and trigger["kind"] == "cron" and trigger["cron"] == "* * * * *"
                    and definition["action"].get("prompt") == "Check outstanding work"):
                check_action(job, target)
                issue = definition.get("issue")
                if issue != {"kind": "per-run", "title": "Lantern monitor"}:
                    raise Unsupported("monitor requires its own per-run Lantern monitor issue")
                if trigger.get("timezone") != "UTC":
                    raise Unsupported("monitor requires UTC")
                if not job["definition_event_uid"]:
                    raise Unsupported("missing monitor definition event")
                monitors.append(job)
                continue
            spec = supported(job, target)
            if uid not in approvals or not re.fullmatch(ULID, uid):
                raise Unsupported("not confirmed in this Lantern")
            if approvals[uid]["fingerprint"] != fingerprint(job, project_uid):
                raise Unsupported("changed outside this Lantern")
            specs[uid] = spec
        except Unsupported as exc:
            reasons[uid] = "unsupported: " + str(exc)
    monitor = monitors[0] if len(monitors) == 1 else None
    if len(monitors) > 1:
        for job in monitors:
            reasons[job["uid"]] = "more than one Lantern job"
    return monitor, specs, reasons, "project paused" if data["project_pause"] is not None else ""


def discarded(data, uid, instant):
    cutoff = (data.get("passovers") or {}).get(uid)
    return cutoff and instant <= field.parse_schedule_time(cutoff["through"]).timestamp()


def candidate(kata, data, monitor, specs, project_uid, target, feed):
    boundary = feed.due * 60
    choices = []
    for job in data["jobs"]:
        uid = job["uid"]
        if job is monitor:
            instant = boundary
            key = f"minute:{feed.due}"
        elif uid in specs:
            instant = next_after(specs[uid], max(boundary - 60, feed.started))
            if instant is None or instant > boundary:
                continue
            key = f"at:{int(instant)}"
        else:
            continue
        if discarded(data, uid, instant):
            continue
        # Give the least recently served job the next idle slot, even across restarts.
        last = kata.latest(data, uid)
        if last and last["uid"] == run_uid(project_uid, target, key, uid):
            continue
        when = field.parse_schedule_time(last["created_at"]).timestamp() if last else 0
        choices.append((when, job is monitor, uid, key, job, instant))
    feed.pending = len(choices) > 1
    return min(choices)[-3:] if choices else (None, None, None)


def runs(kata, statuses, target, *, diagnostic=False):
    cursor = []
    for _ in range(10):
        if diagnostic:
            page = kata.read("cron", "run", "list", "--status=" + statuses, "--limit=100",
                             "--executor-label=" + target, *cursor)
        else:
            page = kata("run", "list", "--status=" + statuses, "--executor-label=" + target, "--limit=100", *cursor)
        filters = page.get("filters")
        if filters is not None and (filters.get("executor_label") != [target]
                                    or not isinstance(filters.get("status"), list)
                                    or set(filters["status"]) != set(statuses.split(","))):
            raise ValueError("Wrong Kata run filters")
        if not isinstance(page["runs"], list):
            raise ValueError("Invalid run list")
        for run in page["runs"]:
            if not isinstance(run, dict):
                if statuses == "running":
                    raise ValueError("Invalid running row")
                continue
            job = run.get("job_uid", "")
            if isinstance(job, str):
                if job in kata.native_jobs:
                    continue
            elif statuses != "running":
                continue
            yield run
        if not page.get("next_before_uid"):
            return
        cursor = ["--before-uid=" + page["next_before_uid"]]
    if statuses == "running":
        raise ValueError("Incomplete run list")


def alerts(kata, target):
    missed = kata.expired or missed_wake(kata, target)
    return [f"Lantern wake at {field.schedule_time(missed)} got no report"] if missed else []


def missed_wake(kata, target, *, diagnostic=False):
    # A paused or deleted job can still have an unanswered wake. A later success clears it.
    project_uid = kata.project_uid or kata.authority()[0]
    for run in runs(kata, "failed,succeeded", target, diagnostic=diagnostic):
        if not ours(run, target, project_uid, ("failed", "succeeded")):
            continue
        if run["status"] == "succeeded":
            break
        summary = run.get("summary") or {}
        if (isinstance(summary, dict) and type(summary.get("version")) is int and summary["version"] == 1
                and summary.get("message") == "reason: no_result"):
            try:
                ended = field.parse_schedule_time(run.get("ended_at")).timestamp()
                field.parse_schedule_time(run.get("created_at")).timestamp()
            except (TypeError, ValueError, OverflowError, OSError):
                continue
            if time.time() - ended < 3600:
                return run["created_at"]
            break
    return None


def update_last_run(data, run, result=None):
    uid = run["job_uid"]
    latest = data["last_runs"]
    if uid not in latest:
        return
    # Settling an overdue wake must not displace a newer run. On admission,
    # the recheck may already contain the chat's report for this same run.
    previous = latest[uid]
    if previous and (result is None or previous["uid"] != run["uid"]):
        return
    if result is None:
        result = run
    if valid_last_run(result, uid) and result["uid"] == run["uid"]:
        latest[uid] = result
    else:
        del latest[uid]


@contextmanager
def delivery_guard(state, kata):
    from onboard_apply import config_lock

    Kata.local(kata.project, kata.remaining(), kata.project_uid)
    path = Path(field.read_json(state / "home.json", {})["config"]) / "helper.conf"
    with config_lock(path):
        settings = read_settings(path)
        if (settings.get("HELPER_KATA_RUNTIME") != "lantern"
                or settings.get("HELPER_KATA_PROJECT") != kata.project
                or (settings.get("HELPER_KATA_PROJECT_UID") or kata.project_uid) != kata.project_uid):
            raise ValueError("Kata settings changed")
        yield


def sweep(kata, target, project_uid, data, state):
    waiting = False
    for run in list(runs(kata, "running", target)):
        if ours(run, target, project_uid):
            began = field.parse_schedule_time(run["started_at"])
            if time.time() - began.timestamp() < WAIT:
                waiting = True
            else:
                try:
                    with delivery_guard(state, kata):
                        result = kata.finish(run, "failed", "reason: no_result")
                    kata.expired = run["created_at"]
                except Conflict:
                    # The chat may have won the revision race.
                    result = kata("run", "show", run["uid"])["run"]
                    if result["status"] == "running":
                        raise
                update_last_run(data, run, result)
    return waiting


def windows_parent(pid):
    import ctypes

    kernel, _, ntdll = desktop.runtime.windows_api()
    process = kernel.OpenProcess(0x1000, False, pid)
    if not process:
        return None
    try:
        # PROCESS_BASIC_INFORMATION ends with the process and parent IDs.
        info = (ctypes.c_size_t * 6)()
        if not ntdll.NtQueryInformationProcess(process, 0, info, ctypes.sizeof(info), None) and info[4] == pid:
            return info[5]
    finally:
        kernel.CloseHandle(process)


def bound_helper(terminal, binary, start):
    fg = terminal.get("foreground") or {}
    pid, current = start.get("pid"), fg.get("pid")
    if (not binary or type(pid) is not int or pid <= 0 or type(current) is not int or current <= 0
            or not start.get("start") or desktop.runtime.process_start(pid) != start["start"]):
        return False
    if current != pid:
        if os.name == "nt":
            parent = windows_parent(current)
            if (parent and parent != pid and desktop.batch_command(binary)
                    and Path(desktop.runtime.windows_program(parent)).name.lower() == "cmd.exe"):
                parent = windows_parent(parent)
            if parent != pid:
                return False
        elif current not in desktop.runtime.child_pids(pid):
            return False
    # A Node wrapper can identify the helper by argv[0] or its script, never a later argument.
    argv = fg.get("argv") or []
    script = next((arg for arg in argv[1:] if not arg.startswith("-")), "")
    return desktop.active_helper({"foreground": dict(fg, argv=[*argv[:1], script])}, {}, binary)


def idle(state, start, kata):
    home = field.read_json(state / "home.json", {})
    address = start.get("terminal")
    if (not address or home.get("terminal") != address or "/" in address or address.startswith("-")
            or not home.get("instance")
            or field.read_json(state / "chat-start.json", {}) != start):
        return "restart the Lantern chat"
    terminal = json.loads(desktop.run([executable("hc"), "get", "--json", address], timeout=kata.remaining()))
    labels = terminal["labels"]
    if "herdr-kata.agent" in labels:
        return "herdr-kata is delivering"
    if (terminal["address"] != address or terminal["created_ms"] != start["created_ms"]
            or terminal["state"] != "live"
            or labels.get("lantern.desktop") != "home" or labels.get("lantern.instance") != home["instance"]):
        return "home not idle"
    binary = home.get("helper_binary")
    if not bound_helper(terminal, binary, start):
        return "restart the Lantern chat"
    if terminal.get("reported") is not True:
        return "helper must report idle (no status)"
    reported = terminal["status"]["state"]
    if reported == "done":
        return "helper must report idle (reports done)"
    return "" if reported == "idle" else "home not idle"


def admit(kata, project_uid, job, target, key):
    uid = run_uid(project_uid, target, key, job["uid"])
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


def tick(kata, state, data, target, feed):
    # Readers can see different sets of due jobs. Serialize selection and admission locally.
    from usage_runtime import FileLock
    lock = FileLock(state / "kata-schedule.lock")
    try:
        if feed.due and (state / "kata-schedules.json").exists() and not lock.acquire():
            # The other reader may have started after this occurrence.
            feed.pending = True
            return "another Field Status is checking"
        return deliver(kata, state, data, target, feed)
    finally:
        lock.close()


def deliver(kata, state, data, target, feed):
    project_uid, paused = kata.authority()
    kata.project_uid = project_uid
    legacy = "lantern-" + field.read_json(state / "home.json", {})["instance"][:16]
    monitor, specs, reasons, block = schedules(state, data, target, project_uid, legacy)
    feed.specs, feed.reasons = specs, reasons
    due = feed.due
    key, job, instant = None, None, None
    if due and not paused and not block:
        key, job, instant = candidate(kata, data, monitor, specs, project_uid, target, feed)
    # Only one choice can be the monitor. Any additional choice is a due user job.
    queued = feed.pending or (job is not None and job is not monitor)
    if sweep(kata, target, project_uid, data, state):
        feed.pending = queued
        return "waiting for report"
    if paused or block or not job:
        return "project paused" if paused else block
    start = field.read_json(state / "chat-start.json", {})
    if (start.get("target") != target or start.get("project") != kata.project
            or start.get("project_uid") != project_uid):
        return "restart the Lantern chat"
    block = idle(state, start, kata)
    if int(time.time() // 60) != due:
        feed.pending = False
        return block
    if block:
        # The previous turn can report before the chat becomes idle.
        feed.pending = queued and block == "home not idle"
        return block
    with delivery_guard(state, kata):
        run = admit(kata, project_uid, job, target, key)
    if not run:
        data["last_runs"].pop(job["uid"], None)
        return ""

    def not_delivered():
        # The recheck may have spent the entire poll budget.
        result = Kata.local(kata.project, 3, project_uid).finish(run, "failed", "reason: not_delivered")
        update_last_run(data, run, result)

    sending = False
    # Kata accepts observations even after a pause or a definition change.
    try:
        data.update(kata.catalog())
        latest = data["last_runs"].get(job["uid"])
        if latest and latest["uid"] == run["uid"] and latest["status"] != "running":
            return "run already settled"
        update_last_run(data, run)
        fresh, current, reasons, block = schedules(state, data, target, project_uid, legacy)
        feed.specs, feed.reasons = current, reasons
        if job is not monitor:
            fresh = next((j for j in data["jobs"] if j["uid"] == job["uid"] and j["uid"] in current), None)
        config = home_settings(state)
        feed.observe(config.get("HELPER_KATA_PROJECT"), config.get("HELPER_KATA_RUNTIME") == "lantern",
                     config.get("HELPER_KATA_INBOX", ""), config.get("HELPER_KATA_PROJECT_UID") or project_uid)
        if (kata.authority() != (project_uid, False) or fresh != job
                or discarded(data, job["uid"], instant)
                or config.get("HELPER_KATA_PROJECT") != kata.project or config.get("HELPER_KATA_RUNTIME") != "lantern"):
            block = block or "schedule changed"
        signal = f"monitor wake {run['uid']}" if job is monitor else f"schedule wake {run['uid']} for job {job['uid']}"
        line = f"Lantern {signal}. Read $LANTERN_MONITOR_PROMPT (kata-runtime.md) for this pass."
        argv = desktop.native_command([executable("hc"), "send", "--json", "--if", "idle", start["terminal"], line])
        if not block:
            with delivery_guard(state, kata):
                observed = kata("run", "show", run["uid"])["run"]
                if (observed["uid"] != run["uid"] or observed.get("status") != "running"
                        or type(observed.get("revision")) is not int or observed["revision"] != 1
                        or any(observed.get(k) != run.get(k) for k in IDENTITY)):
                    return "run changed"
                block = idle(state, start, kata)
                if not block and int(time.time() // 60) == due:
                    timeout = kata.remaining()
                    sending = True
                    result = subprocess.run(argv, capture_output=True, timeout=timeout)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        if not sending:
            not_delivered()
        raise
    if not sending:
        not_delivered()
        return block
    if result.returncode:
        if json.loads(result.stderr)["error"]["kind"] not in ("status_mismatch", "blocked", "not_found", "finished"):
            raise ValueError("Uncertain wake")
        not_delivered()
        return "not delivered"
    return ""
