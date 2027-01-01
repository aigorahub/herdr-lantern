#!/usr/bin/env python3
"""Show plan limits for accounts with an open agent tab on this Herdr server."""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone, tzinfo
from pathlib import Path

import desktop
import field_status as field
import usage_runtime as runtime
import usage_sources as sources
from terminal_readout import TOKENS, Readout, cell_width

NAMES = {"codex": "OpenAI", "claude": "Claude", "grok": "Grok", "agy": "Google", "gemini": "Google", "fugu": "Fugu",
         "teamclaude": "TC pool", "teamclaude_codex": "TC Codex"}
TEAMCLAUDE = ("teamclaude", "teamclaude_codex")
CONFIG = {"version": 1, "hooks": {"enabled": False, "events": []}, "providers": [
    {"id": provider, "enabled": True, "cookieSource": "off", "source": source}
    for provider, source in (("claude", "cli"), ("grok", "oauth"))]}


def eligible(tabs: list[dict], agents: list[dict]) -> dict[str, list[dict]]:
    opened = {tab.get("tab_id") for tab in tabs if tab.get("tab_id")}
    result = {}
    for agent in agents:
        if agent.get("tab_id") in opened and agent.get("pane_id") and agent.get("agent"):
            result.setdefault(str(agent["agent"]), []).append(agent)
    return result


@contextmanager
def routed(hint: str):
    """File a failed check under the service the agent's arguments name, such as Fugu."""
    try:
        yield
    except sources.SourceError as exc:
        if hint == "fugu":
            exc.provider = "fugu"
        raise
    except field.HerdrTimeout as exc:
        exc.provider = "fugu" if hint == "fugu" else None
        raise
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        raise sources.SourceError("Account unknown", provider=hint) from None


def inspect_process(provider: str, before: dict, pool: dict | None = None) -> dict:
    """Pick the pane's one agent process and read its account scope."""
    matching = [p for p in before.get("foreground_processes", []) if isinstance(p, dict)
                and isinstance(p.get("pid"), int) and isinstance(p.get("argv"), list) and p["argv"]
                and provider in Path(str(p["argv"][0])).name.lower()]
    # Lantern's own tab starts its agent in place of a shell. Prefer a
    # foreground agent, and read the pane's first process when it is the agent.
    candidates = [p for p in matching if p["pid"] != before.get("shell_pid")] or matching
    if len(candidates) != 1:
        raise sources.SourceError("Account unknown")
    process = candidates[0]
    hint = sources.route_hint(provider, process["argv"])
    with routed(hint):
        pid = process["pid"]
        start = runtime.process_start(pid)
        if not start:
            raise sources.SourceError("Account unknown")
        env = sources.agent_env(provider, runtime.process_environment(pid))
        process = dict(process, executable=runtime.process_executable(pid))
        if pool and provider == "codex":
            process["started_ns"] = runtime.process_start_ns(start)
        scope = sources.scope_for(provider, process, env, pool) if pool else sources.scope_for(provider, process, env)
        del env
    return {"process": process, "start": start, "scope": scope, "hint": hint}


def inspection_identity(checked: dict) -> dict:
    process = checked["process"]
    return {"pid": process["pid"], "start": checked["start"],
            "argv": process["argv"], "executable": process["executable"]}


def confirm_process(checked: dict, read_after) -> dict:
    """Accept a scope only if a later read still shows the same process and account files."""
    process, scope, pid = checked["process"], checked["scope"], checked["process"]["pid"]
    with routed(checked["hint"]):
        try:
            after = read_after()
        except field.HerdrTimeout as exc:
            exc.checked = checked
            raise
        current = next((p for p in after.get("foreground_processes", []) if p.get("pid") == pid), {})
        if (current.get("argv") != process["argv"] or runtime.process_start(pid) != checked["start"]
                or runtime.process_executable(pid) != process["executable"]
                or sources.current_stamp(scope) != scope["stamp"]
                or ("seat_route" in scope and not seat_stamp_matches(scope["seat_route"]))):
            raise sources.SourceError("Account unknown")
    return dict(scope, process_identity=inspection_identity(checked))


def verified_scope(binary: str, provider: str, agent: dict, pool: dict | None = None) -> dict:
    pane = agent["pane_id"]

    def read() -> dict:
        return field.control(binary, ["pane", "process-info", "--pane", pane], 2).get("process_info", {})
    return confirm_process(inspect_process(provider, read(), pool) if pool else inspect_process(provider, read()), read)


CHECK_ERRORS = (sources.SourceError, OSError, RuntimeError, ValueError, TypeError, KeyError)


def attempt(action):
    """The action's result, or the error a failed account check raised."""
    try:
        return action()
    except CHECK_ERRORS as exc:
        return exc


def confirm_on(second: desktop.World, first: desktop.World, pane: str, checked: dict) -> dict:
    """Confirm a desktop check on a fresh read of the same pane, terminal, and legacy bridge."""
    def read_after() -> dict:
        if desktop.pane_route(second, pane) != desktop.pane_route(first, pane):
            raise RuntimeError("The pane's terminal changed during the scan")
        return desktop.process_info(second, pane, 2)
    return confirm_process(checked, read_after)


def pinned_scope(provider: str) -> dict:
    executable = shutil.which(provider)
    if not executable:
        raise sources.SourceError(f"{NAMES[provider]} CLI not found")
    return sources.scope_for(provider, {"argv": [executable], "executable": executable},
                             sources.agent_env(provider, dict(os.environ)))


def stamp_matches(scope: dict) -> bool:
    try:
        return sources.current_stamp(scope) == scope["stamp"]
    except CHECK_ERRORS:
        return False


def seat_stamp_matches(route: dict) -> bool:
    return sources.codex_route_stamp(route["files"], route["started_ns"]) == route["stamp"]


def association_matches(record: dict | None, previous: dict, route: tuple | None, checked: dict | None) -> bool:
    if record is None or record["key"] not in previous or record["route"] != route:
        return False
    identity = record["identity"]
    if identity is None:
        return False
    if checked is not None and (checked["scope"]["key"] != record["key"]
                                or inspection_identity(checked) != identity):
        return False
    pid = identity["pid"]
    try:
        return (runtime.process_start(pid) == identity["start"]
                and runtime.process_executable(pid) == identity["executable"]
                and (not record["seat_route"] or seat_stamp_matches(record["seat_route"])))
    except Exception:
        return False


def desktop_confirmation_timeout(error: field.HerdrTimeout, checked: dict) -> field.HerdrTimeout:
    result = field.HerdrTimeout(str(error))
    result.checked = checked
    result.provider = "fugu" if checked["hint"] == "fugu" else None
    return result


