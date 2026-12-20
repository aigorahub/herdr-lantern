"""Opt-in supervisor reads. All Herdr identity stays in private Field Status state."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess

import desktop
import field_status as field
import kata_runtime as runtime

UNAVAILABLE = (ValueError, OSError, RuntimeError, TypeError, KeyError, AttributeError, subprocess.SubprocessError)
KEY = "lantern.checkpoint.v1"
KINDS = ("commit", "pr", "test", "reviewed-paths", "external", "confirmed", "attachment", "file")


def token(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.@-]{0,127}", value))


def positive(value):
    return type(value) is int and 0 < value < 2**63


def short_ref(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-z0-9]{4,64}", value))


def client(state):
    project = runtime.task_project(state, str(desktop.READER), {})
    uid = desktop.read_state(state / "chat-start.json")["project_uid"]
    if not project or not token(uid):
        raise ValueError()
    return runtime.Kata.local(project, 20, uid)


def assignments(kata):
    result, cursors = {}, set()
    cursor, total = "", None
    try:
        while True:
            args = ["--label", "lantern-task", "--status", "open", "--sort", "created",
                    "--limit", "100", "--include-total"]
            if cursor:
                args.extend(["--cursor", cursor])
            page = kata.read("list", *args)
            if total is None:
                total = page["total"]
            if type(total) is not int or total != page["total"] or total < 0:
                raise ValueError()
            issues = runtime.issues_by_uid(page, kata)
            for uid, issue in issues.items():
                ref = issue["short_id"]
                if (not short_ref(ref) or not token(uid) or uid in result or ref in result.values()
                        or issue["status"] != "open" or "lantern-task" not in issue["labels"]):
                    raise ValueError()
                result[uid] = ref
            cursor = page.get("next_cursor", "")
            if not cursor:
                return result, (page.get("complete") is True and not page.get("truncated")
                                and len(result) == total)
            if (not isinstance(cursor, str) or cursor in cursors or not issues or len(result) >= total
                    or page.get("complete") is True):
                raise ValueError()
            cursors.add(cursor)
    except UNAVAILABLE:
        return result, False


def show(kata, ref, uid):
    reply = kata.read("show", ref)
    issue = reply["issue"]
    if (issue["short_id"] != ref or not token(issue["uid"]) or (uid and issue["uid"] != uid)
            or issue["project_uid"] != kata.project_uid or not positive(issue["revision"])
            or issue["status"] not in ("open", "closed") or not isinstance(issue["labels"], list)
            or "lantern-task" not in issue["labels"] or not isinstance(issue["metadata"], dict)):
        raise ValueError()
    return reply


def registration(tasks, kata, issue):
    matches = [(pane, task) for pane, task in tasks.items()
               if task.get("project_uid") == kata.project_uid and task.get("issue_uid") == issue["uid"]]
    if len(matches) == 1:
        pane, task = matches[0]
        if task.get("project") == kata.project and task.get("id") == issue["short_id"]:
            return pane, task
    return None, None


def seat_state(world, pane, task):
    if not task or not task.get("seat") or field.seat_identity(world, pane) != task["seat"]:
        return "unknown"
    agent = next(a for a in world.view["agents"] if a["pane_id"] == pane)
    state = agent.get("agent_status")
    if state in ("working", "waiting"):
        return state
    if state == "blocked":
        return "waiting"
    return "stopped" if state in field.STOPPED else "unknown"


def time_value(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)", value):
        raise ValueError()
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def claim_state(kata, reply, actor):
    issue = reply["issue"]
    status = kata.read("status", issue["short_id"])
    owner = issue.get("owner")
    expiry = issue.get("assignment_expires_on")
    if (status["project"] != kata.project or status["issue"] != issue["short_id"]
            or status["revision"] != issue["revision"] or status["issue_status"] != issue["status"]
            or status.get("owner") != owner or status.get("assignment_expires_on") != expiry):
        return "unknown"
    if issue["status"] == "closed":
        return "closed"
    if not owner:
        return "unowned"
    if not token(actor) or status["actor"] != actor or not token(owner):
        return "unknown"
    teammate = os.getenv("KATA_TEAMMATE", "")
    if owner != actor or issue.get("teammate", issue["metadata"].get("teammate", "")) != teammate:
        return "foreign"
    now = datetime.now(timezone.utc)
    if status["hold"] == "expired" or (expiry is not None and time_value(expiry) <= now):
        return "expired"
    if status.get("pending_lease_count") or reply.get("pending_leases"):
        return "unknown"
    lease = reply.get("lease")
    if not lease:
        return "active" if status["hold"] == "assigned" else "unknown"
    if (status["hold"] != "active" or status["holder"] != actor or lease["holder"] != actor
            or status["holder_instance"] != status["instance"] or lease["holder_instance_uid"] != status["instance"]
            or lease["issue_uid"] != issue["uid"] or status["lease_kind"] != lease["claim_kind"]
            or status.get("expires_at") != lease.get("expires_at")):
        return "unknown"
    if lease["claim_kind"] == "timed" and time_value(status["expires_at"]) <= now:
        return "expired"
    return "active"


def pending_requests(kata, state):
    address = runtime.home_settings(state).get("HELPER_KATA_INBOX")
    pending = set()
    if address:
        for ref, _, _ in runtime.inbox_requests(kata, address):
            ref = ref.removeprefix(kata.project + "#")
            if not short_ref(ref):
                raise ValueError()
            pending.add(ref)
    return pending


def recover(state: Path, ref: str | None, observation: dict | None = None) -> dict:
    report = dict(complete=False, rows=[])
    try:
        kata = client(state)
        targets, complete = ({None: ref}, True) if ref else assignments(kata)
    except UNAVAILABLE:
        return report
    try:
        ready_page = kata.read("ready", "--limit", "0")
        ready = runtime.issues_by_uid(ready_page, kata)
        if (ready_page.get("truncated") or ready_page.get("next_cursor") or ready_page.get("complete") is False
                or ready_page.get("total", len(ready)) != len(ready)):
            raise ValueError()
    except UNAVAILABLE:
        ready, complete = None, False
    try:
        actor = kata.read("whoami")["actor"]
        pending = pending_requests(kata, state)
        report["pending"] = sorted(pending)
    except UNAVAILABLE:
        actor, pending, complete = None, set(), False
    try:
        tasks = field.acceptance_state(state)["tasks"]
        world = desktop.read_world()
    except UNAVAILABLE:
        tasks, world, complete = {}, None, False
    for uid, key in sorted(targets.items()):
        holds = []
        row = dict(ref=key, project_uid=kata.project_uid, issue_uid=uid, revision=None, owner=None, status=None,
                   claim="unknown", ready=None, attention=None, seat="unknown", checkpoint=None, observed=None,
                   holds=holds)
        report["rows"].append(row)
        try:
            reply = show(kata, key, uid)
            issue = reply["issue"]
            uid = issue["uid"]
            metadata = issue["metadata"]
            row.update(issue_uid=uid, revision=issue["revision"], status=issue["status"])
            if token(issue.get("owner")):
                row["owner"] = issue["owner"]
            if issue["status"] == "closed":
                reason = issue.get("closed_reason")
                row["closed_reason"] = reason if reason in ("done", "wontfix", "duplicate", "superseded") else "other"
                row["evidence"] = sorted({e["type"] for e in reply.get("close_evidence", [])
                                          if e.get("type") in KINDS})
                holds.append("closed")
            if key in pending:
                holds.append("inbox_pending")
            if metadata.get("work.attention") in ("needs-human", "stuck"):
                row["attention"] = metadata["work.attention"]
                holds.append(row["attention"])
            if ready is not None:
                row["ready"] = uid in ready and ready[uid]["short_id"] == key and not ready[uid].get("blocked")
                if not row["ready"]:
                    holds.append("blocked")
            row["seat"] = seat_state(world, *registration(tasks, kata, issue))
            if row["seat"] == "unknown":
                holds.append("seat_unknown")
            holds.append("checkpoint_unknown" if KEY in metadata else "uncheckpointed")
            row["claim"] = claim_state(kata, reply, actor)
            if row["claim"] not in ("active", "closed"):
                holds.append("claim_" + row["claim"])
        except UNAVAILABLE:
            complete = False
            holds.append("issue_unknown")
    report["complete"] = complete
    if not complete:
        for row in report["rows"]:
            row["holds"].append("incomplete")
    return report


def command(state, args):
    if args == ["recover"]:
        return recover(state, None)
    if len(args) == 2 and args[0] == "recover" and short_ref(args[1]):
        return recover(state, args[1])
    raise ValueError("Usage: lantern-app kata recover [REF]")
