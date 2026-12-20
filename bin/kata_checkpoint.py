"""Opt-in supervisor reads. All Herdr identity stays in private Field Status state."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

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
    if world is None or not task or not task.get("seat") or field.seat_identity(world, pane) != task["seat"]:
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
    if (owner != actor or issue.get("teammate", issue["metadata"].get("teammate", "")) != teammate
            or issue["metadata"].get("teammate", teammate) != teammate):
        return "foreign"
    now = datetime.now(timezone.utc)
    if status["hold"] == "expired" or (expiry is not None and time_value(expiry) <= now):
        return "expired"
    if (status.get("pending_lease_count") or reply.get("pending_leases") or reply.get("pending_claims")
            or reply.get("claim", reply.get("lease")) != reply.get("lease")
            or status.get("timed_claim_actor", actor) != actor or reply.get("timed_claim_actor", actor) != actor):
        return "unknown"
    lease = reply.get("lease")
    if lease is None:
        return "active" if status["hold"] == "assigned" and not status.get("holder") else "unknown"
    if lease["claim_kind"] not in ("hard", "timed") or lease.get("released_at"):
        return "unknown"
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
            try:
                saved = saved_checkpoint(issue)
            except UNAVAILABLE:
                holds.append("checkpoint_unknown")
            else:
                row["checkpoint"] = saved
                if not saved:
                    holds.append("uncheckpointed")
                elif saved["phase"] == "intent":
                    holds.append("receipt_unknown")
                elif saved["phase"] == "received":
                    holds.append("result_unknown")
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
    if (len(args) == 4 and args[0] == "checkpoint" and short_ref(args[1])
            and args[2] == "--if-match" and re.fullmatch("[1-9][0-9]{0,18}", args[3])):
        return checkpoint(state, args[1], int(args[3]), read_input())
    raise ValueError("Usage: lantern-app kata recover [REF] | checkpoint REF --if-match REV")


def read_input():
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError()
        return result

    try:
        data = sys.stdin.read(1024 * 1024 + 1)
        if len(data) <= 1024 * 1024:
            value = json.loads(data, object_pairs_hook=unique)
            if isinstance(value, dict):
                return value
    except UNAVAILABLE:
        pass
    raise ValueError("Expected one bounded JSON object on stdin")


def require(condition):
    if not condition:
        raise ValueError()


def valid_uuid(value):
    return isinstance(value, str) and str(uuid.UUID(value)) == value and uuid.UUID(value).int != 0


def valid_sha(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", value))


CI = ("success", "failure", "failed", "error", "pending", "cancelled", "skipped", "unknown", "neutral")
BASE = {"project_uid", "issue_uid", "requires", "role", "step", "effect", "effect_id", "phase", "next", "item"}
OPTIONAL = {"checked_head", "detail_fetched_at", "ci_status"}


def validate_item(item):
    host, provider = item["platform_host"], item["provider"]
    require(provider in ("github", "gitlab", "bitbucket", "forgejo", "gitea"))
    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}(?::[0-9]{1,5})?", host))
    require(item["type"] in ("pr", "issue") and positive(item["number"]))
    require(token(item["name"]) and len(item["owner"]) <= 255 and all(token(p) for p in item["owner"].split("/")))
    require(re.fullmatch("[A-Za-z0-9_:{.+-][A-Za-z0-9_:{}.+-]{0,255}", item["platform_external_id"]))
    cloud = provider == "bitbucket" and host == "bitbucket.org"
    key = "bitbucket_repository_uuid" if cloud else "platform_repo_id"
    require(set(item) == {"type", "number", "platform_host", "provider", "owner", "name", "platform_external_id", key})
    require(valid_uuid(item[key]) if cloud else positive(item[key]))


def validate(value, issue):
    require(isinstance(value, dict) and BASE <= value.keys())
    require(value["project_uid"] == issue["project_uid"] and value["issue_uid"] == issue["uid"])
    require(positive(value["step"]) and token(value["role"]) and token(value["effect_id"]))
    require(value["next"] in ("await_worker", "review", "fix_ci", "human", "verify"))
    deps = value["requires"]
    require(isinstance(deps, list) and len(deps) <= 100)
    seen = {issue["uid"]}
    for dep in deps:
        require(set(dep) == {"project_uid", "issue_uid"} and all(token(v) for v in dep.values()))
        require(dep["issue_uid"] not in seen)
        seen.add(dep["issue_uid"])

    allowed = BASE.copy()
    if value["item"] is not None:
        validate_item(value["item"])
        allowed.add("detail_fetched_at")
        if "detail_fetched_at" in value:
            timestamp = value["detail_fetched_at"]
            require(timestamp.endswith(("Z", "+00:00")))
            time_value(timestamp)
        if value["item"]["type"] == "pr":
            allowed.update(("checked_head", "ci_status"))
            if "checked_head" in value:
                require(valid_sha(value["checked_head"]))
            if "ci_status" in value:
                require(value["ci_status"] in CI and "checked_head" in value)
    effect, phase = value["effect"], value["phase"]
    require(effect in ("none", "mailbox", "forge"))
    if effect == "forge":
        require(valid_uuid(value["effect_id"]) and token(value["executor"]))
        allowed.add("executor")
    if effect == "none":
        require(phase == "verified")
    else:
        require(phase in ("intent", "received", "verified", "cancelled"))
        if phase in ("received", "verified"):
            require(value["receipt_id"] == value["effect_id"])
            allowed.add("receipt_id")
        if phase in ("verified", "cancelled"):
            require(value["proof"] == ("worker_result" if phase == "verified" else "no_effect"))
            allowed.add("proof")
    require(value.keys() <= allowed)


def saved_checkpoint(issue):
    metadata = issue["metadata"]
    require(all(k == KEY or not k.startswith("lantern.checkpoint.") for k in metadata))
    if KEY in metadata:
        validate(metadata[KEY], issue)
        return metadata[KEY]
    return None


def transition(old, new):
    if not old or old["phase"] in ("verified", "cancelled"):
        require(new["step"] == (old["step"] + 1 if old else 1))
        require(new["effect"] == "none" or new["phase"] == "intent")
        require(not old or old["effect_id"] != new["effect_id"])
        return
    phases = {"intent": ("received", "cancelled"), "received": ("verified",)}
    require(new["phase"] in phases[old["phase"]])
    for key in BASE.union(OPTIONAL, {"executor"}) - {"phase", "next"}:
        require(old.get(key) == new.get(key))


def outcome(state, won=False):
    return {"state": state, "new_intent": won}


def checkpoint(state: Path, ref: str, revision: int, value: dict) -> dict:
    try:
        require(short_ref(ref) and positive(revision))
        kata = client(state)
        reply = show(kata, ref, value["issue_uid"])
        issue = reply["issue"]
        validate(value, issue)
        old = saved_checkpoint(issue)
        _, task = registration(field.acceptance_state(state)["tasks"], kata, issue)
        require(task and issue["status"] == "open")
        require(claim_state(kata, reply, kata.read("whoami")["actor"]) == "active")
        if old == value:
            return outcome("recorded")
        if issue["revision"] != revision:
            return outcome("conflict")
        transition(old, value)
        canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    except UNAVAILABLE:
        return outcome("unknown")

    # After a lost reply the record cannot distinguish our write from a
    # competing identical write. Only a direct, changed CAS may win.
    try:
        result = kata.read("meta", "set", ref, KEY, canonical, "--json-value", "--if-match", str(revision))
        updated = result["issue"]
        if (result["changed"] is True and updated["revision"] == revision + 1 and updated["short_id"] == ref
                and updated["project_uid"] == kata.project_uid and updated["uid"] == issue["uid"]
                and saved_checkpoint(updated) == value):
            return outcome("recorded", value["phase"] == "intent")
    except UNAVAILABLE:
        pass
    try:
        fresh = client(state)
        require(fresh.project_uid == kata.project_uid)
        stored = saved_checkpoint(show(fresh, ref, issue["uid"])["issue"])
        return outcome("recorded" if stored == value else "conflict")
    except UNAVAILABLE:
        return outcome("unknown")