def read_preferences(shared: Path) -> dict:
    path = shared / "usage-preferences.json"
    preferences = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    if not isinstance(preferences, dict):
        raise ValueError
    return preferences


def current_spend_zone(spend: dict) -> bool:
    # macOS updates this link while the watcher runs. Equal offsets need not mean the same zone.
    try:
        zone = str(Path("/etc/localtime").readlink()).partition("/zoneinfo/")[2]
    except OSError:
        return False
    return zone == spend["timeZone"] or (zone == "UTC" and spend["timeZone"] == "GMT")


class VibePulse:
    """Exports belong to the configured source, never to a tab or quota binding."""

    errors = {("spend",): "Spend unavailable.", ("limits",): "Limits unavailable.",
              ("limits", "spend"): "Spend and limits unavailable."}

    def __init__(self, path=None, cached=None, *, cache_only=False):
        self.path = None if cache_only else path
        self.source = runtime.digest(path) if path is not None else None
        if cache_only and cached:
            # A broken edit preserves the last filtered readings, never an executable path.
            self.source = cached.get("vibepulse_source")
        self.pending = {}
        self.next_at = {}
        self.results = {}
        self.failed = set()
        self.invalid_helper = False
        if self.source and cached and cached.get("vibepulse_source") == self.source:
            self.invalid_helper = cached.get("vibepulse_error") == sources.VIBEPULSE_INVALID_HELPER
            if cached.get("vibepulse_no_spend") is True:
                self.results["spend"] = None
            for kinds, note in self.errors.items():
                if cached.get("vibepulse_error") == note:
                    self.failed.update(kinds)
            for kind in ("spend", "limits"):
                key = "vibepulse_" + kind
                if key in cached:
                    try:
                        self.results[kind] = sources.vibepulse_document(kind, cached[key])
                    except (ValueError, KeyError, TypeError, OverflowError):
                        self.failed.add(kind)

    def schedule(self, pool, cancel, owner_fd):
        if self.path is None:
            return
        for kind in ("spend", "limits"):
            if kind not in self.pending and time.time() >= self.next_at.get(kind, 0):
                self.pending[kind] = pool.submit(sources.vibepulse_read, self.path, kind, cancel, owner_fd)

    def drain(self):
        for kind, future in list(self.pending.items()):
            if future.done():
                del self.pending[kind]
                self.next_at[kind] = time.time() + 60
                try:
                    self.results[kind] = future.result()
                    self.failed.discard(kind)
                    self.invalid_helper = False
                except sources.SourceError as exc:
                    self.invalid_helper = exc.state == sources.VIBEPULSE_INVALID_HELPER
                    self.failed.add(kind)

    def snapshot(self, excluded):
        if not self.source:
            return {}
        result = {"vibepulse_source": self.source}
        spend = self.results.get("spend")
        if spend and current_spend_zone(spend):
            result["vibepulse_spend"] = spend
        elif "spend" in self.results and "spend" not in self.failed and not self.invalid_helper:
            result["vibepulse_no_spend"] = True
        limits = self.results.get("limits")
        if limits:
            skip = sources.SUPPORTED | set(TEAMCLAUDE) | {"antigravity"} | excluded
            readings = [r for r in limits["readings"] if r["provider"].lower() not in skip]
            result["vibepulse_limits"] = dict(limits, readings=readings)
        if self.invalid_helper:
            result["vibepulse_error"] = sources.VIBEPULSE_INVALID_HELPER
        elif self.failed:
            result["vibepulse_error"] = self.errors[tuple(sorted(self.failed))]
        return result


