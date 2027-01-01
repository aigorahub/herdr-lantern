"""Check the pull requests linked from an assignment and its direct children."""
import json
import re
import subprocess
from collections import Counter

import desktop
import field_status as field
from kata_runtime import (
    Kata,
    executable,
    issues_by_uid,
    project_binding,
    read_settings,
    tracked_issue,
    work_metadata,
)

CHANGES = {"merged": "merged", "closed": "closed without merging", "open": "reopened"}


def lookup(url):
    # gh can select enterprise credentials based on the host in the supplied URL.
    if not re.fullmatch(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*", url):
        raise ValueError("not a github.com PR link")
    pr = json.loads(desktop.run([executable("gh"), "pr", "view", url, "--json", "url,state,isDraft,headRefOid"]))
    if (not isinstance(pr, dict) or str(pr.get("url")).lower() != url.lower()
            or pr.get("state") not in ("OPEN", "CLOSED", "MERGED") or type(pr.get("isDraft")) is not bool
            or not isinstance(pr.get("headRefOid"), str) or not re.fullmatch("[0-9a-fA-F]{40}", pr["headRefOid"])):
        raise ValueError("unexpected reply from GitHub")
    return {"state": pr["state"].lower(), "draft": pr["isDraft"], "head": pr["headRefOid"]}


def changes(pr, previous, saved):
    if not isinstance(previous, dict) or not all(key in previous for key in pr):
        changed = any(value in CHANGES and value != pr["state"] for value in saved)
        label = CHANGES[pr["state"]] if changed else "first check"
        detail = label if changed else pr["state"]
        return label, "first check: " + detail + (", draft" if pr["draft"] else "")
    parts = []
    if previous["state"] != pr["state"]:
        parts.append(CHANGES[pr["state"]])
    if previous["head"] != pr["head"]:
        parts.append("new commit")
    if previous["draft"] != pr["draft"]:
        parts.append("back to draft" if pr["draft"] else "ready for review")
    return (parts[0], ", ".join(parts)) if parts else ("unchanged", "")


def check(conf, state, ref, apply):
    config = read_settings(conf)
    project = config.get("HELPER_KATA_PROJECT", "")
    if config.get("HELPER_KATA_RUNTIME") != "lantern" or not project.strip():
        raise RuntimeError("PR checks need Kata record mode. Run lantern-app kata on --project NAME.")
    binding = project_binding(state, config)

    def assignment():
        kata = Kata.local(project, 15)
        reply = tracked_issue(kata, ref, binding)
        children = reply.get("children") or []
        if not isinstance(children, list) or not all(isinstance(child, dict) for child in children):
            raise ValueError("Kata sent an invalid list of child issues")
        local = [child for child in children if child.get("project_uid") == binding]
        issues = issues_by_uid({"issues": [reply["issue"], *local]}, kata)
        return kata, reply["issue"]["uid"], issues, len(children) - len(local)

    _, parent, children, foreign = assignment()
    groups = {}
    for uid, child in children.items():
        url = work_metadata(child)[0].get("work.pr_url")
        if url is not None:
            groups.setdefault(str(url), []).append(uid)
    path = state / "kata-prs.json"
    previous = desktop.read_state(path)
    verified, errors = {}, {}
    for url in groups:
        try:
            verified[url] = lookup(url)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            errors[url] = field.kata_text(exc)

    kata, current, latest, _ = assignment()
    if current != parent:
        raise ValueError("Kata assignment changed during the check")
    changed, first, unavailable = [], [], []
    skipped, stale, saved, failed = [], [], [], []
    counts = Counter()
    for url, uids in groups.items():
        issues = []
        for uid in uids:
            child = latest.get(uid)
            if not child or str(work_metadata(child)[0].get("work.pr_url")) != url:
                skipped.append(children[uid]["short_id"])
            else:
                issues.append(child)
        if not issues:
            counts["skipped"] += 1
            verified.pop(url, None)
            continue
        refs = ", ".join(child["short_id"] for child in issues)
        states = [work_metadata(child)[0].get("work.pr_state") for child in issues]
        states = [value if isinstance(value, str) else "" for value in states]
        if url in errors:
            label, rows = "unavailable", unavailable
            status = ", ".join(dict.fromkeys(field.kata_text(value) or "unknown" for value in states))
            detail = f"unavailable: {errors[url]} · Kata says {status}, not verified"
        else:
            pr = verified[url]
            label, detail = changes(pr, previous.get(url), states)
            rows = first if label == "first check" else changed
            for child, value in zip(issues, states):
                if value == pr["state"]:
                    continue
                short = child["short_id"]
                if not apply:
                    stale.append(short)
                    continue
                revision = children[child["uid"]].get("revision")
                if type(revision) is not int or revision < 1 or not re.fullmatch(r"[a-z0-9]{4,}", short):
                    failed.append(short)
                    continue
                try:
                    kata.read("meta", "set", short, "work.pr_state", pr["state"], "--if-match", str(revision))
                    saved.append(f"{short} {pr['state']}")
                except (ValueError, OSError, subprocess.SubprocessError):
                    failed.append(short)
        counts[label] += 1
        if detail:
            title = field.kata_text(issues[0]["title"])
            rows.append(f"{refs}  {title} · {detail} · {field.kata_text(url, None)}")

    lines = changed + first + unavailable
    if not groups:
        lines.append(f"No linked PRs under {ref}")
    if foreign:
        noun = "child" if foreign == 1 else "children"
        lines.append(f"{foreign} {noun} in another Kata project, not checked")
    for note, values in (("Link changed during the check, skipped", skipped),
                         ("Kata does not match GitHub for", stale), ("Saved to Kata", saved),
                         ("Not saved, run again", failed)):
        if values:
            lines.append(note + ": " + ", ".join(values))
    if counts:
        order = [*CHANGES.values(), "new commit", "ready for review", "back to draft",
                 "first check", "unchanged", "unavailable", "skipped"]
        lines.append(", ".join(f"{counts[key]} {key}" for key in order if counts[key]))
    desktop.kata_print("\n".join(lines))
    if verified:
        current = desktop.read_state(path)
        field.write_json(path, {**current, **{url: pr for url, pr in verified.items()
                                              if current.get(url) == previous.get(url)}})
