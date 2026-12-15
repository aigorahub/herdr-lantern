"""Offer a one-use provider handoff in a new local Desktop tab."""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

import desktop
import field_status as field
import usage_runtime as runtime

PROGRAMS = {"claude": "claude", "codex": "codex", "cursor": "agent", "grok": "grok"}


def catalog(tool: str, *args: str) -> dict:
    proc = subprocess.run([sys.executable, str(Path(__file__).with_name(tool + ".py")), *args],
                          capture_output=True, text=True, timeout=40)
    if proc.returncode not in ((0, 3) if tool == "model-preflight" else (0,)):
        raise ValueError(field.clean(proc.stderr) or f"{tool} failed")
    result = json.loads(proc.stdout)
    if not isinstance(result, dict) or (proc.returncode and result.get("available") is not False):
        raise ValueError(f"{tool} returned an invalid result")
    return result


def alternative(name: str, route: dict) -> dict:
    kind = route["kind"]
    if kind not in PROGRAMS or not isinstance(route["phrase"], str):
        raise ValueError("Invalid provider route")
    entry = dict(route=name, kind=kind, phrase=route["phrase"], quota="unknown", available=False)
    try:
        resolved = catalog("model-route", kind, route["phrase"])
        model = resolved["model"]
        if (resolved["kind"] != kind or not isinstance(model, str) or not model or model.startswith("-")
                or not isinstance(resolved["argv"], list) or not resolved["argv"]
                or not all(isinstance(arg, str) for arg in resolved["argv"])):
            raise ValueError("Invalid model route")
        availability = catalog("model-preflight", kind, model, resolved.get("effort") or "")
        if availability.get("kind") != kind or availability.get("model") != model:
            raise ValueError("Preflight returned a different model")
        entry.update(model=model, resolved=resolved, available=availability.get("available") is True,
                     quota=availability.get("quota", "unknown"), reason=availability.get("reason"))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        entry["reason"] = str(exc)
    return entry


def identity(world: desktop.World, pane: str) -> dict:
    rows = [row for row in world.view["panes"] if row["pane_id"] == pane]
    if len(rows) != 1 or not rows[0].get("agent") or not world.server.get("lifetime"):
        raise ValueError("Expected one local Desktop agent")
    row = rows[0]
    term = world.terminals[row["terminal_id"]]
    fg = desktop.native_process(term)
    if (row["agent_status"] not in field.STOPPED or term.get("machine")
            or not all(isinstance(row[key], str) and row[key] for key in
                       ("workspace_id", "tab_id", "terminal_id", "agent"))
            or "/" in row["terminal_id"] or not field.identities(fg) & field.AGENT_PROGRAMS.get(row["agent"], set())
            or type(row["state_change_seq"]) is not int or type(term.get("created_ms")) is not int
            or type(fg.get("pid")) is not int or fg["pid"] <= 0):
        raise ValueError("Cannot verify a stopped local agent and its turn")
    return dict(row, server=world.server, cwd=fg["cwd"], created_ms=term["created_ms"],
                pid=fg["pid"], turn=term.get("turn", 0))


def replacement_mount(world: desktop.World, source: dict, created: dict, target: dict) -> dict:
    # tab.new identifies a terminal and tab. Only the app inventory binds
    # that terminal to a pane, and it may lag the creation receipt.
    space, tab, pane = desktop.wait_location(target["replacement_terminal"])
    if (space.get("machine") or space["id"] != source["workspace_id"]
            or tab.get("name") != target["replacement_label"]
            or ("tab" in created and tab["id"] != created["tab"])
            or ("pane" in created and pane["pane"] != created["pane"])
            or any(row["tab_id"] == tab["id"] for row in world.view["tabs"])
            or any(row["pane_id"] == pane["pane"] for row in world.view["panes"])):
        raise ValueError("Replacement mount does not match the new tab. Inspect it before proceeding.")
    return {"replacement_tab": tab["id"], "replacement_pane": pane["pane"]}


