"""Local plan corrections for registered Kata assignments."""
import argparse
import json
import re
import subprocess
from pathlib import Path

import desktop
import field_status as field
import kata_runtime as runtime
from codex_resets import seat_identity
from desktop import kata_print

GROUPS = {"awaiting": "Awaiting reply", "covered": "Already covered", "changing": "Changing code",
          "review": "Needs review", "held": "Not sent", "uncertain": "delivery uncertain, ask before resending"}


def agent(terminal):
    if not terminal or "/" in terminal or terminal.startswith("-"):
        return None
    try:
        term = json.loads(desktop.run([runtime.executable("hc"), "get", "--json", terminal], timeout=2))
        if (term["address"] == terminal and term["state"] == "live"
                and type(term["created_ms"]) is int and not desktop.bridge(term)):
            return [terminal, *seat_identity(term)]
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError, OverflowError, subprocess.SubprocessError):
        return None


def registration(data, project, uid):
    generation = data.get("kata_latest", {}).get(project, {}).get(uid)
    return next(((pane, task.get("agent")) for pane, task in data["tasks"].items()
                 if (task.get("generation") == generation if generation else
                     (task.get("project_uid"), task.get("issue_uid")) == (project, uid))), ("", None))


def effective_state(entry, pane, seat, live):
    if not entry:
        return "held"
    status = entry["state"]
    if status in ("awaiting", "uncertain", "changing", "review") and (
            not pane or seat and seat != entry["agent"] or live and live != seat):
        return "held"
    return status


def message(rev, ref, text):
    return (f"Plan correction {rev} for {ref}\n{text}\n"
            f"Do not stop work or end your turn just to answer. In your next update include one line: "
            f"`Correction {rev} {ref}: already covered`, `changing code` or `needs review`.")


def show(registrations, project, children, records):
    groups = {key: [] for key in GROUPS}
    for uid, issue in children.items():
        ref = issue["short_id"]
        pane, seat = registration(registrations, project, uid)
        live = agent(seat[0]) if seat else None
        label = "no agent" if not pane else "agent not verified, register again"
        if live:
            label = "agent present" if live == seat else "agent replaced, not sent"
        kata_print(f'{ref} {field.kata_text(issue["title"])}  {pane + " " if pane else ""}{label}')
        for rev, entry in records.get(uid, {}).items():
            status = effective_state(entry, pane, seat, live)
            line = f'  {ref} {rev} {entry["reason"]}'.rstrip()
            if status == "held" or not live:
                line += "\n  " + entry["text"].replace("\n", "\n  ")
            groups[status].append(line)
    for status, lines in groups.items():
        if lines:
            kata_print("\n".join([GROUPS[status], *lines]))


def send(path, project, uid, ref, rev, preview):
    _, kata, _ = runtime.chat(path.parent)
    issue = runtime.tracked_issue(kata, ref, project)["issue"]
    claimed = preview["agent"] and issue["uid"] == uid and runtime.holds_claim(kata, issue)
    with field.state_lock(path.parent):
        data = field.read_json(path, {})
        pending = data["pending"].get(uid, {})
        if pending.get(rev) != preview:
            return
        entry = pending.pop(rev)
        records = data["records"].setdefault(uid, {})
        old = records.get(rev)
        pane, seat = registration(field.acceptance_state(path.parent), project, uid)
        reason = ""
        if not seat:
            reason = "agent not verified, register again" if pane else "no agent, kept for the next brief"
        elif seat != entry["agent"]:
            reason = "agent replaced, not sent"
        elif not claimed:
            reason = "claim lapsed, not sent"
        elif not (live := agent(seat[0])):
            reason = "agent not verified, not sent"
        elif live != seat:
            reason = "agent replaced, not sent"
        elif not runtime.claim_live(issue):
            reason = "claim lapsed, not sent"
        entry.update(state="held" if reason else "uncertain", reason=reason)
        if not reason or not old or old["state"] == "held":
            records[rev] = entry
        field.write_json(path, data)
    if reason:
        return kata_print(f"{ref} {reason}")
    try:
        argv = [runtime.executable("hc"), "send", "--json", seat[0], message(rev, ref, entry["text"])]
        result = subprocess.run(desktop.native_command(argv), capture_output=True, timeout=75, check=False)
        reason = json.loads(result.stderr)["error"]["kind"] if result.returncode else ""
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return kata_print(f"{ref} {GROUPS['uncertain']}")
    if result.returncode and (reason not in runtime.SEND_REFUSALS or effective_state(old, pane, seat, live) == "uncertain"):
        return kata_print(f"{ref} {GROUPS['uncertain']} {field.kata_text(str(reason))}")
    status = "held" if result.returncode else "awaiting"
    with field.state_lock(path.parent):
        data = field.read_json(path, {})
        if data["records"][uid].get(rev) == entry:
            data["records"][uid][rev].update(state=status, reason=reason)
            field.write_json(path, data)
    kata_print(f"{ref} {GROUPS[status]} {reason}".rstrip())


