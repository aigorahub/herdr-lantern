"""Coalesce scoped Forge observations into requests to recheck Lantern's monitor."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import threading
from pathlib import Path
from uuid import UUID

import field_status as field
import kata_runtime

UNAVAILABLE = "Forge unavailable · check the watch settings, CLI and local daemon"
LINE_LIMIT = 1024 * 1024


def unique(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError
    return data


def invalid_number(value):
    raise ValueError


def decode(text):
    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid_number)


def identifier(value):
    if not isinstance(value, str) or not value.strip() or field.CONTROL.search(value):
        raise ValueError
    return value


def timestamp(value):
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z", value):
        raise ValueError
    field.parse_schedule_time(value)
    return value


def positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError
    return value


def failed_head(failure):
    repo = failure["repo"]
    provider, host = identifier(repo["provider"]), identifier(repo["platform_host"])
    if (provider, host) == ("bitbucket", "bitbucket.org"):
        key = repo["bitbucket_repository_uuid"]
        numeric = repo.get("platform_repo_id", 0)
        if type(numeric) is not int or numeric != 0 or not isinstance(key, str):
            raise ValueError
        parsed = UUID(key)
        if not parsed.int or str(parsed) != key:
            raise ValueError
    else:
        key = positive(repo["platform_repo_id"])
        if repo.get("bitbucket_repository_uuid"):
            raise ValueError
    head = failure["head_sha"]
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", head) or not head.strip("0"):
        raise ValueError
    timestamp(failure["ci_observed_at"])
    return provider, host, key, positive(failure["number"]), head


def snapshot(data, workspaces):
    workspace, reason = data["workspace_id"], data["reason"]
    if (type(data["version"]) is not int or data["version"] != 1 or workspace not in workspaces
            or reason not in ("initial", "change", "resync", "disconnected")):
        raise ValueError
    timestamp(data["observed_at"])
    failures = data.get("failures", [])
    if not all(isinstance(items, list) for items in (data["sessions"], failures, data["unknown"])):
        raise ValueError
    missing = set()
    for item in data["unknown"]:
        if (item["component"] not in ("sessions", "stream", "ci")
                or item["code"] not in ("unavailable", "invalid", "ambiguous")
                or ("http_status" in item and type(item["http_status"]) is not int)):
            raise ValueError
        missing.add(item["component"])
    if reason == "disconnected" or "stream" in missing:
        return workspace, False, set(), True

    attention, seen = set(), set()
    for row in data["sessions"]:
        key = tuple(identifier(row[k]) for k in ("agent", "session_id", "runtime_session_key"))
        state = row["state"]
        stall = row.get("possible_stall", False)
        if (key in seen or state not in ("idle", "working", "waiting", "input", "approval", "done")
                or type(stall) is not bool or (stall and state != "working")):
            raise ValueError
        seen.add(key)
        updated = timestamp(row["updated_at"])
        if "sessions" not in missing and (stall or state in ("input", "approval", "done")):
            attention.add((key, state, updated if state == "done" else None))
    if "ci" not in missing:
        attention.update(failed_head(item) for item in failures)
    return workspace, reason in ("initial", "resync"), attention, bool(missing)


class ForgeObserver:
    def __init__(self, state: Path):
        self.state = state
        self.lock = threading.Lock()
        self.pending = False
        self.notice = ""
        self.child = self.reader = self.args = None
        self.minute = None
        try:
            home = field.read_json(state / "home.json", {})
            directory = kata_runtime.home_config_dir(home)
            if not directory:
                return
            path = directory / "forge-watch.json"
            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode) or (os.name != "nt" and mode & 0o077):
                raise ValueError
            config = decode(path.read_text(encoding="utf-8"))
            self.uid = identifier(config["project_uid"])
            self.workspaces = config["workspaces"]
            if not isinstance(self.workspaces, list) or not self.workspaces:
                raise ValueError
            args = ["agent", "events"]
            for workspace in self.workspaces:
                args.extend(["--workspace", identifier(workspace)])
            if len(set(self.workspaces)) != len(self.workspaces):
                raise ValueError
            if "stall_after" in config:
                args.extend(["--stall-after", identifier(config["stall_after"])])
            # Opening the other readouts updates layout fields after Field Status starts.
            self.home = {key: identifier(home[key]) for key in ("instance", "terminal", "config", "helper_binary")}
            self.chat = field.read_json(state / "chat-start.json", {})
            self.args = args
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            self.notice = UNAVAILABLE

    def observe(self, project, runtime, uid):
        # The schedule worker checks the binding before selection and again before sending.
        if not self.args:
            return False
        try:
            home = field.read_json(self.state / "home.json", {})
            chat = field.read_json(self.state / "chat-start.json", {})
            if (not runtime or not project or (uid and uid != self.uid)
                    or any(home.get(k) != v for k, v in self.home.items())
                    or (chat and chat.get("terminal") != self.home["terminal"])
                    or any(chat.get(k) != v for k, v in self.chat.items())):
                self.close()
                return False
            # desktop.record_start writes the launcher receipt before Kata adds the binding.
            # During that window only accept additions to the original chat receipt.
            if not self.chat.get("target"):
                self.chat = chat
                if not chat.get("target"):
                    return False
            if (chat != self.chat or self.uid != chat.get("project_uid")
                    or project != chat.get("project")
                    or chat["target"] != field.read_json(self.state / "kata-target.json", {}).get("target")):
                self.close()
                return False
            # Binding can complete after kata_display read the unbound launcher receipt.
            if not uid:
                if self.minute is not None:
                    self.close()
                return False
            return True
        except (OSError, ValueError, RecursionError):
            self.close()
            self.notice = UNAVAILABLE
            return False

    def start(self, uid, minute):
        if not self.args or uid != self.uid or self.minute == minute:
            return
        self.minute = minute
        if self.child and self.child.poll() != 75:
            return
        if self.reader:
            self.reader.join()
        try:
            self.child = subprocess.Popen(
                [kata_runtime.executable("kenn-forge"), *self.args], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except (OSError, ValueError):
            self.close()
            self.notice = UNAVAILABLE
            return
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        current, unavailable = {}, set()
        try:
            with self.child.stdout as stream:
                while raw := stream.readline(LINE_LIMIT):
                    try:
                        if not raw.endswith(b"\n"):
                            while raw and not raw.endswith(b"\n"):
                                raw = stream.readline(LINE_LIMIT)
                            raise ValueError
                        workspace, reconcile, attention, outage = snapshot(decode(raw.decode()), self.workspaces)
                    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                        self.notice = UNAVAILABLE
                        continue
                    if outage:
                        unavailable.add(workspace)
                    else:
                        unavailable.discard(workspace)
                    self.notice = UNAVAILABLE if unavailable else ""
                    if reconcile or attention - current.get(workspace, set()):
                        with self.lock:
                            self.pending = True
                    current[workspace] = attention
        finally:
            self.notice = UNAVAILABLE
            self.child.wait()

    def poll(self) -> bool:
        with self.lock:
            pending, self.pending = self.pending, False
            return pending

    def binding_failed(self, error):
        transient = (isinstance(error, (OSError, subprocess.TimeoutExpired, kata_runtime.DeadlineExpired))
                     or isinstance(error, kata_runtime.RequestFailed) and error.exit_code in (7, 8))
        # Losing Kata must never turn a permanent Forge exit into a retry.
        if not transient or (self.child and self.child.poll() not in (None, 75)):
            self.args = None
        self.stop()
        self.notice = "Forge unavailable · check the local Kata binding"

    def close(self) -> None:
        self.args = None
        self.stop()
        self.notice = ""

    def stop(self):
        if self.child:
            if self.child.poll() is None:
                self.child.terminate()
                try:
                    self.child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait()
            self.reader.join()
            self.child = self.reader = None
        self.pending = False