class Collector:
    def __init__(self, state: Path, shared: Path, binary: str, server: dict, owner_fd: int | None = None):
        self.state, self.shared, self.binary, self.server = state, shared, binary, server
        self.owner_fd = owner_fd
        runtime.private_dir(state)
        field.write_json(state / "usage-provider-config.json", CONFIG)
        cached = field.read_json(shared / "snapshot.json", {})
        self.cache = cached.get("bindings", {})
        same_lifetime = cached.get("server") == server and bool(server.get("lifetime"))
        self.prior_membership = cached.get("membership", []) if same_lifetime else []
        self.prior_rows = []
        if self.prior_membership:
            by_provider = {}
            for member in self.prior_membership:
                by_provider.setdefault(member["provider"], set()).update(member["tabs"])
            self.prior_rows = [{"provider": provider, "tabs": len(tabs),
                                "state": "Reading usage" if provider in TEAMCLAUDE else "Account unknown" if provider in sources.SUPPORTED or provider == "agy" else "Limits unavailable"}
                               for provider, tabs in by_provider.items()]
        elif same_lifetime:
            # Migrate an earlier snapshot without measured values.
            self.prior_rows = [{"provider": row["provider"], "tabs": row["tabs"],
                                "state": "Reading usage" if row["provider"] in TEAMCLAUDE else "Account unknown"}
                               for row in cached.get("rows", [])]
        # Cached quota stays hidden until the current binding is verified.
        self.bindings = {}
        self.associations = {}
        self.epochs = {}
        self.configured_keys = set()
        self.notices = {}
        self.scan_error = False
        self.preferences = {}  # The last readable selection applies while the file is broken.
        self.preferences_error = None
        self.validated = False
        self.cancel = threading.Event()
        self.vibepulse = VibePulse()
        self.export_cache = cached
        self.excluded = set()
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="usage")
        self.pending = {}
        field.write_json(shared / "owner.json", {"pid": os.getpid(), "start": runtime.process_start(os.getpid()),
                                                  "server": server, "observed_at": time.time()})

    def scan(self) -> None:
        world = None
        try:
            if desktop.reads(self.binary):
                # One in-process read gives this scan its identity and its rows.
                world = desktop.read_world()
                current = world.server
            else:
                current = runtime.server_identity(self.binary, 2)
            self.adopt(current)
            if world is not None:
                tabs = world.view["tabs"]
                agents = world.view["agents"] + world.view.get("sub_agents", [])
            else:
                tabs, agents, _ = field.snapshot(self.binary, 2)
        except (RuntimeError, OSError, ValueError):
            tabs = None
        previous = self.bindings
        bindings, notices, checks = {}, {}, []
        associations = {}
        confirmation_failed = confirmation_timed_out = False
        sub_agent_notices = []
        try:
            self.preferences = read_preferences(self.shared)
            self.preferences_error = None
        # The stored warning must not quote the file or its path, so no exception text goes in it.
        except json.JSONDecodeError as exc:
            self.preferences_error = (f"usage-preferences.json is invalid at line {exc.lineno}, column {exc.colno}. "
                                      "Usage requests are paused until you fix it.")
        except ValueError:
            self.preferences_error = ("usage-preferences.json must be a JSON object in valid UTF-8. "
                                      "Usage requests are paused until you fix it.")
        preferences = self.preferences
        def providers(key: str) -> set[str]:
            values = preferences.get(key, [])
            return {v for v in values if isinstance(v, str)} if isinstance(values, list) else set()
        excluded = providers("excluded_providers")
        pinned = providers("pinned_providers") - excluded
        if not self.preferences_error:
            self.excluded = excluded
            path = preferences.get("vibepulse_export")
            if self.export_cache is not None or path != self.vibepulse.path:
                self.vibepulse = VibePulse(path, self.export_cache)
                self.export_cache = None
            self.vibepulse.schedule(self.pool, self.cancel, self.owner_fd)
        elif self.export_cache and self.export_cache.get("server") == self.server:
            self.vibepulse = VibePulse(cached=self.export_cache, cache_only=True)
        if tabs is None:
            self.scan_error = True
            return
        pool, pool_scopes, pool_notices = None, [], {}
        pool_rows = [row for row, provider in zip(TEAMCLAUDE, ("claude", "codex")) if provider not in excluded]
        if "teamclaude" not in excluded and pool_rows:
            try:
                pool = sources.configured_teamclaude_scope(os.environ)
            except sources.SourceError as exc:
                pool_notices[(pool_rows[0], exc.state)] = set()
            if pool:
                if "teamclaude" in pool_rows:
                    pool_scopes.append(pool)
                if "teamclaude_codex" in pool_rows:
                    pool_scopes.append(sources.configured_teamclaude_codex_scope(pool))
        pool_keys = {scope["key"] for scope in pool_scopes}
        for provider, rows in eligible(tabs, agents).items():
            # A Codex process can use a Fugu account. Filter the resolved
            # service before scheduling any usage request.
            if provider in excluded and not (provider == "codex" and "fugu" not in excluded):
                continue
            # This branch must precede every process and dependency inspection.
            if provider not in sources.SUPPORTED:
                state = "Account unknown" if provider == "agy" else "Limits unavailable"
            elif os.name == "nt" and provider == "grok":
                state = sources.CODEXBAR_WINDOWS
            else:
                checks.extend((provider, agent) for agent in rows)
                continue
            notice = (provider, state)
            for agent in rows:
                if world is not None and agent.get("sub_agent"):
                    sub_agent_notices.append((notice, agent))
                else:
                    notices.setdefault(notice, set()).add(agent["tab_id"])
        if world is None:
            results = [attempt(lambda p=provider, a=agent: (verified_scope(self.binary, p, a, pool)
                                if pool and p == "codex" else verified_scope(self.binary, p, a))) for provider, agent in checks]
        else:
            # Every first check runs on one read; one fresh read then confirms them all.
            results = [attempt(lambda p=provider, a=agent: (inspect_process(p, desktop.process_info(world, a["pane_id"], 2), pool)
                                if pool and p == "codex" else inspect_process(p, desktop.process_info(world, a["pane_id"], 2))))
                       for provider, agent in checks]
            second = attempt(desktop.read_world)
            if not isinstance(second, Exception) and second.server != world.server:
                # The core changed between the reads, so nothing measured under the old one may stay.
                attempt(lambda: self.adopt(second.server))
                self.scan_error = True
                return
            confirmation_failed = isinstance(second, Exception)
            confirmation_timed_out = isinstance(second, field.HerdrTimeout)
            if confirmation_timed_out:
                results = [result if isinstance(result, Exception) else desktop_confirmation_timeout(second, result)
                           for result in results]
                open_tabs = {tab.get("tab_id") for tab in tabs if tab.get("tab_id")}
                notices = {}
                for notice, old_tabs in self.notices.items():
                    if notice[0] in excluded or notice[0] in TEAMCLAUDE:
                        continue
                    remaining = old_tabs & open_tabs
                    if remaining or not old_tabs:
                        notices[notice] = remaining
            elif not confirmation_failed:
                confirmed_sub_agents = {
                    (agent["terminal_id"], agent["tab_id"])
                    for agent in second.view.get("sub_agents", [])
                }
                confirmed_checks, confirmed_results = [], []
                for check, result in zip(checks, results):
                    _, agent = check
                    if agent.get("sub_agent") and (agent["terminal_id"], agent["tab_id"]) not in confirmed_sub_agents:
                        continue
                    confirmed_checks.append(check)
                    if not isinstance(result, Exception):
                        result = attempt(lambda: confirm_on(second, world, agent["pane_id"], result))
                    confirmed_results.append(result)
                checks, results = confirmed_checks, confirmed_results
                for notice, agent in sub_agent_notices:
                    if (agent["terminal_id"], agent["tab_id"]) in confirmed_sub_agents:
                        notices.setdefault(notice, set()).add(agent["tab_id"])
        for (provider, agent), result in zip(checks, results):
            tab, pane = agent["tab_id"], agent["pane_id"]
            association = (tab, pane, agent["agent"])
            record = self.associations.get(association)
            is_timeout = isinstance(result, field.HerdrTimeout)
            route = None
            if world is not None and (is_timeout or not isinstance(result, Exception)):
                route = desktop.pane_route(world, pane)
            if confirmation_failed and not confirmation_timed_out:
                if (isinstance(result, Exception) or not association_matches(record, previous, route, result)
                        or not stamp_matches(previous[record["key"]]["scope"])):
                    continue
                scope = previous[record["key"]]["scope"]
            elif (is_timeout and record is not None and record["timeouts"] == 0
                  and association_matches(record, previous, route, result.checked)
                  and stamp_matches(previous[record["key"]]["scope"])):
                scope = previous[record["key"]]["scope"]
                record = dict(record, timeouts=1)
            elif isinstance(result, Exception):
                notice_provider = result.provider if isinstance(result, (sources.SourceError, field.HerdrTimeout)) else None
                if (notice_provider or provider) not in excluded:
                    state = result.state if isinstance(result, sources.SourceError) else "Account unknown"
                    notices.setdefault((notice_provider or provider, state), set()).add(tab)
                continue
            else:
                scope = dict(result)
                identity = scope.pop("process_identity", None)
                record = {"key": scope["key"], "identity": identity, "route": route, "timeouts": 0,
                          "seat_route": scope.pop("seat_route", None)}
            if (scope["provider"] == "teamclaude" and scope["key"] not in pool_keys) or scope["provider"] in excluded:
                continue
            associations[association] = record
            entry = bindings.setdefault(scope["key"], {"scope": scope, "tabs": set()})
            entry["tabs"].add(tab)
        self.associations = associations
        configured_keys = set(pool_keys)
        for scope in pool_scopes:
            bindings.setdefault(scope["key"], {"scope": scope, "tabs": set()})

        if confirmation_failed:
            for key, entry in previous.items():
                if key in bindings:
                    continue
                if (entry["scope"]["provider"] == "teamclaude" and key not in pool_keys) or entry["scope"]["provider"] in excluded:
                    self.cache.pop(key, None)
                    continue
                # File stamps alone cannot detect a changed environment credential.
                scope = entry["scope"]
                if key in self.configured_keys:
                    keep = stamp_matches(scope)
                    if keep:
                        if scope["provider"] == "fugu":
                            current = attempt(lambda: sources.configured_fugu_scope(os.environ))
                        elif scope["provider"] in pinned:
                            current = attempt(lambda: pinned_scope(scope["provider"]))
                        else:
                            current = None
                        keep = isinstance(current, dict) and current["key"] == key
                else:
                    keep = not entry["tabs"] and ("stamp" not in scope or stamp_matches(scope))
                if keep:
                    bindings[key] = {"scope": entry["scope"], "tabs": set()}
                else:
                    self.cache.pop(key, None)
            self.replace_bindings(bindings)
            if confirmation_timed_out:
                self.notices = notices
            else:
                self.notices = {notice: tabs for notice, tabs in self.notices.items() if notice[0] not in TEAMCLAUDE}
            self.notices.update(pool_notices)
            self.scan_error = True
            return

        if "fugu" not in excluded:
            try:
                configured = sources.configured_fugu_scope(os.environ)
                if configured:
                    bindings.setdefault(configured["key"], {"scope": configured, "tabs": set()})
                    configured_keys.add(configured["key"])
            except sources.SourceError as exc:
                notices.setdefault(("fugu", exc.state), set())
        notices.update(pool_notices)
        for provider in sorted(pinned & {"claude", "grok", "agy"}):
            if os.name == "nt" and provider == "grok":
                notices.setdefault((provider, sources.CODEXBAR_WINDOWS), set())
                continue
            try:
                scope = pinned_scope(provider)
                bindings.setdefault(scope["key"], {"scope": scope, "tabs": set()})
                configured_keys.add(scope["key"])
            except sources.SourceError as exc:
                notices.setdefault((provider, exc.state), set())
            except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                notices.setdefault((provider, "Account unknown"), set())
        self.configured_keys = configured_keys
        self.replace_bindings(bindings)
        self.notices = notices
        # A broken file may hide a pin, so its saved reading is not pruned.
        if not self.preferences_error:
            self.cache = {key: self.cache[key] for key in bindings if key in self.cache}
        self.validated, self.scan_error = True, False
        self.prior_rows, self.prior_membership = [], []

    def replace_bindings(self, bindings: dict) -> None:
        # A returning tab set must not make work from before a drop valid again.
        for key, entry in self.bindings.items():
            current = bindings.get(key)
            if current is None or (entry["scope"]["provider"] != "teamclaude" and entry["tabs"] - current["tabs"]):
                self.epochs[key] = self.epochs.get(key, 0) + 1
        self.bindings = bindings

    def adopt(self, current: dict) -> None:
        """Forget every binding when the core's lifetime changes; refuse another endpoint."""
        if current == self.server:
            return
        self.replace_bindings({})
        self.associations, self.notices, self.cache = {}, {}, {}
        self.configured_keys.clear()
        self.preferences = {}
        self.prior_rows, self.prior_membership = [], []
        self.validated = False
        if current["key"] != self.server["key"]:
            raise RuntimeError("Herdr endpoint changed")
        self.server = current

    def drain(self) -> None:
        self.vibepulse.drain()
        for key, item in list(self.pending.items()):
            future, generation = item
            if not future.done():
                continue
            del self.pending[key]
            current = self.bindings.get(key)
            if not current or generation != self.generation(current):
                continue
            old = self.cache.get(key, {})
            try:
                result = future.result()
                if sources.current_stamp(current["scope"]) != current["scope"]["stamp"]:
                    raise sources.SourceError("Account unknown")
                self.cache[key] = {"result": result, "state": "Measured", "failures": 0,
                                   "next_at": time.time() + 60}
            except Exception as exc:
                state = exc.state if isinstance(exc, sources.SourceError) else "Last update failed"
                failures = old.get("failures", 0) + 1
                delay = min(300, 120 * 2 ** min(failures - 1, 2))
                if isinstance(exc, sources.SourceError):
                    delay = max(delay, exc.retry_after)
                self.cache[key] = {"state": state, "failures": failures, "next_at": time.time() + delay}
                # Identity failures hide an old account. Other failures retain age.
                if state not in ("Account unknown", "Sign in required") and old.get("result"):
                    self.cache[key]["result"] = old["result"]

    def generation(self, entry: dict) -> str:
        key = entry["scope"]["key"]
        # The configured pool reading is independent of which seats display it.
        tabs = [] if entry["scope"]["provider"] == "teamclaude" else sorted(entry["tabs"])
        return runtime.digest([self.server, key, tabs, self.epochs.get(key, 0)])

    def schedule(self, force: bool = False) -> None:
        # An unreadable preferences file hides which services are excluded.
        if not self.validated or self.scan_error or self.preferences_error:
            return
        busy = {self.cache.get(key, {}).get("result", {}).get("account") or key for key in self.pending}
        provider_busy = {}
        for key in self.pending:
            scope = self.bindings.get(key, {}).get("scope", {})
            provider = scope.get("row", scope.get("provider"))
            provider_busy.setdefault(provider, set()).add(self.cache.get(key, {}).get("result", {}).get("account"))
        for key, entry in self.bindings.items():
            cached = self.cache.get(key, {})
            identity = cached.get("result", {}).get("account")
            account = identity or key
            provider = entry["scope"].get("row", entry["scope"]["provider"])
            if key in self.pending or account in busy or len(self.pending) >= 2:
                continue
            # An unresolved scope can belong to a known account. Resolve it
            # alone at this provider before allowing concurrent requests.
            active = provider_busy.get(provider, set())
            if active and (identity is None or None in active):
                continue
            if not force and cached.get("next_at", 0) > time.time():
                continue
            # Scopes which resolve to one account share the latest measurement.
            peers = [value for other, value in self.cache.items() if other != key
                     and value.get("result", {}).get("account") == account]
            latest = max(peers, key=lambda value: value.get("next_at", 0), default={})
            if not force and latest.get("next_at", 0) > time.time():
                self.cache[key] = dict(latest)
                continue
            self.pending[key] = (self.pool.submit(sources.fetch, dict(entry["scope"], owner_fd=self.owner_fd), self.state, self.cancel),
                                 self.generation(entry))
            busy.add(account)
            provider_busy.setdefault(provider, set()).add(identity)

    def in_flight(self):
        return list(self.vibepulse.pending.values()) + [future for future, _ in self.pending.values()]

    def write(self) -> dict:
        grouped = {}
        for key, entry in self.bindings.items():
            cached = self.cache.get(key, {})
            result = cached.get("result")
            provider = entry["scope"].get("row", entry["scope"]["provider"])
            if not result:
                # Nothing is being read while requests are paused. Pool rows keep the
                # default because render reports other pool states as failures.
                paused = self.preferences_error and provider not in TEAMCLAUDE
                state = cached.get("state", "Limits unavailable" if paused else "Reading usage")
                group = grouped.setdefault((provider, state), {"provider": provider, "state": state, "tabs": set()})
            else:
                group_key = (provider, result["account"])
                group = grouped.setdefault(group_key, dict(result, state=cached.get("state", "Measured"), tabs=set()))
                if result["observed_at"] > group["observed_at"]:
                    group.pop("resets", None)
                    group.update(result, state=cached.get("state", "Measured"))
            group["tabs"].update(entry["tabs"])
        for (provider, state), tabs in self.notices.items():
            group = grouped.setdefault((provider, state), {"provider": provider, "state": state, "tabs": set()})
            group["tabs"].update(tabs)
        rows = [dict(row, tabs=len(row["tabs"])) for row in grouped.values()]
        if not self.validated:
            rows = self.prior_rows
        rows.sort(key=lambda row: (row["provider"], row.get("account", ""), row["state"]))
        membership = ([{"provider": entry["scope"].get("row", entry["scope"]["provider"]), "tabs": sorted(entry["tabs"])}
                       for entry in self.bindings.values()]
                      + [{"provider": provider, "tabs": sorted(tabs)} for (provider, _), tabs in self.notices.items()])
        if not self.validated:
            membership = self.prior_membership
        snapshot = {**self.vibepulse.snapshot(self.excluded),
                    "schema": 1, "server": self.server, "observed_at": time.time(), "scan_failed": self.scan_error,
                    "rows": rows, "bindings": self.cache, "membership": membership}
        if self.preferences_error:
            snapshot["preferences_error"] = self.preferences_error
        field.write_json(self.shared / "snapshot.json", snapshot)
        return snapshot

    def close(self) -> None:
        self.cancel.set()
        self.pool.shutdown(wait=True, cancel_futures=True)


