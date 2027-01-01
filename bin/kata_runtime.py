"""Desktop monitor delivery. Only a fresh Kata observation admits a wake."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from codecs import BOM_UTF8
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import desktop
import field_status as field

ULID = r"[0-7][0-9A-HJKMNP-TV-Z]{25}"
WAIT = 15 * 60
PREVIEW_COUNT = 60
PREVIEW_TIMEOUT = 2
CHECKING = "another Field Status is checking"
PREVIEW_BLOCK = "blocked: Kata cron preview unavailable"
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


class SettingsChanged(ValueError):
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
        self.timeout = timeout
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
        started = time.monotonic()
        data = self("job", "list")
        if not isinstance(data["jobs"], list):
            raise ValueError("Invalid Kata catalog")
        active = []
        seen = set()
        self.native_jobs.clear()
        for job in data["jobs"]:
            if job["uid"] in seen:
                raise ValueError("Duplicate Kata job")
            seen.add(job["uid"])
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
        self.catalog_seconds = time.monotonic() - started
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


PR_WAIT = "PR open, awaiting merge"


def pr_steps(issue, url, replace):
    meta, signal = work_metadata(issue)
    if signal not in ("", "ok"):
        raise ValueError("Kata marks this issue as needing attention. Settle that and set work.attention to ok, then run pr-open again.")
    old = meta.get("work.pr_url")
    if old == url and meta.get("work.pr_state", "open") != "open":
        raise ValueError("Kata does not mark this PR as open. Check its state before running pr-open again.")
    if old and old != url and not replace:
        raise ValueError("The issue already links a different PR. Use --replace to change it.")
    ref = issue["short_id"]
    steps = []
    if old != url:
        if "work.pr_state" in meta:
            steps.append(("clear old PR state", ["meta", "unset", ref, "work.pr_state"]))
        steps.append(("set PR link", ["meta", "set", ref, "work.pr_url", url]))
    for key, value in (("work.attention_msg", PR_WAIT), ("work.attention", "ok")):
        if meta.get(key) != value:
            steps.append(("set next step", ["meta", "set", ref, key, value]))
    if "needs-review" not in issue["labels"]:
        steps.append(("add needs-review", ["label", "add", ref, "needs-review"]))
    return steps


def pr_review_agent(rows, pane):
    try:
        row = field.find_agent(rows, pane)
    except ValueError:
        return None
    if row["raw_status"] not in field.STOPPED or (not row["outcome"] and row["raw_status"] in ("blocked", "error")):
        return None
    return row


def pr_open(state, ref, url, *, replace=False):
    if not re.fullmatch("[a-z0-9]{4,}", ref) or not re.fullmatch(
            r"https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:/(?![.]{1,2}/)[A-Za-z0-9_.-]+){2,}"
            r"/(?:pull|pulls|pull-requests|pullrequest|merge_requests)/[1-9][0-9]*", url):
        raise ValueError("Expected a Kata ref like ab12 and a link like https://github.com/acme/app/pull/7")
    binary = str(desktop.READER)

    def registration():
        start = desktop.read_state(state / "chat-start.json")
        tasks = field.acceptance_state(state)["tasks"]
        matches = [(pane, task) for pane, task in tasks.items() if task.get("id") == ref]
        if not matches or not start.get("terminal") or start["terminal"] != os.environ.get("HC_TERMINAL_ID"):
            raise ValueError(f"Expected an agent registered for {ref}. Run pr-open from the Lantern chat that registered it.")
        pane, task = max(matches, key=lambda pair: pair[1].get("registered_at", ""))
        if (not task.get("project") or task_project(state, binary, task) != task["project"]
                or not task.get("project_uid") or not task.get("issue_uid")
                or not isinstance(task.get("registered_at"), str) or type(start.get("created_ms")) is not int
                or field.parse_schedule_time(task["registered_at"]).timestamp() * 1000 < start["created_ms"]):
            raise ValueError(f"The registration for {ref} is incomplete, older than this chat or for another project. Leave a live claim from an earlier chat alone. Run lantern-app kata recover.")
        return pane, task

    pane, task = registration()
    kata = Kata.local(task["project"], 30)

    def inspect():
        issue = tracked_issue(kata, ref, task["project_uid"])["issue"]
        labels = issue.get("labels")
        if (issue["uid"] != task["issue_uid"] or not isinstance(labels, list)
                or "lantern-task" not in labels or "lantern-parent" in labels or not holds_claim(kata, issue)):
            raise ValueError(f"Expected the registered open issue under your live claim. Run lantern-app kata doctor {ref}.")
        title = field.kata_text(issue.get("title"), None)
        if not title:
            raise ValueError("The issue has no readable title. Fix it in Kata, then run pr-open again.")
        return issue["revision"], title, pr_steps(issue, url, replace)

    review_errors = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)

    def review(token=None):
        with field.state_lock(state):
            if registration() != (pane, task):
                raise ValueError(f"The registration changed during this run. Run lantern-app kata doctor {ref}.")
            try:
                rows, data = field.current(state, binary, 5)
                row = pr_review_agent(rows, pane)
                if row is None:
                    return None
                if not row["outcome"]:
                    # Validate the stopped turn before any writes, then commit only against that token.
                    field.record_outcome(row, data, ref, token or row["outcome_token"], "incomplete", url, PR_WAIT)
                    if token:
                        field.write_json(state / "field-status-outcomes.json", data)
                return row["outcome_token"]
            except review_errors:
                if token is not None:
                    raise
                return None

    revision, _, steps = inspect()
    token = review()
    errors = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)
    while True:
        step = steps[0][0] if steps else "record review"
        try:
            current, title, _ = inspect()
        except errors as exc:
            raise ValueError(f"Could not check the issue and claim. Stopped before: {step}. Check both, then run pr-open again.") from exc
        if current != revision:
            raise ValueError(f"The issue changed during this run. Stopped before: {step}. Check it, then run pr-open again.")
        if not steps:
            break
        _, args = steps[0]
        # label add is additive and has no --if-match. Check its revision on both sides.
        if args[0] == "meta":
            args.extend(["--if-match", str(revision)])
        try:
            saved = kata.read(*args)["issue"]
            if saved["uid"] != task["issue_uid"] or saved["revision"] != revision + 1:
                raise ValueError("Issue changed")
        except errors as exc:
            # A lost reply can hide a committed write. Never retry it blindly.
            try:
                _, _, left = inspect()
            except errors:
                raise ValueError(f"Could not tell if this step was saved: {step}. Run pr-open again.") from exc
            remaining = left[0][0] if left else "record review"
            raise ValueError(f"Kata did not confirm a write. Stopped before: {remaining}. Run pr-open again.") from exc
        revision, steps = saved["revision"], steps[1:]
    try:
        if not token or not review(token):
            print("PR saved in Kata, but no review recorded: the agent was working, blocked, in error or gone, or its status could not be read. If working, run pr-open again once it stops. Otherwise review it yourself.", file=sys.stderr)
    except review_errors as exc:
        raise ValueError("PR saved in Kata, but the agent's review could not be confirmed. Check its latest turn, then run pr-open again.") from exc
    return f"{title} {url}"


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


class Interval(NamedTuple):
    anchor: float
    seconds: int

    def next_after(self, after):
        # Kata 0.28 leaves adapter interval anchors to the executor.
        periods = max(1, int((after - self.anchor) // self.seconds) + 1)
        return datetime.fromtimestamp(self.anchor + periods * self.seconds, timezone.utc)


class Preview(NamedTuple):
    key: tuple
    start: int
    times: tuple[datetime, ...]

    def next_after(self, after):
        return next((t for t in self.times if t.timestamp() > after), None)


def preview_key(kata, job, cutoff):
    return kata.project_uid, job["definition"]["options"]["executor"], job["uid"], job["definition_event_uid"], cutoff


def preview(kata, job, after, cutoff=None, cached=None, *, timeout=PREVIEW_TIMEOUT):
    uid = job["uid"]
    event = job["definition_event_uid"]
    trigger = job["definition"]["trigger"]
    once = trigger["kind"] == "once"
    zone = trigger.get("timezone") or "UTC"
    if once and zone == "Local":
        zone = "UTC"
    key = preview_key(kata, job, cutoff)
    # A one-time job has a fixed instant. For cron, keep the current minute and a future display time.
    if isinstance(cached, Preview) and cached.key == key and cached.start <= after:
        if once or cached.start == after or (after < cached.start + 3600 and cached.times[-1].timestamp() > after + 60):
            return cached
    if timeout <= 0:
        return None
    start = datetime.fromtimestamp(after, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        reader = Kata(kata.project, min(PREVIEW_TIMEOUT, timeout, kata.remaining()))
        reader.project_uid = kata.project_uid
        reply = reader("job", "next", uid, "--from", start, "--count", str(PREVIEW_COUNT))
        rows = reply["occurrences"]
        if (reply["job_uid"] != uid or reply["definition_event_uid"] != event
                or reply["basis"] != "adapter_trigger" or reply["as_of"] != start or reply["timezone"] != zone
                or not isinstance(rows, list) or len(rows) > PREVIEW_COUNT):
            return None
        previous = max(after, field.parse_schedule_time(cutoff).timestamp()) if cutoff else after
        if once:
            at = field.parse_schedule_time(trigger["at"])
            if at.timestamp() <= previous:
                return Preview(key, after, ()) if reply["status"] == "exhausted" and not rows else None
        if reply["status"] != "ready" or not rows:
            return None
        times = []
        for row in rows:
            utc = field.parse_schedule_time(row["at"])
            local = field.parse_schedule_time(row["local"])
            if (not row["at"].endswith("Z") or utc != local or utc.timestamp() <= previous
                    or (zone == "UTC" and local.utcoffset() != utc.utcoffset())
                    or (not once and (utc.second or utc.microsecond))):
                return None
            times.append(local)
            previous = utc.timestamp()
        if once and times != [at]:
            return None
        return Preview(key, after, tuple(times))
    except (DeadlineExpired, subprocess.TimeoutExpired):
        # Only a truncated read can benefit from a second attempt this minute.
        if timeout < PREVIEW_TIMEOUT:
            raise
        return None
    except (OSError, ValueError, KeyError, TypeError, OverflowError, subprocess.SubprocessError):
        return None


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
    if not all(isinstance(job.get(k), str) and re.fullmatch(ULID, job[k]) for k in ("uid", "definition_event_uid")):
        raise Unsupported("invalid job or definition event UID")


def supported(job, target):
    check_action(job, target)
    trigger = job["definition"]["trigger"]
    kind = trigger["kind"]
    if kind == "cron":
        name = trigger.get("timezone")
        if not isinstance(name, str) or not name.strip() or name == "Local":
            raise Unsupported("requires an explicit time zone")
        expression = trigger["cron"].strip()
        if expression.startswith(("TZ=", "CRON_TZ=")):
            raise Unsupported("set the time zone only in trigger.timezone")
        if expression.startswith("@every"):
            raise Unsupported("use an interval for elapsed time")
        return None
    if kind not in ("interval", "once"):
        raise Unsupported("use cron, interval or once")
    try:
        anchor = field.parse_schedule_time(trigger["at"] if kind == "once" else job["created_at"]).timestamp()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        raise Unsupported("requires an instant with an offset") from None
    if kind == "once":
        return None
    seconds = trigger.get("interval_seconds")
    if type(seconds) is not int or seconds < 60:
        raise Unsupported("minimum interval is 60 seconds")
    return Interval(anchor, seconds)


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
    # Saved, disabled jobs have status "paused" and no occurrences.
    print(field.next_time(spec, job["definition"]["trigger"]) if spec else
          "Approved locally. Verify the next time after resuming the job.")


def timing_error(job, cutoff):
    try:
        if cutoff is not None:
            if not isinstance(cutoff, dict) or cutoff.get("invalid"):
                raise ValueError()
            field.parse_schedule_time(cutoff.get("through")).timestamp()
    except (ValueError, TypeError, OSError, OverflowError):
        return "blocked: invalid discard cutoff"
    try:
        if "updated_at" in job:
            field.parse_schedule_time(job["updated_at"]).timestamp()
    except (ValueError, TypeError, OSError, OverflowError):
        return "blocked: invalid job update time"


def schedules(state, data, target, project_uid, legacy):
    approvals = field.read_json(state / "kata-schedules.json", {})
    monitors, specs, reasons = [], {}, {}
    for job in data["jobs"]:
        definition = job["definition"]
        options = definition.get("options", {})
        adapter = options.get("adapter")
        if (options.get("persistent_agent") in (target, legacy)
                and definition["action"]["kind"] == "execute" and options.get("adapter", "herdr-kata") == "herdr-kata"):
            return None, {}, {}, "herdr-kata is delivering"
        if adapter != "lantern" or options.get("executor") != target:
            continue
        uid = job["uid"]
        trigger = definition["trigger"]
        try:
            if (uid not in approvals and trigger["kind"] == "cron" and trigger["cron"] == "* * * * *"
                    and definition["action"].get("prompt") == "Check outstanding work"):
                check_action(job, target)
                issue = definition.get("issue")
                if issue != {"kind": "per-run", "title": "Lantern monitor"}:
                    raise Unsupported("monitor requires its own per-run Lantern monitor issue")
                if trigger.get("timezone") != "UTC":
                    raise Unsupported("monitor requires UTC")
                monitors.append(job)
            else:
                spec = supported(job, target)
                if uid not in approvals:
                    raise Unsupported("not confirmed in this Lantern")
                if approvals[uid]["fingerprint"] != fingerprint(job, project_uid):
                    raise Unsupported("changed outside this Lantern")
                specs[uid] = spec
        except Unsupported as exc:
            reasons[uid] = "unsupported: " + str(exc)
            continue
        # Count matching monitors before excluding those with invalid timestamps.
        error = timing_error(job, (data.get("passovers") or {}).get(uid))
        if error:
            reasons[uid] = error
            specs.pop(uid, None)
    monitor = monitors[0] if len(monitors) == 1 and monitors[0]["uid"] not in reasons else None
    if len(monitors) > 1:
        for job in monitors:
            reasons[job["uid"]] = "more than one Lantern job"
    return monitor, specs, reasons, "project paused" if data["project_pause"] is not None else ""


def timings(kata, state, data, target, legacy, feed, *, paused=False, recheck=False):
    monitor, specs, reasons, block = schedules(state, data, target, kata.project_uid, legacy)
    previous, feed.specs = feed.specs, {}
    feed.reasons, feed.monitor = reasons, monitor
    if paused or block:
        return "project paused" if paused else block
    if monitor:
        specs[monitor["uid"]] = None
    # --from is exclusive. Include the minute being decided, even on a same-minute retry.
    after = ((feed.due or feed.read_minute) - 1) * 60
    pending = {}
    for job in data["jobs"]:
        uid = job["uid"]
        if uid not in specs:
            continue
        spec = specs[uid]
        if spec is None:
            through = ((data.get("passovers") or {}).get(uid) or {}).get("through")
            spec = preview(kata, job, after, through, previous.get(uid), timeout=0)
            if spec is None:
                reasons[uid] = PREVIEW_BLOCK
                pending[preview_key(kata, job, through)] = job, through
                continue
        feed.specs[uid] = spec
    if recheck:
        return ""

    # Keep retry order across minutes. Only retry a shortened wake preview in the same
    # minute if the new poll can give it the full allowance.
    available = kata.remaining()
    tried = feed.preview_attempts
    feed.preview_attempts = {key: tried[key] for key in pending if key in tried}
    cron_retries = set()
    if feed.due:
        untried = pending.keys() - tried.keys()
        for key, (_, minute, shortened) in feed.preview_attempts.items():
            if minute != feed.due:
                continue
            job, _ = pending[key]
            cron = job is not monitor and job["definition"]["trigger"]["kind"] == "cron"
            # Finish the first pass before spending the next poll on slower cron jobs.
            if shortened and available / 2 >= PREVIEW_TIMEOUT and not (cron and untried):
                if cron:
                    cron_retries.add(key)
                continue
            del pending[key]
            if shortened and kata.timeout / 2 >= PREVIEW_TIMEOUT:
                # A fresh poll can still fit a full preview before the minute ends.
                feed.deferred = True
                # Other verified jobs may run while a reminder waits for a full preview.
                if job["definition"]["trigger"]["kind"] == "once":
                    feed.hold_monitor = True

    # A one-time reminder has no later occurrence. Reserve a full preview when its window arrives.
    def reminder_due(job):
        trigger = job["definition"]["trigger"]
        return (feed.due is not None and trigger["kind"] == "once"
                and due_after(data, feed, job) < field.parse_schedule_time(trigger["at"]).timestamp() <= feed.due * 60)

    def priority(key):
        job, _ = pending[key]
        order = tried[key][0] if key in tried else -1
        return not reminder_due(job), order, job is not monitor, job["definition"]["trigger"]["kind"] != "once"

    # Two short polls in a row can mean a slow catalog or a small configured timeout.
    # Let the first wake use up to half of such a poll. Other previews normally share a third.
    scope = kata.project_uid, target, feed.due
    short_retry = feed.short_poll == scope
    feed.short_poll = scope if available / 2 < PREVIEW_TIMEOUT else None
    deadline = time.monotonic() + min(5, available / 3)
    for index, key in enumerate(sorted(pending, key=priority)):
        now = time.monotonic()
        remaining = deadline - now
        job, through = pending[key]
        due_once = reminder_due(job)
        priority_wake = due_once or job is monitor
        minimum = 0.5 if index else 0
        if feed.due and (priority_wake or key in cron_retries):
            minimum = PREVIEW_TIMEOUT
            if not index:
                remaining = min(PREVIEW_TIMEOUT, available / 2)
                if short_retry:
                    minimum = 0
        elif not index and (len(pending) == 1 or key in tried) and remaining < PREVIEW_TIMEOUT:
            # A slow cron must eventually get a usable share. Leave room for the monitor's
            # recheck and keep the smaller share when a user job is already due.
            due = [row for row in data["jobs"] if feed.due and due_instant(data, feed, row) is not None]
            if not due or (due == [monitor] and available / 2 > 2 * kata.catalog_seconds):
                remaining = max(remaining, min(PREVIEW_TIMEOUT, available / 2))
        if remaining <= 0 or remaining < minimum:
            feed.deferred = feed.due is not None
            feed.pending = due_once
            break
        uid = job["uid"]
        # Split the first pass. A retry may need longer than its original share to finish.
        timeout = remaining
        if not priority_wake and key not in tried:
            timeout = min(remaining, max(0.5, remaining / (len(pending) - index)))
        short_cron = False
        try:
            spec = preview(kata, job, after, through, timeout=timeout)
        except (DeadlineExpired, subprocess.TimeoutExpired):
            spec = None
            short_cron = (job is not monitor and job["definition"]["trigger"]["kind"] == "cron"
                          and kata.timeout / 2 >= PREVIEW_TIMEOUT)
        if spec is None:
            # A retry cut short by earlier jobs keeps its place for the next poll.
            order = tried[key][0] if key in tried and index and remaining < PREVIEW_TIMEOUT else now
            shortened = bool(feed.due and timeout < PREVIEW_TIMEOUT and (priority_wake or short_cron))
            feed.preview_attempts[key] = order, feed.due, shortened
            if shortened:
                feed.deferred = True
                if priority_wake:
                    feed.pending = due_once
                    break
        else:
            feed.preview_attempts.pop(key, None)
            feed.specs[uid] = spec
            del reasons[uid]
    return ""


def due_after(data, feed, job):
    after = max(feed.due * 60 - 60, feed.window_start)
    # A preview can include times before the current definition was enabled.
    if job.get("updated_at"):
        after = max(after, field.parse_schedule_time(job["updated_at"]).timestamp())
    cutoff = (data.get("passovers") or {}).get(job["uid"])
    if cutoff:
        after = max(after, field.parse_schedule_time(cutoff["through"]).timestamp())
    return after


def due_instant(data, feed, job):
    uid = job["uid"]
    if uid not in feed.specs:
        return None
    when = feed.specs[uid].next_after(due_after(data, feed, job))
    if when and when.timestamp() <= feed.due * 60:
        return when.timestamp()


def candidate(kata, data, target, feed):
    choices = []
    feed.attempted_admissions = {uid: minute for uid, minute in feed.attempted_admissions.items()
                                 if minute == feed.due}
    for job in data["jobs"]:
        uid = job["uid"]
        if job is feed.monitor and (feed.hold_monitor or feed.checked_monitor == (uid, feed.due)):
            continue
        instant = due_instant(data, feed, job)
        if instant is None:
            continue
        # While a due reminder waits for its preview, only another reminder may take the chat.
        if feed.pending and job["definition"]["trigger"]["kind"] != "once":
            continue
        key = f"minute:{feed.due}" if job is feed.monitor else f"at:{int(instant)}"
        occurrence = run_uid(kata.project_uid, target, key, uid)
        if occurrence in feed.attempted_admissions:
            continue
        # Give the least recently served job the next idle slot, even across restarts.
        last = kata.latest(data, uid)
        if last and last["uid"] == occurrence:
            continue
        when = field.parse_schedule_time(last["created_at"]).timestamp() if last else 0
        choices.append((when, job is feed.monitor, uid, key, job, instant))
    feed.pending = feed.pending or len(choices) > 1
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
def delivery_guard(state, kata, feed):
    from onboard_apply import config_lock

    Kata.local(kata.project, kata.remaining(), kata.project_uid)
    path = Path(field.read_json(state / "home.json", {})["config"]) / "helper.conf"
    with config_lock(path):
        settings = read_settings(path)
        feed.observe(settings.get("HELPER_KATA_PROJECT"), settings.get("HELPER_KATA_RUNTIME") == "lantern",
                     settings.get("HELPER_KATA_INBOX", ""), settings.get("HELPER_KATA_PROJECT_UID") or kata.project_uid)
        if (settings.get("HELPER_KATA_RUNTIME") != "lantern"
                or settings.get("HELPER_KATA_PROJECT") != kata.project
                or (settings.get("HELPER_KATA_PROJECT_UID") or kata.project_uid) != kata.project_uid):
            raise SettingsChanged("Kata settings changed")
        yield


def sweep(kata, target, project_uid, data, state, feed):
    waiting = False
    for run in list(runs(kata, "running", target)):
        if ours(run, target, project_uid):
            began = field.parse_schedule_time(run["started_at"])
            if time.time() - began.timestamp() < WAIT:
                waiting = True
            else:
                try:
                    with delivery_guard(state, kata, feed):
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
            return CHECKING
        feed.hold_monitor = False
        result = deliver(kata, state, data, target, feed)
        # Only an intentional delivery retry can reconsider a monitor that already had its chance.
        if (feed.deferred and not feed.pending and not feed.hold_monitor
                and feed.monitor and feed.monitor["uid"] in feed.specs):
            feed.checked_monitor = feed.monitor["uid"], feed.due
        return result
    finally:
        lock.close()


def deliver(kata, state, data, target, feed):
    project_uid, paused = kata.authority()
    kata.project_uid = project_uid
    legacy = "lantern-" + field.read_json(state / "home.json", {})["instance"][:16]
    block = timings(kata, state, data, target, legacy, feed, paused=paused)
    monitor = feed.monitor
    due = feed.due
    key, job, instant = None, None, None
    if due and not block:
        key, job, instant = candidate(kata, data, target, feed)
    feed.retry_on_timeout = job is not None
    # Only one choice can be the monitor. Any additional choice is a due user job.
    queued = feed.pending or (job is not None and job is not monitor)
    if sweep(kata, target, project_uid, data, state, feed):
        feed.pending = queued
        return "waiting for report"
    if block or not job:
        return block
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
    with delivery_guard(state, kata, feed):
        # Admission consumes this occurrence. Keep the verified time and try again if
        # the poll cannot afford another catalog read at the observed speed.
        if kata.remaining() <= kata.catalog_seconds:
            feed.pending = True
            return "waiting to recheck the schedule"
        # A missing or malformed reply can hide a committed write. Only a deadline
        # before spawning Kata proves the occurrence is still safe to submit.
        occurrence = run_uid(project_uid, target, key, job["uid"])
        feed.attempted_admissions[occurrence] = due
        feed.retry_on_timeout = False
        try:
            run = admit(kata, project_uid, job, target, key)
        except DeadlineExpired:
            del feed.attempted_admissions[occurrence]
            feed.retry_on_timeout = True
            raise
    if not run:
        data["last_runs"].pop(job["uid"], None)
        return ""

    # Verification repeats the catalog, authority, project and idle reads. Keep unused
    # time or the elapsed cost of the first pass, whichever is greater, plus one send.
    now = time.monotonic()
    if now < kata.deadline:
        elapsed = kata.timeout - (kata.deadline - now)
        kata.deadline = max(kata.deadline, now + elapsed) + kata.timeout / 3

    def not_delivered():
        # The recheck may have spent the entire poll budget.
        result = Kata.local(kata.project, 3, project_uid).finish(run, "failed", "reason: not_delivered")
        update_last_run(data, run, result)

    settings_verified = sending = False
    # Kata accepts observations even after a pause or a definition change.
    try:
        data.update(kata.catalog())
        latest = data["last_runs"].get(job["uid"])
        if latest and latest["uid"] == run["uid"] and latest["status"] != "running":
            return "run already settled"
        update_last_run(data, run)
        block = timings(kata, state, data, target, legacy, feed, recheck=True)
        fresh = next((j for j in data["jobs"] if j["uid"] == job["uid"]), None)
        if (kata.authority() != (project_uid, False) or fresh != job or (fresh is feed.monitor) != (job is monitor)
                or due_instant(data, feed, fresh) != instant):
            block = block or "schedule changed"
        signal = f"monitor wake {run['uid']}" if job is monitor else f"schedule wake {run['uid']} for job {job['uid']}"
        line = f"Lantern {signal}. Read $LANTERN_MONITOR_PROMPT (kata-runtime.md) for this pass."
        argv = desktop.native_command([executable("hc"), "send", "--json", "--if", "idle", start["terminal"], line])
        with delivery_guard(state, kata, feed):
            settings_verified = True
            if not block:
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
    except SettingsChanged:
        block = block or "schedule changed"
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        if not sending:
            if not settings_verified:
                # A failed recheck can miss a project or inbox switch since admission.
                feed.observe(None, True, "", "")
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