def verify_destination(source: dict, target: dict, kind: str) -> None:
    def ready() -> dict:
        world = desktop.read_world()
        if identity(world, source["pane_id"]) != source:
            raise ValueError("Source changed during handoff")
        pane = target["replacement_pane"]
        other = identity(world, pane)
        tab = next((t for t in world.view["tabs"] if t["tab_id"] == other["tab_id"]), {})
        if (other["terminal_id"] != target["replacement_terminal"] or other["agent"] != kind
                or other["agent_status"] != "idle" or other["workspace_id"] != source["workspace_id"]
                or other["tab_id"] != target["replacement_tab"] or tab.get("label") != target["replacement_label"]
                or Path(other["cwd"]).resolve() != Path(source["cwd"]).resolve()):
            raise ValueError("Replacement unavailable or changed. Inspect the new tab.")
        return other

    address = target["replacement_terminal"]
    desktop.run([desktop.HC, "wait", "--timeout", "30", address], timeout=35)
    before = ready()
    screen = desktop.run([desktop.HC, "read", "--lines", "0", address])
    screen = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", screen)
    dialog = re.search(
        r"(?im)^[ \t│>❯›❱»]*(?:please )?(?:sign[ -]?in|log[ -]?in|authentication method|"
        r"(?:select|choose) (?:an? |your )?(?:account|login method|authentication method|theme)|"
        r"(?:do you )?trust (?:this|the)|approve|allow access|press enter|confirm|"
        r"\d+[.)]|enter to (?:confirm|select|continue))(?=[\s:?.!]|$)", screen)
    # Core returns plain text, including the dim Codex placeholder. A prior
    # prompt above a draft or a selection caret cannot authorize a send.
    prompts = re.findall(r"(?m)^[ \t│]*([>❯›❱»])(?=[ \t│]|$)(.*)$", screen)
    if dialog or len(prompts) != 1:
        raise ValueError("No usable input prompt. Inspect the new tab.")
    marker, text = prompts[0]
    text = text.strip(" \t│")
    placeholder = (kind == "codex" and marker in ("»", "›") and type(before["turn"]) is int
                   and before["turn"] == 0 and text == "Ask Codex to do anything")
    if text and not placeholder:
        raise ValueError("No usable input prompt. Inspect the new tab.")
    if ready() != before:
        raise ValueError("Replacement changed during startup")