def recheck_vibepulse(shared: Path, value: dict) -> dict:
    if any(key.startswith("vibepulse_") for key in value):
        try:
            preferences = read_preferences(shared)
        except (OSError, ValueError):
            source = VibePulse(cached=value, cache_only=True)
            excluded = []
        else:
            source = VibePulse(preferences.get("vibepulse_export"), value)
            excluded = preferences.get("excluded_providers")
        value = {k: v for k, v in value.items() if not k.startswith("vibepulse_")}
        value.update(source.snapshot({v for v in excluded if isinstance(v, str)} if isinstance(excluded, list) else set()))
    return value


def cached_snapshot(shared: Path, server: dict) -> dict:
    value = field.read_json(shared / "snapshot.json", {})
    value = recheck_vibepulse(shared, value)
    if value.get("server") != server:
        return {"rows": [], "no_reading": True}
    return value


def saved_resets(rows: list[dict], now: float) -> dict | None:
    """A service's saved usage resets across its logins, or None when none report them."""
    reported = [row["resets"] for row in rows if isinstance(row.get("resets"), dict)]
    if not reported:
        return None
    stale = any(now - row.get("observed_at", 0) >= 120 or row.get("state") != "Measured"
                for row in rows if isinstance(row.get("resets"), dict))
    held = [value for value in reported if value.get("count")]
    dated = [value["expires_at"] for value in held if value.get("expires_at")]
    # Any other login could hold an older reset, including one still reading or
    # unreadable, so a login without a report or a date already past makes the
    # oldest unknown.
    known = (len(reported) == len(rows) and all(value.get("expiry_known") for value in held)
             and all(when > now for when in dated))
    return {"count": sum(value.get("count", 0) for value in reported), "known": known, "stale": stale,
            "expires_at": min(dated) if known and dated else None}


