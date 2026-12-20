#!/usr/bin/env python3
"""Project a manager's verified mailbox reports and cached Forge PR evidence."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from uuid import UUID

from team_mailbox import PROTOCOL, MailboxError, actor_identity, encode, string


def require(condition, field):
    if not condition:
        raise MailboxError("invalid_" + field)


def array(value, field):
    require(isinstance(value, list), field)
    return value


def opaque(value, field):
    require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value), field)
    return value


def sha(value):
    if (
        isinstance(value, str)
        and re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", value)
        and int(value, 16)
    ):
        return value.lower()
    return ""


def digest(value):
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


def external_id(value):
    return (
        isinstance(value, str)
        and value.isprintable()
        and 0 < len(value.encode("utf-8")) <= 256
        and not any(c.isspace() for c in value)
        and not value.startswith(("/", "~", "../"))
        and "\\" not in value
        and "://" not in value
        and "/../" not in value
    )


def target(item):
    """Project stable identity only. Never copy a repository path, title or body."""
    provider = item.get("provider")
    host = item.get("platform_host")
    repo = item.get("platform_repo_id", 0)
    uuid = item.get("bitbucket_repository_uuid")
    number = item.get("number")
    external = item.get("platform_external_id")
    if not (
        item.get("type", "pr") == "pr"
        and provider in ("github", "gitlab", "forgejo", "gitea", "bitbucket")
        and isinstance(host, str)
        and re.fullmatch(r"[a-zA-Z0-9.\[\]:_-]+", host)
        and type(number) is int
        and number > 0
        and type(repo) is int
        and external_id(external)
    ):
        return None
    result = {"provider": provider, "platform_host": host, "number": number, "platform_external_id": external}
    if (provider, host) == ("bitbucket", "bitbucket.org"):
        try:
            key = UUID(uuid) if isinstance(uuid, str) else None
        except ValueError:
            return None
        if repo != 0 or not key or not key.int:
            return None
        result["bitbucket_repository_uuid"] = str(key)
    elif repo > 0 and uuid in (None, ""):
        result["platform_repo_id"] = repo
    else:
        return None
    return result


def observations(snapshot, assignment, expected, problems):
    item = snapshot.get("item", {})
    observed = target(dict(item, platform_external_id=snapshot.get("platform_external_id")))
    if not expected or item.get("type") != "pr" or observed != expected:
        problems.add("target")
        return "", {}

    head = sha(snapshot.get("pull_status", {}).get("head_sha"))
    if not head or head != sha(assignment.get("head_sha")):
        problems.add("head")
    cache = snapshot.get("cache", {})
    try:
        dated = datetime.fromisoformat(cache.get("detail_fetched_at", "").replace("Z", "+00:00")).tzinfo
    except ValueError:
        dated = None
    if not dated or cache.get("detail_loaded") is not True or assignment.get("cache_current") is not True:
        problems.add("cache")

    evidence = snapshot.get("review_evidence", {})
    if (
        evidence.get("read_supported") is not True
        or evidence.get("incomplete") is not False
        or "threads" not in evidence
    ):
        problems.add("evidence")
    threads = {}
    for row in array(evidence.get("threads", []), "threads"):
        key = opaque(row.get("id"), "thread_id")
        original = sha(row.get("diff_head_sha"))
        revision = "unknown"
        if original and len(original) == len(head):
            revision = "current" if original == head else "stale"
        if revision == "unknown" or revision != row.get("revision") or key in threads:
            problems.add("thread")
        require(type(row.get("resolved")) is bool, "resolved")
        threads[key] = {"id": key, "diff_head_sha": original, "revision": revision, "resolved": row["resolved"]}
    return head, threads


def request_index(assignment, problems):
    reviewers = assignment["reviewers"]
    require(isinstance(reviewers, dict) and assignment["driver_id"] not in reviewers, "reviewers")
    for actor, alias in reviewers.items():
        string(actor, "reviewer")
        require(opaque(alias, "alias") != "driver", "alias")
    require(len(set(reviewers.values())) == len(reviewers), "alias")

    requests = {}
    rounds = {}
    previous = 0
    for request in array(assignment["requests"], "requests"):
        key = string(request["id"], "request_id")
        number = request["round"]
        require(type(number) is int and number >= max(1, previous), "round")
        require(
            key not in requests and request["scope"] in ("full", "delta") and sha(request["head_sha"]),
            "request",
        )
        actor = string(request["reviewer"], "reviewer")
        if actor not in reviewers:
            problems.add("reviewers")
        else:
            slot = (reviewers[actor], number)
            require(slot not in rounds, "duplicate_request")
            rounds[slot] = request
        requests[key] = request
        previous = number
    return requests, rounds


def from_message(message, assignment, requests, expected, threads, problems):
    kind = message.get("kind")
    if kind not in ("review_result", "progress"):
        return None
    body = message["body"]
    claim = kind == "progress"
    if claim and "claimed_fixes" not in body:
        return None

    require(type(message.get("schema_version")) is int and message["schema_version"] == PROTOCOL, "protocol")
    sender = actor_identity(message["sender"])
    actor = sender["actor_id"]
    if (
        not expected
        or target(body["target"]) != expected
        or any(message.get(k) != assignment[k] for k in ("run_id", "task_id", "recipient"))
        or any(sender.get(k) != assignment[k] for k in ("run_id", "server_id", "generation"))
        or assignment["task_id"] not in sender["task_ids"]
        or assignment["recipient"] not in sender["peers"]
        or message.get("status") != "claimed"
        or not re.fullmatch("[a-f0-9]{48}", message.get("receipt", ""))
    ):
        problems.add("message_scope")
        return None

    head = sha(body.get("head_sha"))
    ref = digest([assignment["run_id"], assignment["task_id"], string(message["message_id"], "message_id")])
    if claim:
        if not head or sender["role"] != "driver" or actor != assignment["driver_id"]:
            problems.add("driver")
            return None
        findings = [
            {"id": opaque(key, "finding_id"), "verdict": "claimed"}
            for key in array(body["claimed_fixes"], "claimed_fixes")
        ]
        return {
            "ref": ref,
            "target": expected,
            "head_sha": head,
            "reviewer": "driver",
            "round": 0,
            "scope": "claim",
            "complete": False,
            "findings": findings,
        }, None

    request = requests.get(message.get("correlation_id"))
    alias = assignment["reviewers"].get(actor)
    if (
        not request
        or not alias
        or sender["role"] != "reviewer"
        or actor != request["reviewer"]
        or head != sha(request["head_sha"])
    ):
        problems.add("request")
        return None
    require(type(body.get("complete")) is bool, "complete")
    findings = []
    for finding in array(body["findings"], "findings"):
        require(finding.get("verdict") in ("open", "fixed"), "verdict")
        clean = {"id": opaque(finding.get("id"), "finding_id"), "verdict": finding["verdict"]}
        if "thread_id" in finding:
            key = opaque(finding["thread_id"], "thread_id")
            clean.update(thread_id=key, diff_head_sha=threads.get(key, {}).get("diff_head_sha", ""))
        findings.append(clean)
    return {
        "ref": ref,
        "target": expected,
        "head_sha": head,
        "reviewer": alias,
        "round": request["round"],
        "scope": request["scope"],
        "complete": body["complete"],
        "findings": findings,
    }, request


def collect(assignment, records, messages, expected, threads, problems):
    requests, rounds = request_index(assignment, problems)
    scope = {
        k: string(assignment[k], k)
        for k in ("run_id", "task_id", "recipient", "server_id", "generation", "driver_id")
    }
    for field in ("project_uid", "issue_uid", "hub_id"):
        if assignment.get(field):
            scope[field] = string(assignment[field], field)
        else:
            problems.add("binding")
    scope["reviewers"] = assignment["reviewers"]
    approved = assignment.get("bindings", {})
    require(isinstance(approved, dict), "bindings")
    known = set()
    reports = {}
    bindings = {}
    conflicts = set()

    def add(report, request, replay):
        ref = report["ref"]
        require(isinstance(ref, str) and re.fullmatch("[0-9a-f]{64}", ref), "ref")
        for finding in array(report["findings"], "findings"):
            known.add(opaque(finding["id"], "finding_id"))
        # Only the manager holds these fingerprints. A reference identifies
        # a message but cannot authenticate a verdict or its request on replay.
        binding = digest([scope, request, report])
        if (replay or ref in approved) and (report["target"] != expected or approved.get(ref) != binding):
            problems.add("binding")
            return
        if ref in conflicts or (ref in bindings and bindings[ref] != binding):
            conflicts.add(ref)
            bindings.pop(ref, None)
            reports.pop(ref, None)
            problems.add("reference_conflict")
            return
        reports[ref] = report
        bindings[ref] = binding

    for record in records:
        request = None
        if record["scope"] != "claim":
            request = rounds.get((record["reviewer"], record["round"]))
            if not request:
                problems.add("request")
        add(record, request, True)
    for message in messages:
        result = from_message(message, assignment, requests, expected, threads, problems)
        if result:
            add(*result, False)
    if set(approved) - set(bindings):
        problems.add("missing_record")
    return known, [reports[key] for key in sorted(reports)], bindings


def finding_state(votes, reviewers):
    if not votes:
        return "needs_review"
    last = max(votes)
    if len({verdict for _, verdict, _ in votes[last]}) > 1:
        return "unknown"
    if any(verdict == "open" for _, verdict, _ in votes[last]):
        return "unresolved"
    confirmed = set()
    for number in sorted(votes, reverse=True):
        if any(verdict == "open" for _, verdict, _ in votes[number]):
            break
        confirmed.update(alias for alias, _, complete in votes[number] if complete)
    return "fixed" if confirmed == reviewers else "needs_review"


def review_status(snapshot: dict, assignment: dict, records: list[dict], messages: list[dict]) -> dict:
    problems = set()
    expected = target(assignment["target"])
    head, threads = observations(snapshot, assignment, expected, problems)
    known, reports, bindings = collect(
        assignment, array(records, "records"), array(messages, "messages"), expected, threads, problems
    )
    reviewers = set(assignment["reviewers"].values())
    if not reviewers:
        problems.add("reviewers")
    result = {
        "head_sha": head,
        "records": reports,
        "bindings": bindings,
        "open_threads": [row for _, row in sorted(threads.items()) if not row["resolved"]],
        "unresolved": [],
        "fixed": [],
        "needs_review": [],
        "unknown": [],
    }
    full = set()
    votes = defaultdict(lambda: defaultdict(list))
    links = defaultdict(set)
    for report in reports:
        current = report["head_sha"] == head
        if current and report["complete"] and report["scope"] == "full":
            full.add(report["reviewer"])
        for finding in report["findings"]:
            key = finding["id"]
            if "thread_id" in finding:
                links[key].add((finding["thread_id"], finding["diff_head_sha"]))
            if current and finding["verdict"] != "claimed":
                votes[key][report["round"]].append((report["reviewer"], finding["verdict"], report["complete"]))

    for key in sorted(known):
        lost = len(links[key]) > 1 or any(
            not original or threads.get(thread, {}).get("diff_head_sha") != original
            for thread, original in links[key]
        )
        state = "unknown" if problems or lost else finding_state(votes[key], reviewers)
        result[state].append(key)
    result["review"] = "observed" if full == reviewers else "needed"
    if problems or result["unknown"]:
        result["review"] = "unknown"
    result["problems"] = sorted(problems)
    return result


def unique(items):
    value = dict(items)
    require(len(value) == len(items), "duplicate_key")
    return value


def invalid_number(_):
    raise MailboxError("invalid_number")


def main():
    try:
        data = json.load(sys.stdin.buffer, object_pairs_hook=unique, parse_constant=invalid_number)
        require(
            isinstance(data, dict) and set(data) == {"snapshot", "assignment", "records", "messages"}, "input"
        )
        result = review_status(**data)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        code = str(error) if isinstance(error, MailboxError) else "invalid_input"
        print(encode({"error": code}))
        return 2
    print(encode(result, ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
