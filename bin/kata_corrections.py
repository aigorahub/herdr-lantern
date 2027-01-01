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
          "review": "Needs review", "held": "Not sent", "uncertain": "delivery uncertain, ask before resending",
          "preview": "previewed, not approved"}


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


def registration(state, project, uid):
    data = field.acceptance_state(state)
    generation = data.get("kata_latest", {}).get(project, {}).get(uid)
    return next(((pane, task.get("agent")) for pane, task in data["tasks"].items()
                 if generation and task.get("generation") == generation), ("", None))


def message(rev, ref, text):
    return (f"Plan correction {rev} for {ref}\n{text}\n"
            f"Do not stop work or end your turn just to answer. In your next update include one line: "
            f"`Correction {rev} {ref}: already covered`, `changing code` or `needs review`.")


def show(issue, pane, seat, entries):
    live = agent(seat[0]) if seat else None
    label = "no agent" if not pane else "agent not verified, register again"
    if seat:
        label = "agent present" if live == seat else "agent replaced, not sent"
    kata_print(f'{issue["short_id"]} {field.kata_text(issue["title"])}  {pane + " " if pane else ""}{label}')
    for rev, entry in entries.items():
        status = entry["state"]
        if status in ("awaiting", "uncertain", "changing") and (not live or live != seat or live != entry["agent"]):
            status = "held"
        kata_print(f'  {GROUPS[status]} {rev} {entry["reason"]}'.rstrip())
        if status == "held":
            kata_print("  " + entry["text"].replace("\n", "\n  "))


def send(state, path, project, issue, rev, preview):
    uid, ref = issue["uid"], issue["short_id"]
    with field.state_lock(state):
        records = field.read_json(path, {})
        entry = records.get(uid, {}).get(rev)
        if entry != preview:
            return
        pane, seat = registration(state, project, uid)
        if not runtime.claim_live(issue):
            reason = "claim lapsed, not sent"
        elif not pane:
            reason = "no agent, kept for the next brief"
        elif not seat:
            reason = "agent not verified, register again"
        elif seat != entry["agent"] or agent(seat[0]) != seat:
            reason = "agent replaced, not sent"
        else:
            reason = ""
        entry.pop("previous", None)
        entry.update(state="held" if reason else "uncertain", reason=reason)
        field.write_json(path, records)
    if reason:
        return kata_print(f"{ref} {reason}")
    status = "uncertain"
    try:
        argv = [runtime.executable("hc"), "send", "--json", seat[0], message(rev, ref, entry["text"])]
        result = subprocess.run(desktop.native_command(argv), capture_output=True, timeout=75, check=False)
        if not result.returncode:
            status = "awaiting"
        else:
            kind = json.loads(result.stderr)["error"]["kind"]
            if kind in runtime.SEND_REFUSALS:
                status, reason = "held", kind
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    with field.state_lock(state):
        records = field.read_json(path, {})
        if records[uid].get(rev) == entry:
            records[uid][rev].update(state=status, reason=reason)
            field.write_json(path, records)
    kata_print(f"{ref} {GROUPS[status]} {reason}".rstrip())


def parse(args):
    parser = argparse.ArgumentParser(prog="lantern-app kata-correction", allow_abbrev=False)
    parser.add_argument("ref")
    parser.add_argument("--revision")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--file", type=Path)
    parser.add_argument("--to", nargs="+", default=[])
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
        elif opts.all or opts.again or not (opts.send and not opts.to or opts.reply and len(opts.to) == 1):
            raise ValueError("Expected a preview, send or reply")
    return opts


def command(state, args):
    opts = parse(args)
    rev = opts.revision
    _, kata, project = runtime.chat(state)
    reply = runtime.tracked_issue(kata, opts.ref, project)
    parent = reply["issue"]["uid"]
    rows = runtime.issues_by_uid({"issues": reply.get("children") or [reply["issue"]]}, kata)
    children = {uid: row for uid, row in rows.items() if row["status"] == "open"}
    if any(not re.fullmatch("[a-z0-9]{4,}", row["short_id"]) for row in children.values()):
        raise ValueError("Invalid assignment ref")
    refs = {row["short_id"]: uid for uid, row in children.items()}
    if len(refs) != len(children) or not set(opts.to) <= refs.keys():
        raise ValueError("Select open assignments from this group")
    selected = [uid for ref, uid in refs.items() if opts.all or ref in opts.to]
    path = state / "kata-corrections.json"
    if not rev or opts.send:
        records = field.read_json(path, {})
        if not rev:
            for uid, row in children.items():
                show(row, *registration(state, project, uid), records.get(uid, {}))
            return
        pending = [(uid, entries[rev]) for uid, entries in records.items() if uid in children and rev in entries
                   and entries[rev]["parent_uid"] == parent and entries[rev]["state"] == "preview"]
        if not pending:
            kata_print("No pending preview for open assignments")
        for uid, preview in pending:
            send(state, path, project, children[uid], rev, preview)
        return
    if opts.file:
        text = opts.file.read_text(encoding="utf-8").rstrip("\n")
        if not text.strip() or not text.replace("\n", "").isprintable():
            raise ValueError("Expected printable correction text")
    with field.state_lock(state):
        records = field.read_json(path, {})
        eligible = ("held", "awaiting", "uncertain") if opts.again else ("held",)
        count = 0
        if opts.file:
            # Dropping a retry from the selection must restore the original delivery.
            for entries in records.values():
                entry = entries.get(rev)
                if not entry or entry["parent_uid"] != parent:
                    continue
                if entry["text"] != text:
                    raise ValueError("Use a new revision for different text")
                if entry["state"] == "preview":
                    del entries[rev]
                    if "previous" in entry:
                        entries[rev] = entry["previous"]
        for uid in selected:
            ref = children[uid]["short_id"]
            pane, seat = registration(state, project, uid)
            entries = records.setdefault(uid, {})
            old = entries.get(rev)
            if old and old["parent_uid"] != parent:
                raise ValueError("Revision belongs to another group")
            if opts.reply:
                if (not old or old["state"] == "preview" or (opts.reply == "awaiting" and not seat)
                        or (old["state"] == "held" and opts.reply != "awaiting")):
                    raise ValueError("Expected a sent correction or a registered brief")
                if opts.reply == "awaiting":
                    old["agent"] = seat
                old.update(state=opts.reply, reason="")
                kata_print(f"{ref} {GROUPS[opts.reply]}")
            elif old and old["state"] not in eligible:
                kata_print(f'{ref} skipped: {GROUPS[old["state"]]}')
            else:
                count += 1
                entries[rev] = {"parent_uid": parent, "text": text, "agent": seat, "state": "preview", "reason": ""}
                if old:
                    entries[rev]["previous"] = old
                target = pane if seat else ("agent not verified, register again" if pane else "no agent")
                kata_print(f"{ref} {target}\n{message(rev, ref, text)}")
        field.write_json(path, records)
        if opts.file:
            kata_print(f"{count} selected, {len(children) - count} left alone")