def parse_args(args):
    parser = argparse.ArgumentParser(prog="lantern-app kata-correction", allow_abbrev=False)
    parser.add_argument("ref")
    parser.add_argument("--revision")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--file", type=Path)
    parser.add_argument("--to", action="extend", nargs="+", default=[])
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--again", action="store_true")
    action.add_argument("--send", action="store_true")
    action.add_argument("--reply", choices=("covered", "changing", "review", "awaiting"))
    opts = parser.parse_args(args)
    if not re.fullmatch("[a-z0-9]{4,}", opts.ref):
        raise ValueError("Expected a Kata ref")
    if len(args) > 1:
        if not opts.revision or not opts.revision.isprintable() or not opts.revision.strip():
            raise ValueError("Expected a printable revision")
        if opts.file:
            if bool(opts.to) == opts.all:
                raise ValueError("Select assignments with --to or --all")
        elif opts.all or opts.again or not (opts.send and opts.to or opts.reply and len(opts.to) == 1):
            raise ValueError("Send with --to REF ... or reply with --to REF")
    return opts


def command(state, args):
    opts = parse_args(args)
    rev = opts.revision
    _, kata, project = runtime.chat(state)
    reply = runtime.tracked_issue(kata, opts.ref, project)
    issue = reply["issue"]
    parent = issue["uid"]
    rows = [row for row in reply.get("children") or () if row["status"] == "open"]
    if not rows and "lantern-parent" not in (issue.get("labels") or ()):
        rows = [issue]
    children = {uid: row for uid, row in runtime.issues_by_uid({"issues": rows}, kata).items() if row["status"] == "open"}
    path = state / "kata-corrections.json"
    data = field.read_json(path, {"records": {}, "pending": {}})
    if (not rev or opts.reply) and parent in data["records"] and issue["status"] == "open":
        children[parent] = issue
    if not children and not opts.send:
        raise ValueError("No open child assignments")
    refs = {row["short_id"]: uid for uid, row in children.items()}
    missing = set(opts.to) - refs.keys()
    if (len(refs) != len(children) or (missing and not opts.send)
            or any(not re.fullmatch("[a-z0-9]{4,}", r) for r in refs.keys() | missing)):
        raise ValueError("Select open assignments from this group")
    if not rev:
        return show(field.acceptance_state(state), project, children, data["records"])
    selected = {ref: uid for ref, uid in refs.items() if opts.all or ref in opts.to}
    if opts.send:
        for ref in sorted(missing):
            kata_print(f"{ref} not an open assignment, skipped")
        for ref, uid in selected.items():
            preview = data["pending"].get(uid, {}).get(rev)
            if preview and preview["parent_uid"] == parent:
                send(path, project, uid, ref, rev, preview)
            else:
                kata_print(f"{ref} No pending preview")
        return
    if opts.file:
        text = opts.file.read_text(encoding="utf-8-sig").rstrip("\n")
        if not text.strip() or field.CONTROL.search(text.replace("\n", "").replace("\t", "")):
            raise ValueError("Expected printable correction text")
    with field.state_lock(state):
        data = field.read_json(path, {"records": {}, "pending": {}})
        records, pending = data["records"], data["pending"]
        registrations = field.acceptance_state(state)
        count = 0
        if opts.file:
            for entries in (*records.values(), *pending.values()):
                entry = entries.get(rev)
                if entry and entry["parent_uid"] == parent:
                    if entry["text"] != text:
                        raise ValueError("Use a new revision for different text")
                    if "state" not in entry:
                        del entries[rev]
        for ref, uid in selected.items():
            pane, seat = registration(registrations, project, uid)
            old = records.get(uid, {}).get(rev)
            live = agent(seat[0]) if opts.file and old and seat else None
            status = effective_state(old, pane, seat, live)
            previews = pending.setdefault(uid, {})
            if opts.reply:
                brief = opts.reply == "awaiting"
                sent = old and old["state"] != "held"
                if (not old or (not brief and not sent)
                        or brief and (not pane or sent and seat and seat == old["agent"])):
                    raise ValueError("Expected a sent correction or a registered brief")
                old.update(state=opts.reply, reason="", agent=seat if brief else old["agent"])
                previews.pop(rev, None)
                kata_print(f"{ref} {GROUPS[opts.reply]}")
            elif rev in previews or old and old["parent_uid"] != parent:
                raise ValueError("Revision belongs to another group")
            elif status != "held" and not (opts.again and status == "uncertain"):
                kata_print(f'{ref} skipped: {GROUPS[status]}')
            else:
                count += 1
                previews[rev] = {"parent_uid": parent, "text": text, "agent": seat}
                target = pane if seat else ("agent not verified, register again" if pane else "no agent")
                kata_print(f"{ref} {target}\n{message(rev, ref, text)}")
        field.write_json(path, data)
        if opts.file:
            kata_print(f"{count} selected, {len(children) - count} left alone")
