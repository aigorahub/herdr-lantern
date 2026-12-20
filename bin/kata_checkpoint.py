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
CLOSE_REASONS = ("done", "wontfix", "duplicate", "superseded", "audit-no-change")
DISPLAY_KINDS = ("commit", "pr", "test", "reviewed-paths", "external", "confirmed", "attachment", "file",
                 "no-change-audit", "duplicate-of", "superseded-by", "refuted")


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
    return field.parse_schedule_time(value)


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


def readiness(ready, issue):
    if ready is None:
        return None
    candidate = ready.get(issue["uid"])
    if candidate is None:
        return False
    if (candidate.get("project_uid") != issue["project_uid"] or candidate["short_id"] != issue["short_id"]
            or candidate.get("status") != "open" or issue["status"] != "open"
            or not positive(candidate.get("revision")) or candidate["revision"] != issue["revision"]
            or type(candidate.get("blocked", False)) is not bool):
        return None
    return not candidate.get("blocked")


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
                row["closed_reason"] = reason if reason in CLOSE_REASONS else "other"
                row["evidence"] = sorted({e["type"] for e in reply.get("close_evidence", [])
                                          if isinstance(e, dict) and e.get("type") in DISPLAY_KINDS})
                holds.append("closed")
            if key in pending:
                holds.append("inbox_pending")
            if metadata.get("work.attention") in ("needs-human", "stuck"):
                row["attention"] = metadata["work.attention"]
                holds.append(row["attention"])
            row["ready"] = readiness(ready, issue)
            if row["ready"] is None:
                holds.append("ready_unknown")
            elif not row["ready"] and issue["status"] == "open":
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
                if saved:
                    if saved["item"]:
                        if observation is None:
                            holds.append("forge_unknown")
                        else:
                            comparison = compare(saved, observation)
                            holds.extend(comparison)
                            if not {"identity_unknown", "identity_changed"}.intersection(comparison):
                                row["observed"] = projection(observation)
                    holds.extend(dependencies(kata, saved, reply))
            current = show(kata, key, uid)
            if current["issue"]["revision"] != issue["revision"]:
                row["ready"] = None
                holds.append("revision_changed")
            elif current.get("links") != reply.get("links"):
                holds.append("links_changed")
            row["claim"] = claim_state(kata, current, actor)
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
    if len(args) == 3 and args[0] == "recover" and short_ref(args[1]) and args[2] == "--forge-stdin":
        return recover(state, args[1], read_input())
    if len(args) == 2 and args[0] == "recover" and short_ref(args[1]):
        return recover(state, args[1])
    if (len(args) == 4 and args[0] == "checkpoint" and short_ref(args[1])
            and args[2] == "--if-match" and re.fullmatch("[1-9][0-9]{0,18}", args[3])):
        return checkpoint(state, args[1], int(args[3]), read_input())
    raise ValueError("Usage: lantern-app kata recover [REF [--forge-stdin]] | checkpoint REF --if-match REV")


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
    return (isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", value))
            and bool(value.strip("0")))


def external_id(value):
    return (isinstance(value, str) and value.isprintable() and 0 < len(value.encode("utf-8")) <= 256
            and not any(c.isspace() for c in value) and not value.startswith(("/", "~", "../"))
            and "\\" not in value and "://" not in value and "/../" not in value)


CI = ("success", "failure", "failed", "error", "pending", "cancelled", "skipped", "unknown", "neutral")
BASE = {"project_uid", "issue_uid", "requires", "role", "step", "effect", "effect_id", "phase", "next", "item"}
OPTIONAL = {"checked_head", "detail_fetched_at", "ci_status"}


def validate_item(item):
    host, provider = item["platform_host"], item["provider"]
    require(provider in ("github", "gitlab", "bitbucket", "forgejo", "gitea"))
    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}(?::[0-9]{1,5})?", host))
    require(item["type"] in ("pr", "issue") and positive(item["number"]))
    require(token(item["name"]) and len(item["owner"]) <= 255 and all(token(p) for p in item["owner"].split("/")))
    require(external_id(item["platform_external_id"]))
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
        require(isinstance(metadata[KEY], dict))
        value = metadata[KEY].copy()
        prior = value.pop("prior_effect_ids", [])
        validate(value, issue)
        require(isinstance(prior, list) and len(prior) == value["step"] - 1 and all(map(token, prior)))
        require(len(set(prior)) == len(prior) and value["effect_id"] not in prior)
        return value
    return None


def transition(old, new):
    if not old or old["phase"] in ("verified", "cancelled"):
        require(new["step"] == (old["step"] + 1 if old else 1))
        require(new["effect"] == "none" or new["phase"] == "intent")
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
        # Carry the replay guard through the same CAS as the new intent. The
        # caller cannot supply or truncate it, even after a manager restart.
        prior = issue["metadata"].get(KEY, {}).get("prior_effect_ids", [])
        if old and old["step"] != value["step"]:
            prior = [*prior, old["effect_id"]]
        require(value["effect_id"] not in prior)
        record = dict(value, prior_effect_ids=prior) if prior else value
        canonical = json.dumps(record, sort_keys=True, separators=(",", ":"))
    except UNAVAILABLE:
        return outcome("unknown")

    # After a lost reply the record cannot distinguish our write from a
    # competing identical write. Only a direct, changed CAS may win.
    try:
        result = kata.read("meta", "set", issue["uid"], KEY, canonical, "--json-value", "--if-match", str(revision))
        updated = result["issue"]
        if (result["changed"] is True and updated["revision"] == revision + 1 and updated["short_id"] == ref
                and updated["project_uid"] == kata.project_uid and updated["uid"] == issue["uid"]
                and saved_checkpoint(updated) == value and updated["metadata"][KEY] == record):
            return outcome("recorded", value["phase"] == "intent")
    except UNAVAILABLE:
        pass
    try:
        fresh = client(state)
        require(fresh.project_uid == kata.project_uid)
        stored = show(fresh, ref, issue["uid"])["issue"]
        saved_checkpoint(stored)
        return outcome("recorded" if stored["metadata"].get(KEY) == record else "conflict")
    except UNAVAILABLE:
        return outcome("unknown")