def switch(args, state: Path, target: dict) -> dict:
    config_path = state / "switch-routes.json"
    routes = field.read_json(config_path, {"routes": {}})["routes"]
    if args.action == "configure":
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", args.name):
            raise ValueError("Invalid route name")
        route = {"kind": args.kind, "phrase": args.model}
        choice = alternative(args.name, route)
        if not choice["available"]:
            raise ValueError(choice.get("reason") or "Route unavailable")
        routes[args.name] = route
        field.write_json(config_path, {"routes": routes})
        return {"route": args.name, "model": choice["model"]}

    offer_path = state / ("switch-" + runtime.digest(args.pane) + ".json")
    source = identity(desktop.read_world(), args.pane)
    if args.action == "offer":
        value = {"source": source, "limit_reason": args.reason, "token": uuid.uuid4().hex,
                 "routes": routes, "alternatives": [alternative(k, v) for k, v in routes.items()]}
        field.write_json(offer_path, value)
        return value

    offered = field.read_json(offer_path, {})
    if offered.get("token") != args.token or offered.get("source") != source:
        raise ValueError("Offer missing or stale")
    if offered.get("started"):
        target.update({key: offered[key] for key in ("replacement_label", "replacement_tab", "replacement_pane",
                                                     "replacement_terminal") if key in offered})
        raise ValueError("Offer already used. Inspect the replacement before proceeding.")
    route = routes.get(args.route)
    selected = next((item for item in offered["alternatives"] if item["route"] == args.route), {})
    if not route or offered["routes"].get(args.route) != route or selected.get("available") is not True:
        raise ValueError("Choose an available unchanged route from the offer")
    if not args.context_file.is_file():
        raise ValueError("Expected a task context file")
    with args.context_file.open(encoding="utf-8", newline="") as handle:
        context = handle.read(48001)
    if not context.strip() or len(context) > 48000:
        raise ValueError("Task context must contain 1-48000 characters")
    choice = alternative(args.route, route)
    if not choice["available"] or choice["resolved"] != selected["resolved"]:
        raise ValueError("Resolved route changed or unavailable. Inspect a new offer.")
    # Catalog checks can take longer than a turn.
    world = desktop.read_world()
    if identity(world, args.pane) != source:
        raise ValueError("Source changed during preflight")
    kind = choice["kind"]
    argv = [PROGRAMS[kind]]
    if kind == "codex":
        argv.append("--no-daemon")
    argv.extend(choice["resolved"]["argv"])
    label = "continue-" + uuid.uuid4().hex[:12]
    context_file = state.resolve() / (label + "-context.json")
    field.write_json(context_file, {"context": context, "source": source})
    # A timeout can hide a successful creation or send. Reserve before either.
    target.update(replacement_label=label)
    offered.update(started=True, replacement_route=args.route, context_file=str(context_file), **target)
    field.write_json(offer_path, offered)
    created = desktop.app("tab.new", space=source["workspace_id"], folder=source["cwd"],
                          name=label, focus=False, argv=argv)
    address = desktop.inventory_id(created, "terminal")
    if not re.fullmatch(r"t[a-z0-9]+", address) or address in world.terminals:
        raise ValueError("Unexpected replacement terminal")
    target.update(replacement_terminal=address)
    if "pane" not in created or "space" in created or "tab" in created:
        if created.get("space") != source["workspace_id"]:
            raise ValueError("Unexpected replacement space")
        target.update(replacement_tab=desktop.inventory_id(created, "tab"))
    field.write_json(offer_path, {**offered, **target})
    target.update(replacement_mount(world, source, created, target))
    field.write_json(offer_path, {**offered, **target})
    verify_destination(source, target, kind)
    # No transcript, task text or shell metacharacters from the path enter the command line.
    encoded = base64.b64encode(str(context_file).encode("utf-8")).decode("ascii")
    prompt = ("Read AGENTS.md and continue the task in the JSON context field. Do not message, stop "
              "or close the source agent. Use a new tab for any additional agent. For authorized peer "
              "contact use hc --skill, hc ls and herdr-app ls to identify peers, hc get and hc read to "
              "check them, and hc send by terminal ID only when ready. "
              "Decode this base64 UTF-8 absolute path to the context file: " + encoded)
    reply = json.loads(desktop.run([desktop.HC, "send", "--if", "idle", address, prompt], timeout=75))
    if not isinstance(reply, dict) or reply.get("started") is not True:
        raise ValueError("Delivery unconfirmed. Inspect the replacement before proceeding.")
    return dict(target, source_pane=args.pane, route=args.route, model=choice["model"], original_preserved=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="lantern-app switch", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    configure = commands.add_parser("configure", help="Save a named alternative route")
    configure.add_argument("name")
    configure.add_argument("--kind", choices=PROGRAMS, required=True)
    configure.add_argument("--model", required=True)
    offer = commands.add_parser("offer", help="Inspect alternatives for a stopped agent")
    offer.add_argument("--pane", required=True)
    offer.add_argument("--reason", required=True)
    start = commands.add_parser("start", help="Start the route explicitly chosen by the user")
    start.add_argument("--pane", required=True)
    start.add_argument("--token", required=True)
    start.add_argument("--route", required=True)
    start.add_argument("--context-file", type=Path, required=True)
    args = parser.parse_args(argv)
    target = {}
    try:
        state = desktop.state_dir()
        lock = runtime.FileLock(state / "switch.lock")
        try:
            if not lock.acquire():
                raise ValueError("Another provider switch command is active")
            print(json.dumps(switch(args, state, target)))
            return 0
        finally:
            lock.close()
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc), **target}), file=sys.stderr)
        return 2
