#!/usr/bin/env python3
"""Offer explicit provider changes without stopping the source agent."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

import field_status as field
import machine_limit
import usage_runtime as runtime

ROOT = Path(__file__).resolve().parents[1]
KINDS = ("claude", "codex", "cursor", "grok")
PERMISSIONS = {"claude": ["--permission-mode", "auto"],
               "codex": ["--dangerously-bypass-approvals-and-sandbox"],
               "cursor": ["--auto-review", "--trust"],
               "grok": ["--permission-mode", "auto"]}


def helper(name: str, *args: str) -> tuple[int, dict]:
    proc = subprocess.run([sys.executable, str(ROOT / "bin" / (name + ".py")), *args],
                          capture_output=True, text=True, timeout=40)
    if proc.returncode not in (0, 3):
        raise ValueError(proc.stderr.strip() or f"{name} failed")
    value = json.loads(proc.stdout)
    if not isinstance(value, dict):
        raise ValueError(f"{name} returned invalid data")
    return proc.returncode, value


def resolve(route: dict) -> tuple[dict, dict]:
    _, resolved = helper("model-route", route["kind"], route["phrase"])
    _, availability = helper("model-preflight", resolved["kind"], resolved["model"],
                             *([resolved["effort"]] if resolved.get("effort") else []))
    return resolved, availability


def target(binary: str, pane: str) -> tuple[dict, dict, dict]:
    tabs, agents, workspaces = field.snapshot(binary, 5)
    matches = [row for row in agents if row.get("pane_id") == pane]
    if len(matches) != 1:
        raise ValueError("Source pane must identify one live agent")
    agent = matches[0]
    tab = next((row for row in tabs if row.get("tab_id") == agent.get("tab_id")), None)
    workspace = next((row for row in workspaces if tab and row.get("workspace_id") == tab.get("workspace_id")), None)
    if not tab or not workspace:
        raise ValueError("Source workspace is unavailable")
    if agent.get("agent_status") not in field.STOPPED:
        raise ValueError("Source agent must be stopped before a provider switch")
    return agent, tab, workspace


def identity(agent: dict, tab: dict, workspace: dict) -> dict:
    keys = ("pane_id", "tab_id", "name", "agent", "agent_session", "terminal_id",
            "completion_seq", "state_change_seq")
    return {key: agent.get(key) for key in keys} | {
        "workspace_id": tab["workspace_id"],
        "cwd": agent.get("cwd") or tab.get("cwd") or workspace.get("cwd"),
    }


def invoke(binary: str, args: list[str], *, mutate: bool = False) -> str:
    env = field.herdr_environment(binary)
    if mutate:
        env["HERDR_HELPER_OK"] = "1"
    if args[:2] == ["agent", "start"]:
        env["LANTERN_START_PLACE"] = "1"
    if args[:2] == ["agent", "prompt"]:
        env["LANTERN_SWITCH_PROMPT"] = "1"
    proc = subprocess.run(field.herdr_command(binary, args), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=90, env=env)
    if proc.returncode:
        raise ValueError(f"Herdr {' '.join(args[:2])} failed: {proc.stderr.strip()}")
    return proc.stdout


def command(binary: str, args: list[str], *, mutate: bool = False) -> dict:
    value = json.loads(invoke(binary, args, mutate=mutate))
    result = value.get("result") if isinstance(value, dict) else None
    if not isinstance(result, dict):
        raise ValueError("Herdr returned invalid data")
    return result


def verify_destination(binary: str, pane: str, slug: str, kind: str) -> None:
    def ready() -> dict:
        agent = command(binary, ["agent", "get", slug]).get("agent")
        if (not isinstance(agent, dict) or agent.get("pane_id") != pane
                or agent.get("agent") != kind or agent.get("name", slug) != slug
                or agent.get("interactive_ready") is not True
                or agent.get("agent_status") not in ("idle", "done")):
            raise ValueError("Replacement pane is not ready. Inspect it before continuing.")
        return agent

    before = ready()
    screen = invoke(binary, ["agent", "read", pane, "--lines", "60", "--format", "text"])
    screen = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", screen)
    dialog = re.search(
        r"(?im)^[ \t│>❯›❱→]*(?:please )?(?:sign[ -]?in|log[ -]?in|authentication method|"
        r"(?:select|choose) (?:an? |your )?(?:account|login method|authentication method|theme)|"
        r"(?:do you )?trust (?:this|the)|approve|allow access|press enter|confirm)(?=[\s:?.!]|$)", screen)
    if dialog or not re.search(r"(?m)^[ \t│]*[>❯›❱→](?:[ \t]|$)", screen):
        raise ValueError("No usable input prompt. Inspect the replacement pane.")
    after = ready()
    if any(before.get(key) != after.get(key) for key in ("terminal_id", "agent_session", "completion_seq")):
        raise ValueError("Replacement changed during startup")


def validate_offer(offered: dict, token: str, source: dict) -> None:
    if offered.get("token") != token or offered.get("source") != source:
        raise ValueError("Offer is stale; inspect the source limit again")
    if offered.get("started"):
        raise ValueError("This offer already started a replacement agent")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", default=os.environ.get("LANTERN_HERD_STATE_DIR"))
    parser.add_argument("--herdr", default=str(ROOT / "bin" / "herdr"))
    commands = parser.add_subparsers(dest="action", required=True)
    configure = commands.add_parser("configure", help="Save an explicitly selected alternative route")
    configure.add_argument("name")
    configure.add_argument("--kind", choices=KINDS, required=True)
    configure.add_argument("--model", required=True, help="Model phrase for model-route")
    offer = commands.add_parser("offer", help="Record a reported limit and inspect configured alternatives")
    offer.add_argument("--pane", required=True)
    offer.add_argument("--reason", required=True)
    start = commands.add_parser("start", help="Start the route the user explicitly selected")
    start.add_argument("--pane", required=True)
    start.add_argument("--token", required=True)
    start.add_argument("--route", required=True)
    start.add_argument("--context-file", type=Path, required=True)
    args = parser.parse_args()
    lock = None
    replacement = {}
    try:
        if not args.state_dir:
            raise ValueError("--state-dir or LANTERN_HERD_STATE_DIR is required")
        state = Path(args.state_dir)
        lock = runtime.FileLock(state / "switch.lock")
        if not lock.acquire():
            raise ValueError("Another provider switch command is active; retry after it completes")
        config_path = state / "switch-routes.json"
        config = field.read_json(config_path, {"routes": {}})
        routes = config["routes"]
        if args.action == "configure":
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", args.name):
                raise ValueError("Route name must contain letters, digits, underscores or hyphens")
            route = {"kind": args.kind, "phrase": args.model}
            resolved, availability = resolve(route)
            if not availability.get("available"):
                raise ValueError(availability.get("reason", "Route is unavailable"))
            routes[args.name] = route
            field.write_json(config_path, config)
            print(json.dumps({"route": args.name, "model": resolved["model"]}))
            return 0
        binary = field.resolve_herdr(args.herdr)
        agent, tab, workspace = target(binary, args.pane)
        source = identity(agent, tab, workspace)
        offer_path = state / ("switch-" + hashlib.sha256(args.pane.encode()).hexdigest() + ".json")
        if args.action == "offer":
            alternatives = []
            for name, route in routes.items():
                entry = {"route": name, **route, "quota": "unknown"}
                try:
                    resolved, availability = resolve(route)
                    entry.update(model=resolved["model"], available=availability["available"],
                                 resolved=resolved)
                    entry["quota"] = availability.get("quota", "unknown")
                    if availability.get("reason"):
                        entry["reason"] = availability["reason"]
                except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                    entry.update(available=False, reason=str(exc))
                alternatives.append(entry)
            value = {"source": source, "limit_reason": args.reason, "token": uuid.uuid4().hex,
                     "routes": routes, "alternatives": alternatives}
            field.write_json(offer_path, value)
            print(json.dumps(value))
            return 0

        def read_offer():
            offered = field.read_json(offer_path, {})
            validate_offer(offered, args.token, source)
            route = field.read_json(config_path, {"routes": {}})["routes"].get(args.route)
            if not route or offered.get("routes", {}).get(args.route) != route:
                raise ValueError("Choose an unchanged configured route from this offer")
            return offered, route

        offered, route = read_offer()
        context = args.context_file.read_bytes().decode("utf-8")
        if not context.strip() or len(context) > 48000:
            raise ValueError("Task context must contain 1-48000 characters")
        cwd = source["cwd"]
        if not source["agent_session"] and not (source["terminal_id"] and
                (source["completion_seq"] is not None or source["state_change_seq"] is not None)):
            raise ValueError("Cannot verify the source session on this Herdr version")
        if not isinstance(cwd, str) or not cwd:
            raise ValueError("Source workspace has no working directory")
        if b'"agents"' in machine_limit.configured_limits():
            lock.close()
            machine_limit.run(["--herdr", binary, "--pane", ""], "start")
            lock = runtime.FileLock(state / "switch.lock")
            while not lock.acquire():
                time.sleep(0.05)
            offered, route = read_offer()
        resolved, availability = resolve(route)
        if not availability.get("available"):
            raise ValueError(availability.get("reason", "Selected route is unavailable"))
        selected = next((item for item in offered.get("alternatives", [])
                         if item.get("route") == args.route), {})
        if selected.get("resolved") != resolved:
            raise ValueError("Resolved route changed; inspect a new offer before selecting a model")
        # The source may have resumed while waiting for a place or loading the catalog.
        if identity(*target(binary, args.pane)) != source:
            raise ValueError("Source session changed; inspect the source limit again")
        slug = "continue-" + uuid.uuid4().hex[:10]
        context_path = (state / (slug + "-context.json")).resolve()
        field.write_json(context_path, {"context": context, "source": source})
        # Tab creation can succeed even when its reply is lost. Reconcile by the unique label.
        replacement.update(replacement_label=slug)
        offered.update(started=True, replacement_route=args.route, context_file=str(context_path), **replacement)
        field.write_json(offer_path, offered)
        created = command(binary, ["tab", "create", "--workspace", tab["workspace_id"],
                                  "--cwd", cwd, "--label", slug, "--no-focus"], mutate=True)
        root = created["root_pane"]
        pane = root["pane_id"]
        if (not isinstance(pane, str) or not pane or pane == args.pane
                or root.get("workspace_id", tab["workspace_id"]) != tab["workspace_id"]):
            raise ValueError("Unexpected replacement pane")
        replacement.update(replacement_pane=pane)
        offered.update(replacement)
        field.write_json(offer_path, offered)
        invoke(binary, ["agent", "start", slug, "--kind", resolved["kind"], "--pane", pane,
                         "--", *resolved["argv"], *PERMISSIONS[resolved["kind"]]], mutate=True)
        verify_destination(binary, pane, slug, resolved["kind"])
        # cmd.exe truncates multiline arguments and expands percent signs.
        # Keep task text in a private file and send only a safe path token.
        encoded_path = base64.b64encode(str(context_path).encode("utf-8")).decode("ascii")
        prompt = ("You are in a Herdr workspace. Load the herdr skill and use it for Herdr commands. "
                  'Run test "${HERDR_ENV:-}" = 1 first. If it fails, report that you are outside Herdr '
                  "and send no Herdr commands. The other agents in this workspace are your peers. "
                  'List them with herdr agent list and herdr tab list --workspace "$HERDR_WORKSPACE_ID". '
                  'Speak to one only when idle or done. Use herdr agent prompt NAME "MESSAGE" --wait. '
                  "Then read the reply with herdr agent read NAME --source recent-unwrapped --lines 120. "
                  "Leave a working agent alone. Only the manager of a seat handles its permission prompts "
                  "under the shipped manager rules. Keep this tab as one pane. Do not run herdr pane split. "
                  "Put another shell or agent in a new tab in this workspace. Use "
                  'herdr tab create --workspace "$HERDR_WORKSPACE_ID" --cwd "$PWD" --label LABEL --no-focus, '
                  "then use its root pane. This overrides the herdr skill default of a sibling pane. "
                  "Continue the task. Read AGENTS.md first. "
                  "The prior agent remains available in pane " + args.pane + ". "
                  "Do not stop, close, or send messages to that agent. "
                  "Decode this base64 UTF-8 absolute path and read its JSON context field "
                  "for the complete task and progress. Context file path (base64 UTF-8): " + encoded_path)
        try:
            invoke(binary, ["agent", "prompt", pane, prompt, "--wait", "--until", "working",
                            "--until", "idle", "--until", "done", "--until", "blocked",
                            "--timeout", "30000"], mutate=True)
        except (ValueError, subprocess.TimeoutExpired) as exc:
            reason = str(exc).replace(prompt, "[redacted]") if isinstance(exc, ValueError) else "timed out"
            raise ValueError(f"Replacement started, but delivery is unconfirmed ({reason}). "
                             "Inspect the pane and saved offer. Do not repeat the prompt.") from None
        print(json.dumps({"source_pane": args.pane, "replacement_pane": pane,
                          "route": args.route, "model": resolved["model"],
                          "original_preserved": True}))
        return 0
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc), **replacement}), file=sys.stderr)
        return 2
    finally:
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