def item_identity(item):
    return (item["provider"], item["platform_host"], item.get("platform_repo_id"),
            item.get("bitbucket_repository_uuid"), item["type"], item["number"], item["platform_external_id"])


def projection(observation):
    cache = observation.get("cache")
    pull = observation.get("pull_status")
    cache = cache if isinstance(cache, dict) else {}
    pull = pull if isinstance(pull, dict) else {}
    state = observation["item"].get("state")
    timestamp = cache.get("detail_fetched_at")
    try:
        time_value(timestamp)
    except UNAVAILABLE:
        timestamp = None
    return {
        "state": state if state in ("open", "closed", "merged") else None,
        "head_sha": pull.get("head_sha") if valid_sha(pull.get("head_sha")) else None,
        "ci_status": pull.get("ci_status") if pull.get("ci_status") in CI else None,
        "detail_loaded": cache.get("detail_loaded") is True,
        "detail_fetched_at": timestamp,
    }


def compare(saved: dict, observation: dict) -> list[str]:
    try:
        target = saved["item"]
        validate_item(target)
        item = {k: observation["item"][k] for k in (
            "type", "number", "provider", "platform_host", "owner", "name")}
        item["platform_external_id"] = observation["platform_external_id"]
        for key in ("platform_repo_id", "bitbucket_repository_uuid"):
            if key in observation["item"]:
                item[key] = observation["item"][key]
        # Forge serializes the numeric zero alongside a Cloud UUID.
        if "bitbucket_repository_uuid" in item and type(item.get("platform_repo_id")) is int and item["platform_repo_id"] == 0:
            del item["platform_repo_id"]
        validate_item(item)
    except UNAVAILABLE:
        return ["identity_unknown"]
    if item_identity(item) != item_identity(target):
        return ["identity_changed"]
    holds = []
    current = projection(observation)
    timestamp = current["detail_fetched_at"]
    previous = saved.get("detail_fetched_at")
    if (not current["detail_loaded"] or not previous or not timestamp
            or time_value(timestamp) < time_value(previous)):
        holds.append("cache_unknown")
    elif time_value(timestamp) == time_value(previous):
        holds.append("cache_unchanged")
    if current["state"] != "open":
        holds.append("item_closed" if current["state"] else "state_unknown")
    if item["type"] == "pr":
        if not current["head_sha"] or not valid_sha(saved.get("checked_head")):
            holds.append("head_unknown")
        elif current["head_sha"] != saved["checked_head"]:
            holds.append("head_changed")
        if current["ci_status"] in ("failure", "failed", "error"):
            holds.append("ci_failed")
        elif current["ci_status"] != "success":
            holds.append("ci_pending" if current["ci_status"] == "pending" else "ci_unknown")
    return holds


def populated(value):
    return isinstance(value, str) and bool(value.strip())


def check_evidence(reply):
    entries = reply["close_evidence"]
    require(token(reply["close_event_uid"]) and isinstance(entries, list) and entries)
    verification = reply.get("verification", {})
    require(isinstance(verification, dict))
    if "verification" in reply:
        require(verification["open_refutations"] == [] and type(verification["required"]) is bool)
    confirmed = {v["comment"] for v in verification.get("confirmed", []) if positive(v["confirmations"])}
    fields = {"commit": "sha", "pr": "url", "test": "command", "external": "account", "attachment": "attachment_id"}
    cited = False
    for entry in entries:
        kind = entry["type"]
        if kind == "confirmed":
            require(populated(entry["comment"]) and entry["comment"] in confirmed)
            cited = True
        elif kind == "reviewed-paths":
            paths = entry["paths"]
            require(isinstance(paths, list) and paths and all(map(populated, paths)))
        elif kind == "file":
            require(all(populated(entry["file"][k]) for k in ("source", "path")))
        else:
            require(populated(entry[fields[kind]]))
    if verification.get("required") or reply["issue"]["metadata"].get("verify.required"):
        require(cited)


def prerequisite(kata, expected, peer):
    # Another project's route hint is usable only with the approved UID.
    if expected["project_uid"] != kata.project_uid:
        kata = runtime.Kata.local(peer["project"], kata.remaining(), expected["project_uid"])
    reply = kata.read("show", expected["issue_uid"])
    issue = reply["issue"]
    require(issue["uid"] == expected["issue_uid"] and issue["project_uid"] == expected["project_uid"])
    if issue["status"] == "open":
        return "dependency_blocked"
    require(issue["status"] == "closed" and populated(issue["closed_reason"]))
    if issue["closed_reason"] != "done":
        return "dependency_rejected"
    check_evidence(reply)
    return None


def dependencies(kata, saved, reply):
    try:
        links = reply["links"]
        require(isinstance(links, list))
        peers = {}
        for link in links:
            if link["type"] == "blocks" and link["to"]["uid"] == saved["issue_uid"]:
                uid = link["from"]["uid"]
                if uid in peers:
                    return ["links_changed"]
                peers[uid] = link["from"]
        if set(peers) != {d["issue_uid"] for d in saved["requires"]}:
            return ["links_changed"]
        holds = set()
        for dep in saved["requires"]:
            reason = prerequisite(kata, dep, peers[dep["issue_uid"]])
            if reason:
                holds.add(reason)
        return sorted(holds)
    except UNAVAILABLE:
        return ["dependency_unknown"]