def cells(text: str) -> int:
    return sum(map(cell_width, TOKENS.findall(text)))


def vibepulse_view(snapshot: dict, now: float, width: int, zone: tzinfo | None,
                   style) -> tuple[list[str], bool]:
    """VibePulse's limits, spend and export note, and whether there are figures among them."""
    from zoneinfo import ZoneInfo

    def read_time(value: float, where: tzinfo | None, suffix: str) -> str:
        try:
            local = datetime.fromtimestamp(value, timezone.utc).astimezone(where)
            today = datetime.fromtimestamp(now, timezone.utc).astimezone(where).date()
        except (ValueError, OverflowError, OSError):
            return "--"
        date = "" if local.date() == today else f"{local:%b} {local.day} "
        return date + local.strftime("%H:%M" + suffix)

    def stale_note(stale: dict) -> list[tuple[str, str]]:
        times = {}
        for name, when in stale.items():
            times.setdefault(when, []).append(name)
        groups = "; ".join(f"read {when}: {', '.join(names)}" for when, names in times.items())
        return [(f"* Stale, {groups}.", "33")] if groups else []

    # Each section is a title, (label, value, color, stale) rows, and (text, color) footnotes.
    sections = []
    limits = snapshot.get("vibepulse_limits") or {}
    rows, stale, accounts = [], {}, {}
    # The opaque account key only keeps the numbering stable; it is never shown.
    for reading in sorted(limits.get("readings", []), key=lambda item: (item["provider"], item["accountKey"])):
        provider = reading["provider"]
        accounts[provider] = accounts.get(provider, 0) + 1
        name = f"{NAMES.get(provider, field.clean(provider))} {accounts[provider]}"
        old = reading["stale"] or now - reading["observedAt"] > 2 * limits["refreshSeconds"]
        for window in reading["windows"]:
            reset, label = window.get("resetsAt"), f"{name} · {field.clean(window['name'])}"
            if reset is not None and now >= reset:
                value, code = "reset passed", "2"
            else:
                label += "" if reset is None else f" · resets {read_time(reset, zone, ' %Z')}"
                left = 100 - window["usedPercent"]
                value, code = f"{left:g}% left", "1;31" if left <= 10 else "1;33" if left <= 25 else "1"
            rows.append((label, value, code, old))
            if old:
                stale[name] = read_time(reading["observedAt"], zone, " %Z")
    if rows:
        sections.append(("VibePulse limits", rows, stale_note(stale)))

    spend = snapshot.get("vibepulse_spend") or {}
    if spend.get("agents"):
        title = f"Estimated spend · {field.clean(spend['scope'])} source · all its accounts and machines"
        rows, stale, notes = [], {}, []
        try:
            where, suffix = ZoneInfo(spend["timeZone"]), ""
        except (KeyError, ValueError, OSError):
            # No time zone database: show local time and say which zone it is.
            where, suffix = zone, " %Z"
        # A set-back clock is checked in the reporting zone only; without a zone database, dayEnd alone applies.
        if now >= spend["dayEnd"] or not suffix and datetime.fromtimestamp(now, where).date().isoformat() != spend["day"]:
            notes = [("Waiting for VibePulse to read the new day.", "33")]
        else:
            currency = field.clean(spend["currency"])
            for agent in spend["agents"]:
                label, cost, seen = field.clean(agent["label"]), agent.get("cost"), agent.get("observedAt")
                old = seen is not None and now - seen > 2 * spend["refreshSeconds"]
                if cost is None:
                    value, code = "Unknown", "2"
                else:
                    value, code = f"< {currency} 0.01" if 0 < cost < .01 else f"{currency} {cost:.2f}", ""
                rows.append((label, value, code, old))
                if old:
                    stale[label] = read_time(seen, where, suffix)
            day = datetime.strptime(spend["day"], "%Y-%m-%d")
            footer = f"{day:%b} {day.day}, {field.clean(spend['timeZone'])}."
            footer += f" Read {read_time(spend['observedAt'], where, suffix)}."
            footer += f" Automated sessions {'on' if spend['includeAutomated'] else 'off'}."
            notes = [(footer, ""), *stale_note(stale)]
        sections.append((title, rows, notes))

    # Both sections share one right edge for their values.
    needed = [cells(label) + len(value) + 2 + old for _, rows, _ in sections for label, value, _, old in rows]
    right = min(width, max([32, *needed]))
    lines = []

    def wrapped(text: str, code: str):
        lines.extend(style(line, code) if code else line for line in field.wrap_cells(text, width))

    for title, rows, notes in sections:
        if lines:
            lines.append("")
        wrapped(title, "1")
        # Unmarked values keep a blank where a stale one has its asterisk.
        marked = any(old for *_, old in rows)
        for label, value, code, old in rows:
            value += "*" if old else ""
            end = right - (marked and not old)
            first, *rest = list(field.wrap_cells(label, max(2, end - len(value) - 2))) or [""]
            lines.extend([first + " " * (end - len(value) - cells(first)) + (style(value, code) if code else value), *rest])
        for text, code in notes:
            wrapped(text, code)
    if snapshot.get("vibepulse_no_spend"):
        if lines:
            lines.append("")
        wrapped("VibePulse: No current spend saved. Refresh VibePulse.", "33")
    if snapshot.get("vibepulse_error"):
        if lines:
            lines.append("")
        wrapped("VibePulse: " + field.clean(snapshot["vibepulse_error"], 500), "33")
    return lines, bool(sections)


def render(snapshot: dict, now: float | None = None, width: int | None = None,
           color: bool = False, zone: tzinfo | None = None) -> str:
    """Show percentages left and weekly resets, one row per service."""
    import textwrap
    now = time.time() if now is None else now
    width = max(20, width or shutil.get_terminal_size((88, 24)).columns)
    color = color and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"

    def style(text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if color else text

    lines = ["Local agents only."] if os.environ.get("LANTERN_VIEW_SCOPE") == "local" else []
    if snapshot.get("scan_failed"):
        lines += [style(line, "33") for line in textwrap.wrap("Herdr scan failed. Plan data is not current.", width)]
    if snapshot.get("preferences_error"):
        lines += [style(line, "33") for line in textwrap.wrap(snapshot["preferences_error"], width)]
    if snapshot.get("no_reading"):
        hint = "No reading yet. To get one, run: sh bin/plan-usage collect"
        return "\n".join(lines + textwrap.wrap(hint, width, break_on_hyphens=False)) + "\n"
    services = {}
    for row in snapshot.get("rows", []):
        name = NAMES.get(row["provider"], field.clean(row["provider"]))
        services.setdefault(name, []).append(row)
    extra, has_extra = vibepulse_view(snapshot, now, width, zone, style)
    if not services:
        if not has_extra:
            lines.append("No open service plans.")
        if extra:
            lines += [""] * bool(lines) + extra
        return "\n".join(lines) + "\n"
    saved_by_service = {name: saved_resets(rows, now) for name, rows in services.items()}
    if snapshot.get("scan_failed"):
        for saved in saved_by_service.values():
            if saved:
                saved["stale"] = True
    any_resets = any(saved and saved["count"] for saved in saved_by_service.values())
    teamclaude = any(row["provider"] in TEAMCLAUDE for row in snapshot["rows"])
    show_resets = width >= 39
    full_labels = width >= (50 if show_resets else 32)
    reset_columns = any_resets and full_labels and show_resets and width >= 69
    gap = "  " if full_labels else " "
    widths = [7, 12, 9] if full_labels else [7, width - 14, 5]
    heading = ["Service", "Session left", "Week left"] if full_labels else ["Service", "Sess", "Week"]
    if show_resets:
        gap = "  "
        widths = [7, 12, 9, 16] if full_labels else [7, 5, 5, 16]
        heading.append("Week resets")
    elif not full_labels:
        lines.append("Percent left.")
    if reset_columns:
        widths += [6, 9]
        heading += ["Resets", "Expires"]
    # The pool label and stale percentages need extra room without moving
    # native columns or changing the widths at which reset credits appear.
    if full_labels:
        pool_widths = [8, 11, *widths[2:]]
    elif show_resets:
        pool_widths = [8, 6, 6, 16]
    elif width < 22:
        pool_widths = [width - 14, 6, 6]
    else:
        pool_widths = [8, width - 16, 6]

    def align(text: str, index: int, size: int) -> str:
        if index in (1, 2, 4):
            return text.rjust(size)
        return text if index == len(widths) - 1 else text.ljust(size)

    lines.append(style(gap.join(align(t, i, w) for i, (t, w) in enumerate(zip(heading, widths))).rstrip(), "1"))
    lines.append(style(gap.join("-" * w for w in widths), "2"))
    notes = [] if show_resets or all(row["provider"] in TEAMCLAUDE for row in snapshot["rows"]) else ["Widen pane for weekly reset times."]
    infos = []

    def add(cells: list[str], codes: list[str], pooled: bool):
        columns = pool_widths if pooled else widths
        spacing = " " if pooled and not full_labels else gap
        parts = [textwrap.wrap(field.clean(cell, 500), width=w) or [""] for cell, w in zip(cells, columns)]
        for index in range(max(map(len, parts))):
            values = [part[index] if index < len(part) else "" for part in parts]
            lines.append(spacing.join(style(align(value, i, w), codes[i]) if codes[i] else align(value, i, w)
                                      for i, (value, w) in enumerate(zip(values, columns))).rstrip())

    def period(value: dict) -> str | None:
        minutes = value.get("minutes")
        label = str(value.get("label", "")).lower()
        # A limit's name can mention another period, so a known duration decides first.
        if minutes == 43200:
            return "month"
        if minutes == 10080:
            return "week"
        if isinstance(minutes, (int, float)) and 0 < minutes < 1440:
            return "session"
        if "week" in label:
            return "week"
        if (any(term in label for term in ("session", "5 hours", "5h"))
                or minutes is None and str(value.get("id", "")).endswith("primary")):
            return "session"
        return None

    def allowance(value: dict | None, stale: bool) -> tuple[str, str]:
        if value is None:
            return "--", "2"
        remaining = value["remaining"]
        code = "1;31" if remaining <= 10 else "1;33" if remaining <= 25 else "1"
        return f"{remaining:g}%" + ("*" if stale else ""), code

    def reset_time(resets: set) -> str:
        # The marker outranks any tied time, and must be found before times are compared.
        if sources.RESET_NEEDS_TZDATA in resets:
            return sources.RESET_NEEDS_TZDATA
        if not resets or None in resets or any(value <= now for value in resets):
            return "--"
        if len(resets) > 1:
            return "Varies"
        try:
            local = datetime.fromtimestamp(next(iter(resets)), timezone.utc).astimezone(zone)
            text = local.strftime("%a %H:%M %Z")
            # Some local zone names exceed the fixed column width.
            return text if len(text) <= 16 else local.strftime("%a %H:%M %z")
        except (ValueError, OverflowError, OSError):
            return "--"

    def day(value: float) -> str:
        try:
            local = datetime.fromtimestamp(value, timezone.utc).astimezone(zone)
        except (ValueError, OverflowError, OSError):
            return "--"
        return f"{local:%b} {local.day}"

    def expiry(saved: dict | None) -> str:
        if not saved or saved["stale"] or not saved["count"] or not saved["known"]:
            return "--"
        return day(saved["expires_at"]) if saved["expires_at"] else "No expiry"

    def reset_note(name: str, saved: dict) -> str:
        count = saved["count"]
        text = f"{name}: {count} reset{'s' if count != 1 else ''}."
        if saved["known"] and saved["expires_at"]:
            return text + (" The oldest expires " if count != 1 else " It expires ") + day(saved["expires_at"]) + "."
        if saved["known"]:
            return text + (" They don't expire." if count != 1 else " It doesn't expire.")
        return text

    teamclaude_stale = False
    failed = {row.get("state") for row in snapshot.get("rows", [])
              if row["provider"] in TEAMCLAUDE} - {None, "Measured", "Reading usage"}
    order = {name: i for i, name in enumerate(("Claude", "OpenAI", "TC pool", "TC Codex", "Grok", "Google", "Fugu"))}
    waiting = []
    for name in sorted(services, key=lambda key: (order.get(key, 99), key)):
        accounts = sorted(services[name], key=lambda row: not bool(row.get("windows")))
        selected = {}
        stale = False
        notices = set()
        pooled = any(row["provider"] in TEAMCLAUDE for row in accounts)
        for row in accounts:
            if not row.get("windows"):
                notices.add(field.clean(row.get("state", "Limits unavailable")))
                continue
            age = max(0, now - row["observed_at"])
            row_stale = age >= 120 or snapshot.get("scan_failed") or row.get("state") != "Measured"
            # Even a higher cached allowance can change which login limits the service.
            stale = stale or row_stale
            for label in ("session", "week", "month"):
                candidates = [value for value in row["windows"] if period(value) == label]
                if row["provider"] == "claude":
                    candidates = [value for value in candidates
                                  if value.get("scope") == "service" or value.get("id") in ("primary", "secondary")]
                for value in candidates:
                    reset = value.get("reset_at")
                    outdated = row_stale or bool(reset and reset <= now)
                    if value.get("reset_needs_tzdata"):
                        reset = sources.RESET_NEEDS_TZDATA
                    previous = selected.get(label)
                    if previous is None or value["remaining"] < previous[0]["remaining"]:
                        selected[label] = (value, outdated, {reset})
                    elif value["remaining"] == previous[0]["remaining"]:
                        selected[label] = (previous[0], previous[1] or outdated, previous[2] | {reset})
        # The table has no month column, so a monthly limit gets its own line.
        if "month" in selected:
            value, outdated, resets = selected["month"]
            stale = stale or outdated
            left, _ = allowance(value, outdated)
            reset = reset_time(resets)
            if reset not in ("--", "Varies", sources.RESET_NEEDS_TZDATA):
                reset = day(next(iter(resets)))  # A weekday would not say which week of the month.
            if reset != sources.RESET_NEEDS_TZDATA:
                reset = f"resets {reset}"
            infos.append(f"{name}: {left} month left; {reset}.")
        label = name
        if pooled and len(name) > pool_widths[0]:
            label = "TC Cdx" if name == "TC Codex" else "TC Cld"
        values, codes = [label], ["1"]
        for label in ("session", "week"):
            value, outdated, _ = selected.get(label, (None, False, set()))
            stale = stale or outdated
            left, code = allowance(value, outdated)
            values.append(left)
            codes.append(code)
        if show_resets:
            values.append("--" if pooled else reset_time(selected.get("week", (None, False, set()))[2]))
            codes.append("" if values[-1] not in ("--", "Varies") else "2")
        if name == "Claude":
            model_windows = {}
            for row in accounts:
                for value in row.get("windows", []):
                    if value.get("scope") == "service" or (value.get("scope") != "model" and value.get("id") in ("primary", "secondary")):
                        continue
                    if period(value) != "week":
                        continue
                    label = str(value.get("label", "Model")).removesuffix(" only")
                    old = model_windows.get(label)
                    reset = value.get("reset_at")
                    outdated = (now - row.get("observed_at", 0) >= 120 or row.get("state") != "Measured"
                                or snapshot.get("scan_failed") or bool(reset and reset <= now))
                    if value.get("reset_needs_tzdata"):
                        reset = sources.RESET_NEEDS_TZDATA
                    if old is None or value["remaining"] < old[0]["remaining"]:
                        model_windows[label] = (value, outdated, {reset})
                    elif value["remaining"] == old[0]["remaining"]:
                        model_windows[label] = (old[0], old[1] or outdated, old[2] | {reset})
            for label, (value, outdated, resets) in sorted(model_windows.items()):
                stale = stale or outdated
                left, _ = allowance(value, outdated)
                reset = reset_time(resets)
                if reset != sources.RESET_NEEDS_TZDATA:
                    reset = f"resets {reset}"
                infos.append(f"Claude {field.clean(label)}: {left} week left; {reset}.")
        saved = saved_by_service[name]
        stale = stale or bool(saved and saved["stale"])
        if reset_columns:
            values += [("--*" if saved["stale"] else str(saved["count"])) if saved else "--", expiry(saved)]
            codes += ["" if saved else "2", "2" if values[-1] == "--" else ""]
        add(values, codes, pooled)
        if any_resets and not reset_columns and saved and saved["count"] and not saved["stale"]:
            infos.append(reset_note(name, saved))
        if pooled:
            # TeamClaude rows share one footer line instead of per-service notes.
            teamclaude_stale = teamclaude_stale or stale
            continue
        if stale:
            waiting.append(name)
        if not selected:
            notes.append(f"{name}: {', '.join(sorted(notices)) or 'Limits unavailable'}.")
        else:
            # Unreadable or unsupported extra tabs do not invalidate measured plans.
            errors = notices - {"Account unknown", "Limits unavailable", "Reading usage", *sources.DEPENDENCY_STATES}
            if errors:
                notes.append(f"{name}: {', '.join(sorted(errors))}.")
    if teamclaude:
        configuration_errors = failed - {"Sign in required", "Last update failed", "Limits unavailable", "Account unknown"}
        if configuration_errors:
            footer = ", ".join(sorted(configuration_errors)) + "."
        elif failed:
            statuses = ["denied"] if "Sign in required" in failed else []
            if failed - {"Sign in required"}:
                statuses.append("failed")
            status = ", ".join(statuses)
            footer = f"TC {status}, * stale" if teamclaude_stale else f"TeamClaude: {status}"
        else:
            footer = "TeamClaude (* stale)" if teamclaude_stale else "Source: TeamClaude."
        infos.insert(0, footer)
    if waiting:
        notes.insert(0, "* Waiting for fresh limits: " + ", ".join(waiting) + ".")
    if notes or infos:
        lines.append("")
        for info in infos:
            lines.extend(textwrap.wrap(info, width))
        for note in dict.fromkeys(notes):
            lines.extend(style(line, "33") for line in textwrap.wrap(note, width))
    if extra:
        lines += ["", *extra]
    return "\n".join(lines).rstrip() + "\n"


def run(state: Path, binary: str, watch: bool, stop: threading.Event, interval: float) -> None:
    lock, collector, shared, server = None, None, None, None
    shown = None  # This watcher's last table from a validated scan
    screen = Readout(stop) if watch else None
    if screen:
        screen.__enter__()
    try:
        while not stop.is_set():
            try:
                current = runtime.server_identity(binary, 2)
                if server != current:
                    shown = None
                    if collector:
                        collector.close()
                        collector = None
                    if lock:
                        lock.close()
                    server = current
                    shared = runtime.shared_dir(server)
                    lock = runtime.FileLock(shared / "collector.lock")
                if not collector and lock.acquire():
                    collector = Collector(state, shared, binary, server, owner_fd=lock.fd)
                if collector:
                    collector.scan()
                    collector.drain()
                    if not watch:
                        for value in collector.cache.values():
                            value["next_at"] = 0
                    collector.schedule(force=not watch)
                    if not watch:
                        deadline = time.monotonic() + 102
                        next_scan = time.monotonic() + 5
                        while collector.in_flight() and time.monotonic() < deadline and not stop.is_set():
                            stop.wait(0.1)
                            if time.monotonic() >= next_scan or any(future.done() for future in collector.in_flight()):
                                collector.scan()
                                next_scan = time.monotonic() + 5
                            collector.drain()
                            collector.schedule()
                        # A closure or auth change during the fetch must remove it.
                        collector.scan()
                        collector.drain()
                    # A failed save must not bring back a table this scan replaced.
                    shown = None
                    snapshot = collector.write()
                    shown = snapshot if collector.validated else None
                else:
                    snapshot = cached_snapshot(shared, server)
                output = render(snapshot, color=watch and os.isatty(1))
            except (RuntimeError, OSError, ValueError) as exc:
                # A slow Herdr keeps the last validated table, marked out of date. Values this
                # watcher never validated, such as another watcher's snapshot, stay hidden.
                if shown:
                    snapshot = recheck_vibepulse(shared, dict(shown, scan_failed=True))
                    output = render(snapshot, color=watch and os.isatty(1))
                else:
                    output = "Plan Usage\n" + field.clean(exc, 180) + "\n"
            if screen:
                screen.draw(output)
            else:
                print(output, end="", flush=True)
            if not watch:
                break
            screen.wait(max(0.1, interval))
    finally:
        if screen:
            screen.__exit__()
        if collector:
            collector.close()
        if lock:
            lock.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", default=os.environ.get("LANTERN_HERD_STATE_DIR", ""))
    parser.add_argument("--herdr", default=str(Path(__file__).with_name("herdr")))
    sub = parser.add_subparsers(dest="command", required=True)
    watch = sub.add_parser("watch")
    watch.add_argument("--interval", type=float, default=5)
    for command in ("refresh", "collect", "pane", "install"):
        sub.add_parser(command)
    args = parser.parse_args()
    if args.command == "watch" and (not math.isfinite(args.interval) or args.interval <= 0):
        parser.error("--interval must be positive and finite")
    default = Path(os.environ.get("HERDR_PLUGIN_STATE_DIR", Path.home() / ".local/state/herdr/plugins/aigora.lantern")) / "herd"
    state = runtime.private_dir(Path(args.state_dir) if args.state_dir else default)
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):
        signal.signal(signum, lambda *_: stop.set())
    try:
        if args.command == "install":
            print(sources.install(state))
        elif args.command == "pane":
            from lantern_views import open_view
            pane, _ = open_view(state, Path(__file__).resolve().parent.parent, args.herdr, 15, "usage")
            print(pane)
        elif args.command == "refresh":
            server = runtime.server_identity(args.herdr, 2)
            print(render(cached_snapshot(runtime.shared_dir(server), server)), end="")
        else:
            if args.command == "watch":
                from lantern_views import record_watcher
                record_watcher(state, "usage")
            run(state, args.herdr, args.command == "watch", stop, getattr(args, "interval", 5))
        return 0
    except (RuntimeError, OSError, ValueError) as exc:
        print("plan-usage: " + field.clean(exc, 180), file=__import__("sys").stderr)
        return 1


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
