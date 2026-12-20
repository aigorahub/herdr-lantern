"""Desktop protocol and configuration boundaries. No live user processes."""
from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from types import SimpleNamespace
import io
import json
import locale
import os
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import desktop
import kata_runtime
import lantern_views
import system_resources


def terminal_missing():
    return desktop.CoreError({"data": {"kind": "not_found"}})


def desktop_platform(name):
    return patch.object(desktop, "os", SimpleNamespace(**{**vars(os), "name": name}))


@contextmanager
def wrapped_child(flags, interactive):
    shell, sleep = shutil.which("bash"), shutil.which("sleep")
    command = [shell, flags, '"$@"; exec "$0" ' + interactive, shell, sleep, "30"]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True) as parent:
        try:
            children = []
            deadline = time.monotonic() + 3
            while not children and time.monotonic() < deadline:
                children = [pid for pid in desktop.runtime.child_pids(parent.pid)
                            if desktop.process_argv(pid) == command[4:]]
                if not children:
                    time.sleep(0.02)
            child, = children
            yield command, parent.pid, child
        finally:
            try:
                os.killpg(parent.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


class ReadoutHome:
    def __init__(self, state, roles, platform):
        self.state = state
        self.record = {"terminal": "t1", "instance": "instance", "layout_ready": True}
        self.panes = {"p1": "t1"}
        self.terminals = {}
        self.starts = {}
        self.live_argv = {}
        self.get_replies = {}
        self.actions = []
        self.next_pane = count(5)
        self.kill_state = "finished"
        self.kill_error = None
        self.exit_process = True
        self.code = lantern_views.code_stamp(desktop.ROOT)
        for index, role in enumerate(roles, 2):
            pane, address = f"p{index}", f"t{index}"
            root, pid = 100 + index, 200 + index
            created = int(time.time() * 1000) - 60000
            script = {"field": "field_status.py", "usage": "plan_usage.py", "system": "system_resources.py"}[role]
            watcher = [sys.executable, str(desktop.ROOT / "bin" / script), "--state-dir", str(state)]
            if role != "system":
                watcher.extend(["--herdr", str(desktop.READER)])
            argv = ["/bin/sh", "-ic", '"$@"; exec "$0" -i', "/bin/sh", "sh",
                    str(desktop.ROOT / "bin" / "lantern-app"), role, str(state)]
            if platform == "nt":
                argv = [sys.executable, str(desktop.ROOT / "bin/desktop.py"), role, str(state)]
                foreground = argv
            else:
                foreground = [*watcher, "watch"]
            self.panes[pane] = address
            self.record[role] = {"pane": pane, "terminal": address}
            self.terminals[address] = {"address": address, "state": "live", "pid": root,
                                       "created_ms": created, "argv": argv, "cwd": str(state),
                                       "foreground": {"pid": pid, "argv": foreground}}
            self.live_argv[root] = argv
            self.starts[pid] = str(pid)
            receipt = state / f"{role}-start.json"
            receipt.write_text(json.dumps({"terminal": address, "pid": pid, "start": self.starts[pid]}))
            os.utime(receipt, (created / 1000, created / 1000))
            (state / f"{role}-watcher.json").write_text(json.dumps({"pid": pid, "code": self.code}))
        (state / "home.json").write_text(json.dumps(self.record))

    def stale(self, role):
        address = self.record[role]["terminal"]
        target = self.terminals[address]
        (self.state / f"{role}-watcher.json").write_text(
            json.dumps({"pid": target["foreground"]["pid"], "code": "old"}))
        return target

    def run(self, argv, timeout=15):
        if argv == [desktop.APP, "ls"]:
            return json.dumps({"spaces": [{"id": "s1", "tabs": [{"id": "tab1", "terminals": [
                {"pane": pane, "terminal": terminal} for pane, terminal in self.panes.items()]}]}]})
        if argv[:2] == [desktop.HC, "label"]:
            self.actions.append(("label", argv[2:]))
            return ""
        raise AssertionError(argv)

    def core(self, calls, timeout=10):
        (method, params), = calls
        if method == "terminal.list":
            return [{"terminals": [t for t in self.terminals.values() if t["state"] == "live"]}]
        if method == "terminal.get":
            address = params["terminal"]
            replies = self.get_replies.get(address)
            result = replies.pop(0) if replies else self.terminals.get(address, terminal_missing())
            if isinstance(result, BaseException):
                raise result
            return [result]
        if method == "terminal.kill":
            self.actions.append((method, params))
            target = self.terminals[params["terminal"]]
            target["state"] = self.kill_state
            if self.exit_process:
                self.starts.pop(target["foreground"]["pid"])
            if self.kill_error:
                raise self.kill_error
            return [target]
        if method == "doc.get":
            root = {"id": "root", "type": "row", "children": [
                {"type": "block", "content": {"terminal": address}} for address in self.panes.values()]}
            return [{"value": {"spaces": [{"tabs": [{"id": "tab1", "root": root}]}]}, "version": 1}]
        if method == "doc.set":
            self.actions.append((method, params))
            return [{}]
        raise AssertionError(method)

    def app(self, command, **params):
        self.actions.append((command, params))
        if command == "pane.close":
            del self.panes[params["pane"]]
        elif command == "pane.split":
            index = next(self.next_pane)
            created = {"pane": f"p{index}", "terminal": f"t{index}"}
            self.panes[created["pane"]] = created["terminal"]
            return created
        elif command not in {"space.move", "pane.focus"}:
            raise AssertionError(command)
        return {}

    def mutations(self):
        return [(method, params) for method, params in self.actions
                if method in {"terminal.kill", "pane.close", "pane.split"}]


class DesktopTests(unittest.TestCase):
    @contextmanager
    def readout_home(self, roles=("field", "usage", "system"), platform="posix"):
        with tempfile.TemporaryDirectory() as tmp, desktop_platform(platform):
            home = ReadoutHome(Path(tmp).resolve(), roles, platform)
            with patch.object(desktop, "core_calls", side_effect=home.core), \
                    patch.object(desktop, "run", side_effect=home.run), \
                    patch.object(desktop, "app", side_effect=home.app), \
                    patch.object(desktop, "process_argv", side_effect=home.live_argv.get), \
                    patch.object(desktop.runtime, "process_start", side_effect=lambda pid: home.starts.get(pid, "")), \
                    patch.object(desktop.time, "monotonic", side_effect=count(step=0.5)), \
                    patch.object(desktop.time, "sleep"):
                yield home

    def inventory(self):
        return {"spaces": [{"id": "s1", "name": "api", "machine": None,
                            "tabs": [{"id": "tab1", "name": "fix", "terminals": [
                                {"pane": "p1", "terminal": "t1", "app": "codex"},
                                {"pane": "p2", "terminal": "t2", "app": "python"}]}]}]}

    def terminals(self):
        return {"t1": {"state": "live", "cwd": "/api", "status": {"app": "codex", "state": "blocked"},
                       "status_ms": 123},
                "t2": {"state": "live", "cwd": "/api", "status": None}}

    def test_native_blocked_status_is_preserved_and_readout_is_not_an_agent(self):
        result = desktop.snapshot(self.inventory(), self.terminals(), {})
        self.assertEqual(len(result["agents"]), 1)
        self.assertEqual(result["agents"][0]["agent_status"], "blocked")
        self.assertEqual(result["agents"][0]["pane_id"], "p1")
        terminals = self.terminals()
        terminals["t1"]["status"] = {"app": "grok-build", "state": "working"}
        grok = desktop.snapshot(self.inventory(), terminals, {})["agents"][0]
        self.assertEqual((grok["agent"], grok["agent_status"]), ("grok", "working"))

    def test_bridged_legacy_agent_keeps_legacy_action_target_and_app_focus_target(self):
        terminals = self.terminals()
        binary = str(Path.cwd() / "herdr")
        terminals["t1"]["foreground"] = {"argv": [binary, "terminal", "attach", "term_old"]}
        result = desktop.snapshot(self.inventory(), terminals, {binary: {"term_old": {
            "pane_id": "w2:p3", "agent": "claude", "agent_status": "working"}}})
        agent = result["agents"][0]
        self.assertEqual((agent["pane_id"], agent["legacy_pane_id"]), ("p1", "w2:p3"))
        self.assertEqual((agent["agent"], agent["agent_status"]), ("claude", "working"))
        with self.assertRaises(RuntimeError):
            desktop.snapshot(self.inventory(), terminals, {binary: {}})

    def test_terminal_disappearing_during_read_fails_instead_of_removing_rows(self):
        with self.assertRaises(RuntimeError):
            desktop.snapshot(self.inventory(), {}, {})

    def core_replies(self, *responses):
        def run(argv, **kwargs):
            if argv[1:] == ["ls"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps(self.inventory()), "")
            requests = [json.loads(line) for line in kwargs["input"].splitlines()]
            results = {"server.status": {"pid": os.getpid(), "core": {"id": "core-1"}},
                       "terminal.list": {"terminals": [dict(t, address=a) for a, t in self.terminals().items()]}}
            # Answer in reverse order: replies are matched by id, not by position.
            lines = [json.dumps({"id": r["id"], "result": results[r["method"]]}) for r in reversed(requests)]
            return subprocess.CompletedProcess(argv, 0, "\n".join(responses or lines) + "\n", "")
        return run

    def test_world_read_and_status_read_report_the_same_core(self):
        with patch.object(desktop.subprocess, "run", side_effect=self.core_replies()):
            world = desktop.read_world()
            self.assertEqual(world.server, desktop.server_identity(2))
        self.assertEqual([agent["pane_id"] for agent in world.view["agents"]], ["p1"])

    def test_mod_pane_with_null_terminal_is_not_queried_or_counted_as_a_terminal(self):
        inventory = self.inventory()
        mod = {"pane": "p-mod", "terminal": None, "mod": "changes"}
        inventory["spaces"][0]["tabs"][0]["terminals"].insert(0, mod)
        with patch.object(self, "inventory", return_value=inventory), \
                patch.object(desktop.subprocess, "run", side_effect=self.core_replies()):
            world = desktop.read_world()
            self.assertEqual([pane["pane_id"] for pane in world.view["panes"]], ["p1", "p2"])
            self.assertIsNone(desktop.locate(inventory, None))
            self.assertEqual(desktop.locate(inventory, "t1")[2]["pane"], "p1")
            # An incomplete terminal row must still fail the read.
            del mod["mod"]
            with self.assertRaises(RuntimeError):
                desktop.read_world()

    def test_mod_without_pane_identity_cannot_clear_a_pending_review(self):
        inventory = self.inventory()
        with tempfile.TemporaryDirectory() as tmp, patch.object(self, "inventory", return_value=inventory), \
                patch.object(desktop.subprocess, "run", side_effect=self.core_replies()):
            state = Path(tmp)
            args = state, str(desktop.READER), 5, datetime.now(timezone.utc)
            prior = desktop.field.live_field(*args)
            self.assertEqual([row["pane_id"] for row in desktop.field.pending_rows(prior.rows)], ["p1"])
            path = state / "field-status-rows.json"
            saved = path.read_bytes()
            panes = inventory["spaces"][0]["tabs"][0]["terminals"]
            for fields in ({}, {"pane": " "}, {"pane": "p2"}):
                with self.subTest(fields=fields):
                    panes[0] = {"terminal": None, "mod": "files", **fields}
                    with self.assertRaises(RuntimeError):
                        desktop.field.live_field(*args)
                    self.assertEqual(path.read_bytes(), saved)

    def test_duplicate_mount_after_the_target_prevents_desktop_close(self):
        inventory = self.inventory()
        row = desktop.snapshot(inventory, self.terminals(), {})["panes"][0]
        for other in ({"pane": "p1", "terminal": None, "mod": "files"}, {"pane": "p3", "terminal": "t1"}):
            inventory["spaces"][0]["tabs"][1:] = [{"id": "tab2", "name": "other", "terminals": [other]}]
            with self.subTest(other=other), patch.object(desktop, "run", return_value=json.dumps(inventory)), \
                    patch.object(desktop, "app", side_effect=AssertionError("ambiguous pane close")):
                with self.assertRaises(RuntimeError):
                    desktop.field.close_desktop_pane(row, 2)

    def test_desktop_reads_utf8_paths_when_system_encoding_is_ansi(self):
        path = "C:/Users/Renée/🔥\u2028logs"

        def reply(argv, **kwargs):
            output = path if argv[1:] == ["ls"] else json.dumps({"id": 1, "result": {"cwd": path}}, ensure_ascii=False)
            decoded = output.encode("utf-8").decode(kwargs.get("encoding") or "cp1252")
            return subprocess.CompletedProcess(argv, 0, decoded, "")

        with patch.object(desktop.subprocess, "run", side_effect=reply):
            self.assertEqual(desktop.run([desktop.APP, "ls"]), path)
            self.assertEqual(desktop.core("terminal.get", terminal="t1")["cwd"], path)

    def test_bridged_snapshot_reads_utf8_cwd_when_system_encoding_is_ansi(self):
        binary = str(Path.cwd() / "herdr")
        terminals = self.terminals()
        terminals["t1"]["foreground"] = {"argv": [binary, "terminal", "attach", "term_old"]}
        path = "C:/Users/Łukasz"
        native = self.core_replies()

        def reply(argv, **kwargs):
            if argv != [binary, "api", "snapshot"]:
                return native(argv, **kwargs)
            pane = {"pane_id": "w2:p3", "terminal_id": "term_old", "cwd": path}
            output = json.dumps({"result": {"snapshot": {"agents": [], "panes": [pane]}}}, ensure_ascii=False)
            decoded = output.encode("utf-8").decode(kwargs.get("encoding") or "cp1252")
            return subprocess.CompletedProcess(argv, 0, decoded, "")

        with patch.object(self, "terminals", return_value=terminals), \
                patch.object(desktop.subprocess, "run", side_effect=reply):
            self.assertEqual(desktop.read_world().view["panes"][0]["cwd"], path)

    def test_finished_pane_is_left_out_and_an_unknown_terminal_still_fails_the_read(self):
        inventory = self.inventory()
        inventory["spaces"][0]["tabs"].append({"id": "tab2", "name": "ended", "terminals": [
            {"pane": "p3", "terminal": "t3", "app": "codex"}]})
        for known, reply in ((True, {"address": "t3", "state": "finished", "status": None}),
                             (False, {"code": -32000, "data": {"kind": "not_found"}, "message": "no terminal"})):
            def run(argv, **kwargs):
                if argv[1:] == ["ls"]:
                    return subprocess.CompletedProcess(argv, 0, json.dumps(inventory), "")
                lines = []
                for request in map(json.loads, kwargs["input"].splitlines()):
                    if request["method"] == "terminal.get":
                        self.assertEqual(request["params"], {"terminal": "t3"})
                        lines.append({"id": request["id"], "result" if known else "error": reply})
                    elif request["method"] == "server.status":
                        lines.append({"id": request["id"], "result": {"pid": os.getpid(), "core": {"id": "core-1"}}})
                    else:
                        lines.append({"id": request["id"], "result": {"terminals": [
                            dict(t, address=a) for a, t in self.terminals().items()]}})
                return subprocess.CompletedProcess(argv, 0, "".join(json.dumps(line) + "\n" for line in lines), "")
            with self.subTest(known=known), patch.object(desktop.subprocess, "run", side_effect=run):
                if known:
                    world = desktop.read_world()
                    self.assertEqual([agent["pane_id"] for agent in world.view["agents"]], ["p1"])
                    self.assertEqual([tab["tab_id"] for tab in world.view["tabs"]], ["tab1", "tab2"])
                else:
                    with self.assertRaisesRegex(RuntimeError, "t3 changed during the read"):
                        desktop.read_world()

    def test_slow_or_malformed_desktop_reply_is_an_ordinary_read_error(self):
        def slow(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        for reply, message in ((slow, "timed out"), (self.core_replies("not json"), "unexpected reply"),
                               (self.core_replies('{"id": 1, "result": {}}'), "unexpected reply")):
            with self.subTest(message=message), patch.object(desktop.subprocess, "run", side_effect=reply), \
                    self.assertRaisesRegex(RuntimeError, message):
                desktop.read_world()
        no_pid = self.core_replies('{"id": 1, "result": {"pid": null, "core": {"id": "c"}}}')
        with patch.object(desktop.subprocess, "run", side_effect=no_pid), \
                self.assertRaisesRegex(RuntimeError, "identity unavailable"):
            desktop.server_identity(2)

    def test_desktop_tools_are_found_when_path_lacks_the_user_folders(self):
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / ".local" / "bin"
            folder.mkdir(parents=True)
            tool = folder / ("hc.exe" if os.name == "nt" else "hc")
            tool.write_text("")
            tool.chmod(0o700)
            with patch.dict(os.environ, {"HOME": home, "USERPROFILE": home, "PATH": os.defpath}):
                self.assertEqual(Path(desktop.tool("hc")), tool)

    def test_config_is_data_and_never_runs_shell_substitutions(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "must-not-exist"
            path = Path(tmp) / "helper.conf"
            path.write_bytes(b'\r\nHELPER_KATA_PROJECT="sample"\r\n')
            self.assertEqual(desktop.read_config(path)["HELPER_KATA_PROJECT"], "sample")
            path.write_bytes('HELPER_KATA_PROJECT="café"\r\n'.encode())
            real_run = subprocess.run

            def legacy_locale(*args, **kwargs):
                if kwargs.get("text") and not kwargs.get("encoding"):
                    kwargs["encoding"] = "cp1252"
                return real_run(*args, **kwargs)

            with patch.object(subprocess, "run", legacy_locale):
                self.assertEqual(desktop.read_config(path)["HELPER_KATA_PROJECT"], "café")
            path.write_text(f'HELPER_MODEL="$(touch {marker})"\nHELPER_EFFORT="high"\n')
            with self.assertRaises(RuntimeError):
                desktop.read_config(path)
            self.assertFalse(marker.exists())

            path.write_bytes(b'HELPER_CWD="caf\xe9"\r\n')
            with patch.object(locale, "getpreferredencoding", return_value="cp1252"):
                self.assertEqual(desktop.read_config(path)["HELPER_CWD"], "café")

    def test_windows_kata_ignores_working_directory_and_batch_shims(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            trusted = root / "bin"
            trusted.mkdir()
            tools = ("kata", "sh", "hc")
            for tool in tools:
                (root / (tool + ".exe")).touch()
                (trusted / (tool + ".cmd")).touch()
            old = Path.cwd()
            shell, original_path = shutil.which("sh"), os.environ["PATH"]
            real_run = subprocess.run
            seen = []

            def run(argv, **kwargs):
                path = Path(argv[0])
                self.assertEqual(path.parent, trusted)
                seen.append(path.name)
                if path.name == "sh.exe":
                    return real_run([shell, *argv[1:]], env=dict(os.environ, PATH=original_path), **kwargs)
                data = dict(kata_api_version=1, version="1", ok=True, selected=dict(kind="local", state="ready"),
                            project=dict(name="acme", uid="p", active=True), issues=[], project_uid="p")
                return subprocess.CompletedProcess(argv, 0, json.dumps(data))

            try:
                os.chdir(root)
                with patch.dict(os.environ, PATH=os.pathsep.join(["", ".", str(trusted)]),
                                LANTERN_CONFIG_DIR=tmp, LANTERN_DESKTOP_STATE_DIR=tmp), \
                        patch.object(kata_runtime, "os", SimpleNamespace(**{**vars(os), "name": "nt"})), \
                        patch.object(subprocess, "run", run), redirect_stdout(io.StringIO()):
                    os.environ.pop("LANTERN_HC_BIN", None)
                    conf = root / "helper.conf"
                    conf.write_bytes(b'HELPER_KATA_PROJECT=""\r\nHELPER_KATA_RUNTIME=""\r\n')
                    desktop.kata_command(["doctor"])
                    self.assertFalse(seen)
                    for tool in tools:
                        with self.assertRaises(FileNotFoundError):
                            kata_runtime.windows_tool(tool)
                        native = trusted / (tool + ".exe")
                        native.touch()
                        native.chmod(0o700)
                        self.assertEqual(kata_runtime.windows_tool(tool), str(native))
                    desktop.field.write_json(root / "home.json", dict(field=dict(terminal="t2")))
                    desktop.kata_command(["on", "--project", "acme"])
                    desktop.kata_command(["doctor"])
                    self.assertEqual(set(seen), {"sh.exe", "kata.exe", "hc.exe"})
                    desktop.kata_command(["off"])
                    self.assertEqual(conf.read_bytes(), b'HELPER_KATA_PROJECT=""\r\n')
                    os.environ["LANTERN_HC_BIN"] = str(root / "custom.exe")
                    (root / "custom.exe").touch()
                    self.assertEqual(kata_runtime.windows_tool("hc"), str(root / "custom.exe"))
            finally:
                os.chdir(old)

    @contextmanager
    def supervisor(self):
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "LANTERN_DESKTOP_STATE_DIR": tmp, "LANTERN_CONFIG_DIR": tmp, "KATA_TEAMMATE": "lead"}):
            state = Path(tmp)
            (state / "helper.conf").write_text("HELPER_KATA_PROJECT=demo\nHELPER_KATA_RUNTIME=lantern\n")
            (state / "home.json").write_text(json.dumps(dict(config=tmp)))
            (state / "chat-start.json").write_text(json.dumps(dict(project="demo", project_uid="project")))
            tasks = {}
            issues = {}
            agents, terminals = [], {}
            server = dict(key="core", lifetime="SECRET")
            for i in range(9):
                ref, uid, pane, terminal = f"ab0{i}", f"task{i}", f"p{i}", f"t{i}"
                issues[ref] = dict(uid=uid, project_uid="project", short_id=ref, labels=["lantern-task"],
                                   title="SECRET", revision=12, status="open", owner="manager", teammate="lead",
                                   assignment_expires_on="2099-02-10T01:10:10Z", metadata={})
                agent = dict(pane_id=pane, terminal_id=terminal, agent="codex", agent_status="working")
                agents.append(agent)
                terminals[terminal] = dict(state="live", created_ms=1)
                tasks[pane] = dict(id=ref, project="demo", project_uid="project", issue_uid=uid,
                                   seat=dict(server=server, created_ms=1, pane_id=pane, terminal_id=terminal,
                                             agent="codex"))
            registration = state / "field-status-outcomes.json"
            registration.write_text(json.dumps(dict(tasks=tasks, outcomes={})))
            world = desktop.World(server, dict(agents=agents), terminals)
            fixture = SimpleNamespace(issues=issues, state=state, registration=registration, world=world,
                                      calls=[], partial=False, shows={}, blocked=set(), writes=[])

            def command(argv, **kwargs):
                if argv[0] == "sh":
                    return real_run(argv, **kwargs)
                fixture.calls.append(argv)
                self.assertEqual(argv[0], "kata")
                if argv[1] == "health":
                    reply = dict(ok=True, selected=dict(kind="local", state="ready"))
                elif argv[1] == "projects":
                    self.assertEqual(argv[2:], ["show", "--json", "--", "demo"])
                    reply = dict(project=dict(name="demo", uid="project", active=True))
                else:
                    self.assertEqual(argv[1], "--project=demo")
                    self.assertEqual(argv[-1], "--json")
                    op, *args = argv[2:-1]
                    if op == "list":
                        self.assertEqual(args[:9], ["--label", "lantern-task", "--status", "open", "--sort",
                                                    "created", "--limit", "100", "--include-total"])
                        second = args[9:] == ["--cursor", "page2"]
                        page = list(issues.values())[8:] if second else list(issues.values())[:8]
                        end = second and not fixture.partial
                        reply = dict(issues=page, total=len(issues), complete=end, truncated=not end,
                                     next_cursor="" if end else "page2")
                    elif op == "ready":
                        self.assertEqual(args, ["--limit", "0"])
                        candidates = getattr(fixture, "ready", issues)
                        reply = dict(issues=[i for key, i in candidates.items() if key not in fixture.blocked])
                    elif op == "whoami":
                        reply = dict(actor="manager")
                    elif op == "show":
                        reply = fixture.shows[args[0]] if args[0] in fixture.shows else dict(
                            issue=issues[args[0]], links=[])
                        if getattr(fixture, "revise_after_show", False):
                            reply = dict(reply, issue=reply["issue"].copy())
                            issues[args[0]]["revision"] += 1
                            fixture.revise_after_show = False
                    elif op == "meta":
                        if getattr(fixture, "remap", False):
                            issues["ab00"] = dict(issues["ab00"], uid="replacement", metadata={})
                            if args[1] == "task0":
                                return subprocess.CompletedProcess(argv, 1, b"", b"not found")
                        else:
                            self.assertEqual(args[:3], ["set", "task0", "lantern.checkpoint.v1"])
                        self.assertEqual(args[4:6], ["--json-value", "--if-match"])
                        revision = int(args[6])
                        fixture.writes.append(revision)
                        issue = issues["ab00"]
                        if getattr(fixture, "competitor", None):
                            issue["metadata"][args[2]] = fixture.competitor
                            issue["revision"] += 1
                        if issue["revision"] != revision:
                            return subprocess.CompletedProcess(argv, 1, b"", b"SECRET")
                        issue["metadata"][args[2]] = json.loads(args[3])
                        issue["revision"] += 1
                        if getattr(fixture, "lost", False):
                            raise subprocess.TimeoutExpired("SECRET", 1)
                        reply = dict(issue=issue, changed=True)
                    elif op == "status":
                        issue = issues[args[0]]
                        reply = dict(issue=args[0], project="demo", issue_status=issue["status"],
                                     revision=issue["revision"], actor="manager", owner=issue["owner"],
                                     hold="assigned", assignment_expires_on=issue["assignment_expires_on"])
                    else:
                        self.fail(argv)
                return subprocess.CompletedProcess(argv, 0, json.dumps(dict(reply, kata_api_version=1)).encode())

            with patch.object(subprocess, "run", command), patch.object(desktop, "read_world", return_value=world):
                yield fixture

    def test_kata_recover(self):
        with self.supervisor() as f:
            before = {p: p.read_bytes() for p in f.state.iterdir()}
            f.issues["ab01"]["assignment_expires_on"] = "2001-01-01T00:00:00Z"
            f.issues["ab02"]["uid"] = "replacement"
            f.issues["ab04"]["metadata"] = {"work.attention": "stuck", "work.attention_msg": "SECRET"}
            f.blocked.add("ab03")
            output = self.kata("recover")
            self.assertNotIn("SECRET", output)
            report = json.loads(output)
            self.assertTrue(report["complete"])
            self.assertEqual(len(report["rows"]), 9)
            rows = {r["ref"]: r for r in report["rows"]}
            self.assertEqual(report["rows"][0]["issue_uid"], "replacement")
            self.assertIn("uncheckpointed", rows["ab00"]["holds"])
            self.assertEqual(rows["ab00"]["seat"], "working")
            self.assertIn("claim_expired", rows["ab01"]["holds"])
            self.assertEqual(rows["ab02"]["seat"], "unknown")
            self.assertIn("blocked", rows["ab03"]["holds"])
            self.assertIn("stuck", rows["ab04"]["holds"])
            f.partial = True
            partial = json.loads(self.kata("recover"))
            self.assertFalse(partial["complete"])
            self.assertIn("incomplete", partial["rows"][0]["holds"])
            f.world.terminals["t0"]["created_ms"] = 2
            reused = json.loads(self.kata("recover", "ab00"))["rows"][0]
            self.assertEqual(reused["seat"], "unknown")
            self.assertEqual(before, {p: p.read_bytes() for p in f.state.iterdir()})
            f.registration.unlink()
            self.assertEqual(json.loads(self.kata("recover", "ab00"))["rows"][0]["seat"], "unknown")

    def test_kata_recover_stale_or_incomplete_ready_membership(self):
        with self.supervisor() as f:
            issue = f.issues["ab00"]
            f.ready = {"ab00": issue.copy()}
            issue.update(revision=13, metadata={"someday": True})
            for change in ({}, {"revision": 13, "status": "closed"}, {"revision": 13, "project_uid": "wrong"},
                           {"revision": None}, {"revision": 13, "project_uid": None}):
                with self.subTest(change=change), patch.dict(f.ready["ab00"], change):
                    row = json.loads(self.kata("recover", "ab00"))["rows"][0]
                    self.assertIsNone(row["ready"])
                    self.assertIn("ready_unknown", row["holds"])
            self.assertEqual(f.writes, [])

    def test_kata_recover_closed_reason_and_evidence_kinds_only(self):
        with self.supervisor() as f:
            issue = f.issues["ab00"]
            f.blocked.add("ab00")
            for reason, kinds in (("audit-no-change", ["no-change-audit"]), ("wontfix", ["refuted"]),
                                  ("duplicate", ["duplicate-of"]), ("superseded", ["superseded-by"])):
                with self.subTest(reason=reason):
                    issue.update(status="closed", closed_reason=reason)
                    evidence = [dict(type=kind, rationale="SECRET") for kind in kinds + ["SECRET"]]
                    f.shows["ab00"] = dict(issue=issue, links=[], close_evidence=evidence)
                    output = self.kata("recover", "ab00")
                    self.assertNotIn("SECRET", output)
                    row = json.loads(output)["rows"][0]
                    self.assertEqual(row["closed_reason"], reason)
                    self.assertEqual(row["evidence"], kinds)
                    self.assertIn("closed", row["holds"])

    def test_kata_recover_pending_inbox_and_desktop_outage(self):
        with self.supervisor() as f:
            with (f.state / "helper.conf").open("a") as conf:
                conf.write("HELPER_KATA_INBOX=manager/lead\n")
            requests = [{"ref": "ab00", "from": "actor", "message": "SECRET", "title": "SECRET"}]
            payload = dict(kata_api_version=1, recipient="manager/lead", requests=requests)
            popen = subprocess.Popen

            def inbox(argv, **kwargs):
                if argv[0] != "kata":
                    return popen(argv, **kwargs)
                self.assertEqual(argv, ["kata", "--project=demo", "inbox", "--for=manager/lead", "--json"])
                return popen([sys.executable, "-c", "print(" + repr(json.dumps(payload)) + ")"], **kwargs)

            with patch.object(subprocess, "Popen", inbox), patch.object(desktop, "read_world",
                                                                        side_effect=RuntimeError("SECRET")):
                output = self.kata("recover", "ab00")
                self.assertNotIn("SECRET", output)
                report = json.loads(output)
                self.assertFalse(report["complete"])
                self.assertEqual(report["pending"], ["ab00"])
                self.assertIn("inbox_pending", report["rows"][0]["holds"])
                self.assertEqual(report["rows"][0]["seat"], "unknown")

    def checkpoint(self, value, revision=12):
        with patch.object(sys, "stdin", io.StringIO(json.dumps(value))):
            result = self.kata("checkpoint", "ab00", "--if-match", str(revision))
            self.assertNotIn("SECRET", result)
            return json.loads(result)

    def test_kata_checkpoint(self):
        intent = dict(project_uid="project", issue_uid="task0", requires=[], role="lead", step=1,
                      effect="mailbox", effect_id="delivery-1", phase="intent", next="await_worker", item=None)
        with self.supervisor() as f:
            issue = f.issues["ab00"]
            for key, value in (("owner", "another"), ("uid", "other"), ("status", "closed"),
                               ("teammate", "other"), ("labels", []),
                               ("assignment_expires_on", "2000-01-02T00:00:00Z")):
                with patch.dict(issue, {key: value}):
                    self.assertFalse(self.checkpoint(intent)["new_intent"])
            for change in (dict(prompt="SECRET"), dict(role="/home/SECRET"), dict(step=True), dict(step=2),
                           dict(effect="forge"), dict(item={}), dict(requires=None), dict(issue_uid="other"),
                           dict(phase="verified"), dict(phase="received"), dict(project_uid="other")):
                self.assertFalse(self.checkpoint(intent | change)["new_intent"])
            self.assertEqual(f.writes, [])
            self.assertEqual(self.checkpoint(intent), {"state": "recorded", "new_intent": True})
            self.assertEqual(self.checkpoint(dict(intent, effect_id="race"))["state"], "conflict")
            self.assertFalse(self.checkpoint(intent)["new_intent"])
            self.assertFalse(self.checkpoint(intent, 13)["new_intent"])
            received = dict(intent, phase="received", receipt_id="delivery-1")
            for change in (dict(step=2, effect_id="another"), dict(phase="cancelled"),
                           dict(receipt_id="wrong", phase="received"), dict(received, role="other")):
                self.assertFalse(self.checkpoint(intent | change, 13)["new_intent"])
            self.assertEqual(f.writes, [12])
            self.assertEqual(self.checkpoint(received, 13)["state"], "recorded")
            self.assertNotEqual(self.checkpoint(dict(received, phase="verified"), 14)["state"], "recorded")
            verified = dict(received, phase="verified", proof="worker_result", next="verify")
            self.assertEqual(self.checkpoint(verified, 14)["state"], "recorded")
            self.assertFalse(self.checkpoint(dict(intent, step=2), 15)["new_intent"])
            f.lost = True
            second = dict(intent, step=2, effect_id="delivery-2")
            self.assertEqual(self.checkpoint(second, 15), {"state": "recorded", "new_intent": False})
            self.assertFalse(self.checkpoint(second, 16)["new_intent"])
            self.assertEqual(f.writes, [12, 13, 14, 15])
            self.assertEqual(json.loads(self.kata("recover", "ab00"))["rows"][0]["checkpoint"], second)
            issue["metadata"]["lantern.checkpoint.v2"] = {"prompt": "SECRET"}
            self.assertNotIn("SECRET", self.kata("recover", "ab00"))
            self.assertNotEqual(self.checkpoint(second, 16)["state"], "recorded")

    def test_kata_checkpoint_rejects_effect_id_from_nonadjacent_step_after_restart(self):
        intent = dict(project_uid="project", issue_uid="task0", requires=[], role="lead", step=1,
                      effect="mailbox", effect_id="first", phase="intent", next="await_worker", item=None)
        with self.supervisor() as f:
            self.assertTrue(self.checkpoint(intent)["new_intent"])
            receipt = dict(intent, phase="received", receipt_id="first")
            self.assertEqual(self.checkpoint(receipt, 13)["state"], "recorded")
            first = dict(receipt, phase="verified", proof="worker_result")
            self.assertEqual(self.checkpoint(first, 14)["state"], "recorded")
            second = dict(intent, step=2, effect_id="second", phase="verified", effect="none")
            self.assertEqual(self.checkpoint(second, 15)["state"], "recorded")
            stored = json.loads(json.dumps(f.issues["ab00"]["metadata"]))
        with self.supervisor() as f:
            f.issues["ab00"].update(revision=16, metadata=stored)
            self.assertEqual(json.loads(self.kata("recover", "ab00"))["rows"][0]["checkpoint"], second)
            with patch.dict(stored["lantern.checkpoint.v1"], prior_effect_ids=[]):
                row = json.loads(self.kata("recover", "ab00"))["rows"][0]
                self.assertIn("checkpoint_unknown", row["holds"])
                self.assertFalse(self.checkpoint(dict(intent, step=3, effect_id="third"), 16)["new_intent"])
            self.assertFalse(self.checkpoint(dict(intent, step=3), 16)["new_intent"])
            self.assertEqual(f.writes, [])
            self.assertTrue(self.checkpoint(dict(intent, step=3, effect_id="third"), 16)["new_intent"])

    def test_kata_checkpoint_rerouted_short_ref_does_not_write_replacement(self):
        with self.supervisor() as f:
            f.remap = True
            intent = dict(project_uid="project", issue_uid="task0", requires=[], role="lead", step=1,
                          effect="mailbox", effect_id="delivery1", phase="intent", next="await_worker", item=None)
            self.assertFalse(self.checkpoint(intent)["new_intent"])
            self.assertEqual(f.issues["ab00"]["uid"], "replacement")
            self.assertEqual(f.issues["ab00"]["metadata"], {})
            self.assertEqual(f.writes, [])

    def test_kata_checkpoint_cas_loser_never_wins_even_if_intents_match(self):
        intent = dict(project_uid="project", issue_uid="task0", requires=[], role="lead", step=1,
                      effect="mailbox", effect_id="id1", phase="intent", next="await_worker", item=None)
        for operation, expected in (("id1", "recorded"), ("id2", "conflict")):
            with self.subTest(operation=operation), self.supervisor() as f:
                f.competitor = dict(intent, effect_id=operation)
                self.assertEqual(self.checkpoint(intent), {"state": expected, "new_intent": False})
                self.assertEqual(f.writes, [12])
                self.assertEqual(f.issues["ab00"]["revision"], 13)

    def test_kata_recover_restart(self):
        item = dict(type="pr", provider="github", platform_host="github.example", owner="team", name="repo",
                    platform_repo_id=7, number=14, platform_external_id="pr-111")
        intent = dict(project_uid="project", issue_uid="task0", requires=[], role="lead", step=1,
                      effect="forge", executor="build", effect_id="e99f49c1-3d03-45db-8bcc-9f50148f91a6",
                      phase="intent", next="await_worker", item=item, checked_head="a" * 40,
                      detail_fetched_at="2026-01-01T12:00:00Z", ci_status="success")
        observed = dict(item=dict(item, owner="other", name="renamed", state="open", title="SECRET"),
                        platform_external_id="pr-111", pull_status=dict(head_sha="a" * 40, ci_status="success"),
                        cache=dict(detail_loaded=True, detail_fetched_at="2026-01-01T12:01:00Z"),
                        body="SECRET", events=[dict(summary="SECRET")])
        del observed["item"]["platform_external_id"]

        def restart(**overrides):
            with patch.object(sys, "stdin", io.StringIO(json.dumps(observed | overrides))):
                output = self.kata("recover", "ab00", "--forge-stdin")
                self.assertNotIn("SECRET", output)
                return json.loads(output)["rows"][0]

        with self.supervisor() as f:
            for length in (40, 64):
                with self.subTest(length=length):
                    self.assertFalse(self.checkpoint(dict(intent, checked_head="0" * length))["new_intent"])
            self.assertEqual(f.writes, [])
            f.lost = True
            self.assertEqual(self.checkpoint(intent), {"state": "recorded", "new_intent": False})
            f.world.view["agents"][0]["agent_status"] = "waiting"
            reviewer = dict(intent, role="reviewer", issue_uid="task1", effect="none", phase="verified",
                            effect_id="check-1", item=dict(item, platform_repo_id=8))
            del reviewer["executor"]
            f.issues["ab01"]["metadata"] = {"lantern.checkpoint.v1": reviewer, "work.attention": "needs-human"}
            other = json.loads(self.kata("recover"))["rows"][1]
            self.assertIn("needs-human", other["holds"])
            self.assertEqual(other["checkpoint"]["role"], "reviewer")
            before = {p: p.read_bytes() for p in f.state.iterdir()}
            renamed = restart()
            self.assertEqual(renamed["holds"], ["receipt_unknown"])
            self.assertEqual(renamed["seat"], "waiting")
            self.assertEqual(restart(), renamed)
            for changes in (dict(platform_repo_id=8), dict(platform_host="other.example")):
                row = restart(item=observed["item"] | changes)
                self.assertIn("identity_changed", row["holds"])
                self.assertNotIn("head_changed", row["holds"])
            self.assertIn("identity_changed", restart(platform_external_id="pr-222")["holds"])
            self.assertIn("identity_unknown", restart(platform_external_id="")["holds"])
            self.assertIn("cache_unknown", restart(cache=dict(detail_loaded=True,
                                                              detail_fetched_at="2025-12-31T10:11:12Z"))["holds"])
            self.assertIn("cache_unknown", restart(cache=dict(detail_loaded=False))["holds"])
            for length in (40, 64):
                missing = restart(pull_status=dict(head_sha="0" * length, ci_status="success"))
                self.assertIn("head_unknown", missing["holds"])
                self.assertIsNone(missing["observed"]["head_sha"])
            pushed = restart(pull_status=dict(head_sha="b" * 40, ci_status="failure"))
            self.assertIn("head_changed", pushed["holds"])
            self.assertIn("ci_failed", pushed["holds"])
            self.assertEqual(pushed["observed"]["head_sha"], "b" * 40)
            self.assertEqual(pushed["checkpoint"]["checked_head"], "a" * 40)
            self.assertEqual(f.writes, [12])
            self.assertEqual(before, {p: p.read_bytes() for p in f.state.iterdir()})
            f.registration.unlink()
            self.assertIn("seat_unknown", restart()["holds"])

    def test_kata_recover_requires_exact_links_and_current_confirmed_evidence(self):
        dep = dict(project_uid="project", issue_uid="task1")
        value = dict(project_uid="project", issue_uid="task0", requires=[dep], role="lead", step=1,
                     effect="none", effect_id="observed-1", phase="verified", next="review", item=None)
        with self.supervisor() as f:
            self.assertEqual(self.checkpoint(value)["state"], "recorded")
            issue, predecessor = f.issues["ab00"], f.issues["ab01"]
            links = [{"type": "blocks", "from": {"uid": "task1"}, "to": {"uid": "task0"}}]
            f.shows["ab00"] = dict(issue=issue, links=links)
            proof = f.shows["task1"] = dict(issue=predecessor)

            def holds():
                return json.loads(self.kata("recover", "ab00"))["rows"][0]["holds"]

            self.assertIn("dependency_blocked", holds())
            predecessor.update(status="closed", closed_reason="wontfix")
            proof.update(close_event_uid="event1", close_evidence=[dict(type="test", command="SECRET")])
            self.assertIn("dependency_rejected", holds())
            predecessor.update(closed_reason="done")
            self.assertEqual(holds(), [])
            with patch.dict(proof, close_evidence=[dict(type="no-change-audit", rationale="SECRET")]):
                self.assertIn("dependency_unknown", holds())
            predecessor.update(status="open")
            self.assertIn("dependency_blocked", holds())
            predecessor.update(status="closed")
            with patch.dict(proof, close_event_uid=""):
                self.assertIn("dependency_unknown", holds())
            with patch.dict(proof, close_evidence=[dict(type="test", command="")]):
                self.assertIn("dependency_unknown", holds())
            with patch.dict(predecessor, project_uid="other"):
                self.assertIn("dependency_unknown", holds())
            with patch.dict(f.shows["ab00"], links=[]):
                self.assertIn("links_changed", holds())
            with patch.dict(f.shows["ab00"], links=links * 2):
                self.assertIn("links_changed", holds())
            with patch.dict(f.shows["ab00"], links=None):
                self.assertIn("dependency_unknown", holds())
            proof["verification"] = dict(required=True, confirmed=[dict(comment="c:good", confirmations=1)],
                                         open_refutations=[])
            self.assertIn("dependency_unknown", holds())
            proof["close_evidence"] = [dict(type="confirmed", comment="c:other")]
            self.assertIn("dependency_unknown", holds())
            proof["close_evidence"] = [dict(type="confirmed", comment="c:good")]
            self.assertEqual(holds(), [])
            proof["verification"]["open_refutations"] = [{"target": "c:good"}]
            self.assertIn("dependency_unknown", holds())
            self.assertEqual(f.writes, [12])

    def test_kata_recover_opaque_provider_ids(self):
        for external in ("bb:PR/0042", "MDExOlB1bGxSZXF1ZXN0MTI="):
            with self.subTest(external=external), self.supervisor() as f:
                item = dict(type="pr", provider="github", platform_host="github.com", number=42,
                            owner="team", name="repo", platform_repo_id=7)
                saved = dict(project_uid="project", issue_uid="task0", requires=[], role="lead", step=1,
                             effect="none", effect_id="note1", phase="verified", next="review",
                             item=dict(item, platform_external_id=external), checked_head="a" * 40,
                             detail_fetched_at="2026-01-01T12:00:00Z")
                self.assertEqual(self.checkpoint(saved)["state"], "recorded")
                observed = dict(item=dict(item, state="open"), platform_external_id=external,
                                pull_status=dict(head_sha="a" * 40, ci_status="success"),
                                cache=dict(detail_loaded=True, detail_fetched_at="2026-01-01T12:01:00Z"))
                with patch.object(sys, "stdin", io.StringIO(json.dumps(observed))):
                    row = json.loads(self.kata("recover", "ab00", "--forge-stdin"))["rows"][0]
                self.assertEqual(row["holds"], [])
                self.assertEqual(row["checkpoint"]["item"]["platform_external_id"], external)

    def test_kata_recover_bitbucket_cloud_and_revision_race(self):
        item = dict(type="issue", number=7, provider="bitbucket", platform_host="bitbucket.org",
                    bitbucket_repository_uuid="5f0c6a1e-2b7d-4c3a-9e8f-0a1b2c3d4e5f",
                    owner="team", name="repo", platform_external_id="issue-7")
        value = dict(project_uid="project", issue_uid="task0", requires=[], role="lead", step=1,
                     effect="none", effect_id="note1", phase="verified", next="review", item=item,
                     detail_fetched_at="2026-01-01T12:00:00Z")
        observed = dict(item=dict(item, platform_repo_id=0, state="open"), platform_external_id="issue-7",
                        cache=dict(detail_loaded=True, detail_fetched_at="2026-01-01T12:01:00Z"))
        del observed["item"]["platform_external_id"]
        with self.supervisor() as f:
            self.assertEqual(self.checkpoint(value)["state"], "recorded")
            with patch.object(sys, "stdin", io.StringIO(json.dumps(observed))):
                row = json.loads(self.kata("recover", "ab00", "--forge-stdin"))["rows"][0]
            self.assertEqual(row["holds"], [])
            f.revise_after_show = True
            with patch.object(sys, "stdin", io.StringIO(json.dumps(observed))):
                row = json.loads(self.kata("recover", "ab00", "--forge-stdin"))["rows"][0]
            self.assertIn("revision_changed", row["holds"])
            self.assertEqual(f.writes, [12])

    def kata(self, *args, code=0):
        output = io.StringIO()
        with patch.object(sys, "argv", ["lantern-app", "kata", *args]), redirect_stdout(output), redirect_stderr(output), \
                patch.object(kata_runtime, "windows_tool", lambda name: desktop.HC if name == "hc" else name):
            result = desktop.main()
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    @patch("kata_runtime.windows_tool", lambda name: name)
    def test_kata_switch(self):
        from onboard_apply import apply

        real_run = subprocess.run
        calls = []
        project = dict(name="acme", uid="p", active=True)
        save_after = None
        daemon = "local"

        def run(argv, **kwargs):
            if argv[0] != "kata":
                result = real_run(argv, **kwargs)
                if save_after and save_after in argv:
                    conf.write_bytes(original)
                return result
            calls.append(argv)
            if argv == ["kata", "health", "--json"]:
                data = dict(ok=True, selected=dict(kind=daemon, state="ready"))
            elif argv == ["kata", "projects", "list", "--json"]:
                data = dict(projects=[project, dict(name="old", active=False)])
            elif argv == ["kata", "version", "--json"]:
                data = dict(version="v0.27.0")
            else:
                self.assertEqual(argv[:-1], ["kata", "projects", "show", "--json", "--"])
                if argv[-1] == "missing":
                    return subprocess.CompletedProcess(argv, 1)
                data = dict(project=dict(project, active=argv[-1] != "old"))
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(data, kata_api_version=1)))

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LANTERN_CONFIG_DIR": tmp,
                                                                          "LANTERN_DESKTOP_STATE_DIR": tmp}), \
                patch.object(subprocess, "run", side_effect=run), patch.object(shutil, "which") as which:
            conf = Path(tmp) / "helper.conf"
            self.kata("off")
            self.assertFalse(conf.exists())
            apply(conf, "", "", "")
            for key in ("HELPER_KATA_RUNTIME", "HELPER_KATA_INBOX", "HELPER_KATA_PROJECT_UID"):
                self.assertNotIn(key.encode(), [line.partition(b"=")[0] for line in conf.read_bytes().splitlines()])
            original = b'HELPER_SPAWN_KIND="codex"\r\nHELPER_KATA_PROJECT="monitor"\r\nHELPER_KATA_RUNTIME=""\r\n'
            conf.write_bytes(original)
            which.return_value = None
            self.assertIn("install", self.kata("on", "--project", "acme", code=1).lower())
            self.assertFalse(calls)
            self.assertEqual(conf.read_bytes(), original)
            which.return_value = "kata"
            for daemon in ("remote", "unknown"):
                calls.clear()
                self.assertIn("local", self.kata("on", "--project", "acme", "--replace-monitor", code=1))
                self.assertEqual(calls, [["kata", "health", "--json"]])
                self.assertEqual(conf.read_bytes(), original)
            daemon = "local"
            for name in ("missing", "old"):
                message = self.kata("on", "--project", name, "--replace-monitor", code=1)
                self.assertIn("acme", message)
                self.assertNotIn("old", message)
                self.assertEqual(conf.read_bytes(), original)
            self.assertIn("--replace-monitor", self.kata("on", "--project", "-alias", code=1))
            self.assertEqual(conf.read_bytes(), original)
            self.assertIn("start a new Lantern chat", self.kata("on", "--project", "-alias", "--replace-monitor"))
            self.assertEqual(calls[-1][-1], "-alias")
            settings = desktop.read_config(conf)
            self.assertEqual(settings["HELPER_KATA_PROJECT"], "acme")
            self.assertEqual(settings["HELPER_KATA_PROJECT_UID"], "p")
            self.assertEqual(settings["HELPER_KATA_RUNTIME"], "lantern")
            self.assertEqual(settings["HELPER_SPAWN_KIND"], "codex")
            self.assertNotIn(b"HELPER_KATA_INBOX=", conf.read_bytes())
            calls.clear()
            self.kata("off")
            self.assertFalse(calls)
            settings = desktop.read_config(conf)
            self.assertEqual((settings["HELPER_KATA_PROJECT"], settings["HELPER_KATA_RUNTIME"]), ("", ""))
            self.assertEqual(settings["HELPER_KATA_PROJECT_UID"], "")
            self.assertNotIn(b"HELPER_KATA_INBOX=", conf.read_bytes())
            self.assertEqual(conf.read_bytes(), b'HELPER_SPAWN_KIND="codex"\r\nHELPER_KATA_PROJECT=""\r\n')
            for save_after in ("lantern-config", "onboard"):
                with self.subTest(save_after=save_after):
                    conf.write_bytes(b'HELPER_MODEL="one"\n')
                    self.kata("on", "--project", "acme", code=1)
                    self.assertEqual(conf.read_bytes(), original)
            save_after = None
            refusals = [(value, "billing", "name") for value in ("42", "+42", " 42 ", "-7")]
            for selector, canonical, hint in [*refusals, ("alias", "a$b", "unsafe")]:
                with self.subTest(selector=selector):
                    conf.write_bytes(original)
                    project["name"] = canonical
                    message = self.kata("on", "--project", selector, "--replace-monitor", code=1)
                    self.assertIn(hint, message.lower())
                    self.assertEqual(conf.read_bytes(), original)
            project["name"] = "東京"
            conf.write_bytes(b'HELPER_CWD="caf\xe9"\r\n')
            for args in (["on", "--project", "東京", "--inbox", "team/élise"], ["status"], ["off"]):
                with self.subTest(args=args), patch.object(sys, "argv", ["lantern-app", "kata", *args]), \
                        patch.object(locale, "getpreferredencoding", return_value="cp1252"), \
                        redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="ascii")):
                    self.assertEqual(desktop.main(), 0)
                    saved = desktop.read_config(conf)
                    self.assertEqual(saved["HELPER_CWD"], "café")
                    self.assertEqual(saved["HELPER_KATA_PROJECT"], "" if args[0] == "off" else "東京")
                    self.assertEqual(saved["HELPER_KATA_INBOX"], "" if args[0] == "off" else "team/élise")

    def test_kata_inbox_is_explicit_and_cannot_replace_a_monitor(self):
        real_run = subprocess.run

        def run(argv, **kwargs):
            if argv[0] != "kata":
                return real_run(argv, **kwargs)
            data = dict(kata_api_version=1, ok=True, selected=dict(kind="local_profile", state="ready"),
                        project=dict(name="acme", uid="p", active=True), version="v0.27.0")
            return subprocess.CompletedProcess(argv, 0, json.dumps(data))

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, dict(
                LANTERN_CONFIG_DIR=tmp, LANTERN_DESKTOP_STATE_DIR=tmp, HELPER_KATA_INBOX="inherited")), \
                patch.object(subprocess, "run", run), patch.object(shutil, "which", return_value="kata"):
            conf = Path(tmp) / "helper.conf"
            original = b'HELPER_KATA_PROJECT="monitor"\r\n'
            conf.write_bytes(original)
            self.assertNotIn("inherited", self.kata("status"))
            args = ["on", "--project", "acme", "--inbox"]
            self.assertIn("--replace-monitor", self.kata(*args, "team/me", code=1))
            self.kata(*args, "--replace-monitor", "team/me", code=1)
            for address in ("", " ", "a\tb", "a\u202eb", "a$b", "界" * 43):
                self.kata(*args, address, "--replace-monitor", code=1)
            self.assertEqual(conf.read_bytes(), original)
            self.kata(*args, "team/me", "--replace-monitor")
            self.assertIn(b'HELPER_KATA_INBOX="team/me"\r\n', conf.read_bytes())
            self.assertIn("inbox: team/me", self.kata("status"))
            self.kata("on", "--project", "acme")
            self.assertIn(b'HELPER_KATA_INBOX="team/me"\r\n', conf.read_bytes())
            self.kata("off")
            self.assertEqual(desktop.read_config(conf)["HELPER_KATA_INBOX"], "")
            self.assertEqual(conf.read_bytes(), b'HELPER_KATA_PROJECT=""\r\n')

    def test_kata_status(self):
        real_run = subprocess.run
        calls = []
        home = dict(address="t1", state="live", foreground=dict(name="codex"))

        def run(argv, **kwargs):
            if argv[0] == "sh":
                return real_run(argv, **kwargs)
            if argv[0] == desktop.HC:
                return subprocess.CompletedProcess(argv, 0, json.dumps(home))
            calls.append(argv)
            if argv == ["kata", "health", "--json"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps(dict(kata_api_version=1, ok=True,
                                                           selected=dict(kind="local", state="ready"))))
            if argv == ["kata", "projects", "show", "--json", "--", "acme"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps(dict(kata_api_version=1,
                                                           project=dict(name="acme", uid="new", active=True))))
            self.assertEqual(argv, ["kata", "version", "--json"])
            return subprocess.CompletedProcess(argv, 0, '{"kata_api_version":1,"version":"v0.27.0"}')

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, dict(
                LANTERN_CONFIG_DIR=tmp, LANTERN_DESKTOP_STATE_DIR=tmp, HC_TERMINAL_ID="t1")), \
                patch.object(subprocess, "run", side_effect=run), desktop_platform("posix"), \
                patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                patch.object(desktop.os, "chdir"), patch.object(desktop.os, "execv"):
            state = Path(tmp)
            desktop.field.write_json(state / "home.json", dict(terminal="t1", config=tmp, helper_binary="codex"))
            desktop.chat()
            off = self.kata("status")
            self.assertIn("off", off)
            self.assertIn("chat: current", off)
            self.assertFalse(calls)
            (state / "helper.conf").write_bytes(b'HELPER_KATA_PROJECT="acme"\r\nHELPER_KATA_RUNTIME="lantern"\r\n')
            enabled = self.kata("status")
            for part in ("Kata record", "acme", "v0.27.0", "chat: restart to apply"):
                self.assertIn(part, enabled)
            desktop.field.write_json(state / "chat-start.json", dict(terminal="t1", project_uid="old",
                                     kata=dict(project="acme", runtime="lantern")))
            self.assertIn("project changed", self.kata("status"))
            start = dict(terminal="t1", project_uid="new", pid=os.getpid(), start=desktop.runtime.process_start(os.getpid()),
                         kata=dict(project="acme", runtime="lantern"))
            desktop.field.write_json(state / "chat-start.json", start)
            home["foreground"]["pid"] = os.getpid()
            self.assertIn("chat: current", self.kata("status"))
            desktop.field.write_json(state / "chat-start.json", dict(start, start="stale"))
            self.assertIn("restart", self.kata("status"))
            home["state"] = "exited"
            self.assertIn("chat: unknown", self.kata("status"))
            home["state"] = "live"
            desktop.field.write_json(state / "chat-start.json", dict(terminal="t1"))
            self.assertIn("chat: unknown", self.kata("status"))

    def test_kata_doctor_read_only_probes_and_issue_blockers(self):
        import kata_runtime
        real_run, calls = subprocess.run, []
        policy = dict(replica=False, mode="all", source="local")
        grants = dict(define=True, observe=True)
        caps = dict(project_uid="p", event_features=["cron_v1"], execution=policy, access=grants, project_pause=None)
        target = "lantern-" + "a" * 32
        project = dict(project=dict(name="acme", uid="p", active=True))
        health = dict(ok=True, selected=dict(kind="local", state="ready", endpoint="SECRET"))
        running, settled, jobs = [], [], []
        active = f"--project=acme cron run list --status=running --limit=100 --executor-label={target} --json"
        history = f"--project=acme cron run list --status=failed,succeeded --limit=100 --executor-label={target} --json"
        issue = dict(uid="issue", short_id="ab12", status="open", labels=[], owner="SECRET", assignment_expires_on="2099-01-01T00:00:00Z")
        show = dict(issue=issue, children=[dict(status="open")], verification=dict(required=True, confirmed=[]))
        replies = {
            "version --json": dict(version="v0.27.0"), "health --json": health,
            "projects show --json -- acme": project,
            "--project=acme list --status open --limit 1 --json": dict(issues=[]),
            "--project=acme ready --limit 1 --json": dict(issues=[]),
            "--project=acme cron capabilities --json": caps,
            "--project=acme cron job list --json": dict(jobs=jobs, project_pause=None),
            active: dict(runs=running),
            history: dict(runs=settled),
            "--project=acme show ab12 --json": show,
        }

        def run(argv, **kwargs):
            if argv[0] == "sh" and argv[3] == "lantern-config":
                return real_run(argv, **kwargs)
            calls.append(argv)
            if argv[0] == desktop.HC:
                self.assertEqual(argv[1:3], ["get", "--json"])
                return subprocess.CompletedProcess(argv, 0, json.dumps(home.terminals[argv[3]]))
            self.assertEqual(argv[0], "kata")
            self.assertNotIn("input", kwargs)
            key = " ".join(argv[1:])
            self.assertIn(key, replies)
            data = replies[key]
            if data == "timeout":
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr="SECRET")
            if isinstance(data, str):
                error = dict(kind="not_found") if data == "not_found" else dict(code=data)
                return subprocess.CompletedProcess(argv, 4 if data == "not_found" else 1, "",
                                                   json.dumps(dict(error=dict(error, message="SECRET"))))
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(data, kata_api_version=1)))

        def clock_after_running_query():
            return 30 if any("--status=running" in argv for argv in calls) else 0

        def check(*parts, ref=False):
            calls.clear()
            output = self.kata("doctor", *(["ab12"] if ref else []))
            self.assertNotIn("SECRET", output)
            for part in parts:
                self.assertIn(part, output)
            return output

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, dict(
                LANTERN_CONFIG_DIR=tmp, LANTERN_DESKTOP_STATE_DIR=tmp)), \
                patch.object(subprocess, "run", side_effect=run), patch.object(shutil, "which") as which:
            state = Path(tmp)
            conf = state / "helper.conf"
            conf.write_bytes(b'HELPER_KATA_PROJECT=""\r\nHELPER_KATA_RUNTIME=""\r\n')
            with self.subTest("off"), patch.object(subprocess, "run", side_effect=AssertionError("unexpected process")):
                check("Kata is off")
                self.assertFalse(calls)
            conf.write_bytes(b'HELPER_KATA_PROJECT="acme"\r\nHELPER_KATA_RUNTIME="lantern"\r\n')
            which.return_value = None
            with self.subTest("missing CLI"):
                check("Install Kata", "skipped")
                self.assertFalse(calls)
            which.return_value = "kata"
            health["ok"] = False
            with self.subTest("unhealthy daemon"):
                check("daemon: not ready", "skipped")
                self.assertEqual(calls, [["kata", "version", "--json"], ["kata", "health", "--json"]])
            health["ok"] = True
            with patch.dict(health["selected"], kind="remote"):
                check("remote", "local", "skipped")
                self.assertEqual(calls[-1], ["kata", "health", "--json"])
            for error, part in [("not_found", "project: not found"), ("forbidden", "project: access denied"),
                                ("timeout", "project: timed out")]:
                replies["projects show --json -- acme"] = error
                with self.subTest(error):
                    check(part, "skipped")
                    self.assertFalse(any("--project=acme" in call for call in calls))
            replies["projects show --json -- acme"] = project
            home = ReadoutHome(state, ["field"], "posix")
            instance = desktop.instance_id(state)
            desktop.field.write_json(state / "home.json", dict(home.record, instance=instance, config=tmp, helper_binary="codex"))
            desktop.field.write_json(state / "kata-target.json", dict(target=target))
            desktop.field.write_json(state / "chat-start.json", dict(terminal="t1", project="acme", project_uid="p", target=target,
                                     pid=os.getpid(), start=desktop.runtime.process_start(os.getpid()),
                                     created_ms=1, kata=dict(project="acme", runtime="lantern")))
            chat = home.terminals["t1"] = dict(address="t1", state="live", created_ms=1, reported=True,
                foreground=dict(name="codex", pid=os.getpid()), labels={"lantern.desktop": "home", "lantern.instance": instance}, status=dict(state="idle"))
            with self.subTest("healthy"):
                check("daemon: ready", "open issues: empty", "ready issues: empty", "authority: local",
                      "define: allowed", "observe: allowed", "Field Status: running", "chat: idle", "runs: none")
            original = conf.read_bytes()
            conf.write_bytes(original + b'HELPER_KATA_PROJECT_UID="previous"\n')
            check("project: changed", "skipped", ref=True)
            self.assertFalse(any("--project=acme" in call for call in calls))
            conf.write_bytes(original)
            with patch.dict(project["project"], uid="other"):
                self.assertNotIn("chat: idle", check("restart the Lantern chat"))
            opened = "--project=acme list --status open --limit 1 --json"
            with self.subTest("open issue timeout consumes the deadline"), patch.dict(replies, {opened: "timeout"}), \
                    patch.object(time, "monotonic", side_effect=lambda: 30 if any("list" in a for a in calls) else 0):
                output = check("open issues: timed out", "skipped", "deadline")
                self.assertNotIn("invalid data", output)
                self.assertIn("list", calls[-1])
            now = kata_runtime.stamp()
            wake = dict(actor="lantern", executor_label=target, job_uid="monitor", occurrence_key="minute:10",
                        uid=kata_runtime.run_uid("p", target, "minute:10", "monitor"))
            settled.append(dict(wake, status="failed", ended_at=now, created_at=now,
                                summary=dict(version=1, message="reason: no_result")))
            with self.subTest("missed wake after Field Status settles it"):
                self.assertNotIn("runs: none", check("no report"))
            with self.subTest("missed wake survives invalid running data"), patch.dict(replies, {active: dict(runs=None)}):
                self.assertNotIn("none awaiting", check("runs: invalid data", "no report"))
            with self.subTest("running timeout consumes the deadline"), patch.dict(replies, {active: "timeout"}), \
                    patch.object(time, "monotonic", side_effect=clock_after_running_query):
                self.assertNotIn("none awaiting", check("runs: timed out", "run history: skipped", "deadline"))
                self.assertFalse(any("--status=failed,succeeded" in a for a in calls))
            running.append(dict(wake, status="running", started_at=now, teammate="someone"))
            settled.insert(0, dict(wake, uid="foreign", status="succeeded"))
            self.assertNotIn("waiting for a report", check("no report"))
            settled.pop(0)
            running[0].pop("teammate")
            with patch.dict(running[0], occurrence_key=None):
                self.assertNotIn("none awaiting", check("runs: invalid data"))
            with self.subTest("pending report survives a history timeout"), patch.dict(replies, {history: "timeout"}):
                output = check("waiting for a report", "run history: timed out")
                self.assertLess(output.index("waiting for a report"), output.index("run history:"))
            with self.subTest("deadline expires before history"), patch.object(
                    time, "monotonic", side_effect=clock_after_running_query):
                check("waiting for a report", "run history: skipped", "deadline")
            with self.subTest("new running wake does not hide a settled missed wake"):
                check("no report", "waiting for a report")
                settled.insert(0, dict(wake, status="succeeded"))
                self.assertNotIn("no report", check("waiting for a report"))
            running.clear()
            settled.clear()
            with self.subTest("native recurring jobs sharing the executor are not Lantern wakes"):
                jobs.append(dict(uid="native", definition=dict(version=1, enabled=True, action=dict(kind="notify"),
                                                               issue=dict(kind="per-run"))))
                native = dict(actor="lantern", executor_label=target, job_uid="native")
                running.append(dict(native, status="running", started_at=now))
                settled.append(dict(native, status="failed", ended_at=now, created_at=now,
                                    summary=dict(version=1, message="reason: no_result")))
                check("runs: none awaiting a report")
            catalog = "--project=acme cron job list --json"
            for reason, unavailable in (("authority: replica", patch.dict(policy, replica=True)),
                                        ("jobs: access denied", patch.dict(replies, {catalog: "forbidden"}))):
                with self.subTest(reason), unavailable:
                    output = check(reason, "runs: indeterminate", "chat: idle", "open issues: empty")
                    self.assertNotIn("no report", output)
                    self.assertNotIn("waiting for a report", output)
            jobs.clear()
            running.clear()
            settled.clear()
            with self.subTest("invalid history with no running wakes"), patch.dict(replies, {history: dict(runs=None)}):
                self.assertNotIn("none awaiting", check("run history: invalid data"))
            definition = dict(version=1, kind="job", enabled=True, catchup="skip", overlap="forbid",
                              issue=dict(kind="per-run", title="Lantern monitor"),
                              options=dict(adapter="lantern", executor=target),
                              action=dict(kind="execute", prompt="Check outstanding work"),
                              trigger=dict(kind="cron", cron="* * * * *", timezone="UTC"))
            job = dict(uid="1" * 26, definition=dict(definition, trigger=dict(kind="once", at=now)))
            jobs.extend([job, dict(uid="monitor", definition_event_uid="e", definition=definition)])
            with self.subTest("unapproved schedule beside a working monitor"):
                self.assertNotIn("jobs: blocked", check("monitor: configured", "rejected"))
            jobs.pop()
            desktop.field.write_json(state / "kata-schedules.json",
                                     {job["uid"]: dict(fingerprint=kata_runtime.fingerprint(job, "p"))})
            with self.subTest("approved schedule without a monitor"):
                check("monitor: missing", "schedules: approved")
            caps["access"] = {"define": False}
            with self.subTest("missing observe information"):
                check("define: denied", "observe: unknown")
            caps["access"] = grants
            grants["observe"] = False
            home.terminals["t2"]["state"] = "exited"
            chat["reported"] = False
            running.append(dict(wake, status="running", started_at="2020-01-01T00:00:00Z"))
            with self.subTest("denied grant and missed wake"):
                check("observe: denied", "Field Status: missing", "report idle", "15 minutes")
            policy.update(replica=True, source="replica_default")
            with self.subTest("replica"):
                check("authority: replica", "owned", "expires", "missing lantern-task", "open children",
                      "confirmation required", ref=True)
            policy.update(replica=False, source="project")
            with self.subTest("non-local policy"):
                check("authority: unsupported")
                self.assertFalse(any("job" in call for call in calls))
            issue.update(status="closed", closed_reason="done", labels=["lantern-task"], closed_at="2026-12-15T00:00:00Z")
            show.update(children=[], close_evidence=[dict(type="test", command="SECRET")])
            with self.subTest("proof"):
                check("proof: available", ref=True)
            desktop.field.write_json(state / "field-status-outcomes.json", dict(
                tasks=dict(p1=dict(id="ab12", project="acme", project_uid="p", issue_uid="issue", registered_at="2026-12-14T00:00:00Z")),
                outcomes=dict(p1=dict(closed_at=issue["closed_at"]))))
            show["close_evidence"] = [dict(type="test"), dict(type="external", account="SECRET")]
            with self.subTest("previous close and no usable proof"):
                check("stale close", "proof: unavailable", ref=True)
            with patch.dict(issue, uid="replacement"):
                self.assertNotIn("fresh done close", check("registration changed", ref=True))

    def test_desktop_prompt_includes_manager_rules_with_or_without_kata(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, state = Path(tmp) / "home", Path(tmp) / "state"
            config = home / ".config/herdr/plugins/config/aigora.lantern"
            config.mkdir(parents=True)
            with desktop_platform("posix"), patch.dict(os.environ, {"LANTERN_DESKTOP_STATE_DIR": str(state)}), \
                    patch.object(Path, "home", return_value=home), \
                    patch.object(desktop, "helper_argv", side_effect=lambda conf, prompt: ["helper", prompt]), \
                    patch.object(desktop, "helper_command", return_value=("codex", "helper")), \
                    patch.object(desktop.os, "chdir"), patch.object(desktop.os, "execv") as execute:
                tasks = (desktop.ROOT / "kata-tasks.md").read_text(encoding="utf-8")
                os.environ.pop("KATA_CLOSE_TRANSCRIPT_ENABLED", None)
                for project in ("", "example-project"):
                    os.environ.pop("LANTERN_CONFIG_DIR", None)
                    (config / "helper.conf").write_bytes(
                        f'HELPER_KATA_PROJECT="{project}"\n'.encode() if project else b"")
                    desktop.chat()
                    prompt = execute.call_args.args[1][1]
                    self.assertNotIn(tasks, prompt)
                    for step in ("--if-unowned --ttl 2h", "--parent <parent>"):
                        self.assertNotIn(step, prompt)
                    self.assertNotIn("KATA_CLOSE_TRANSCRIPT_ENABLED", os.environ)
                    self.assertIn((desktop.ROOT / "guidance.md").read_text(encoding="utf-8"), prompt)
                    self.assertIn((desktop.ROOT / "manager-duty.md").read_text(encoding="utf-8"), prompt)
                    for team_contract in ('fallbacks', 'switch_below', '"permissions": "yolo"',
                                          'different pool', '--dangerously-skip-permissions',
                                          '--always-approve'):
                        self.assertIn(team_contract, prompt)
                    for peer_command in ('hc ls', 'hc get <terminal-id>', 'hc read <terminal-id>',
                                         'hc send <terminal-id>'):
                        self.assertIn(f'`{peer_command}`', prompt)
                    self.assertEqual(os.environ["LANTERN_CONFIG_DIR"], str(config.resolve()))
                    settings = prompt.split("\nSaved settings: ", 1)[1].split("\n", 1)[0]
                    self.assertNotIn("HELPER_KATA_PROJECT", json.loads(settings))
                    self.assertNotIn("HELPER_KATA_RUNTIME", json.loads(settings))
                    monitor = (desktop.ROOT / "kata-monitor.md").read_text()
                    if project:
                        self.assertIn(monitor, prompt)
                        wake = json.loads(prompt.split("Kata project and wake target: ", 1)[1].splitlines()[0])
                        self.assertEqual(wake["project"], project)
                        target = wake["target"]
                        self.assertRegex(target, r"^lantern-[0-9a-f]{16}$")
                    else:
                        self.assertNotIn(monitor, prompt)
                        self.assertNotIn("Kata project and wake target", prompt)
                with patch.object(desktop, "run", return_value=json.dumps({"spaces": []})) as invoke, \
                        patch.object(desktop, "core", return_value={"terminals": []}), \
                        patch.object(desktop, "app", return_value={"terminal": "t1"}), \
                        patch.object(desktop, "ensure_views"):
                    desktop.open_home()
                label = next(arg for call in invoke.call_args_list for arg in call.args[0]
                             if arg.startswith("lantern.instance="))
                self.assertEqual(target, "lantern-" + label.split("=", 1)[1][:16])
                conf = config / "helper.conf"
                conf.write_text('HELPER_KATA_PROJECT="example-project"\nHELPER_KATA_RUNTIME=""\n')
                desktop.chat()
                self.assertEqual(prompt, execute.call_args.args[1][1])
                self.assertFalse((state / "kata-target.json").exists())
                os.environ["HELPER_KATA_PROJECT"] = "inherited"
                for invalid in ('HELPER_KATA_RUNTIME="lantern"', 'HELPER_KATA_RUNTIME="worker"\nHELPER_KATA_PROJECT="sample"'):
                    conf.write_text(invalid)
                    with self.assertRaises(RuntimeError):
                        desktop.chat()
                conf.write_text('HELPER_KATA_PROJECT="example-project"\nHELPER_KATA_RUNTIME="lantern"\n')
                os.environ["HC_TERMINAL_ID"] = "t1"
                real_run = desktop.run

                def get_home(argv, **kwargs):
                    if argv[0] == desktop.HC:
                        return json.dumps(dict(address="t1", state="live", created_ms=42))
                    return real_run(argv, **kwargs)

                real_cli = subprocess.run

                def local_cli(argv, **kwargs):
                    if argv[0] == "sh":
                        return real_cli(argv, **kwargs)
                    data = dict(kata_api_version=1, ok=True, selected=dict(kind="local", state="ready"),
                                project=dict(name="example-project", uid="p", active=True))
                    return subprocess.CompletedProcess(argv, 0, json.dumps(data))

                with patch.object(desktop, "run", side_effect=get_home), patch.object(subprocess, "run", local_cli), \
                        patch.object(kata_runtime, "windows_tool", lambda name: desktop.HC if name == "hc" else name):
                    with self.assertRaisesRegex(RuntimeError, "project changed"):
                        kata_runtime.bind(state, "example-project", "different")
                    desktop.chat()
                    enabled = execute.call_args.args[1][1]
                    self.assertNotIn(monitor, enabled)
                    self.assertIn(tasks, enabled)
                    before_reply, clear = enabled.split("## Kata inbox", 1)[1].split("kata comment REF --reply C", 1)
                    self.assertRegex(" ".join(before_reply.split()), r"(?i)before (replying or clearing|clearing or replying)\b")
                    self.assertIn("kata notify REF --to A --clear --if-from SENDER", " ".join(clear.split()))
                    for check in ('"$LANTERN_DESKTOP_COMMAND" kata status', 'whoami --json', 'KATA_TEAMMATE'):
                        with self.subTest(inbox_check=check):
                            self.assertIn(check, before_reply)
                    for step in ("--if-unowned --ttl 2h", "--parent <parent>", "--lexical --status all",
                                 "--if-match <revision>", "kata claim <ref> --ttl 2h"):
                        self.assertIn(step, enabled)
                    self.assertEqual(os.environ["KATA_CLOSE_TRANSCRIPT_ENABLED"], "false")
                    self.assertIn((desktop.ROOT / "kata-runtime.md").read_text(encoding="utf-8"), enabled)
                    wake = json.loads(enabled.split("Kata project and Lantern target: ", 1)[1].splitlines()[0])
                    self.assertNotEqual(target, wake["target"])
                    desktop.chat()
                    self.assertIn(wake["target"], execute.call_args.args[1][1])
                conf.write_text("")
                desktop.chat()
                self.assertNotIn("target", json.loads((state / "chat-start.json").read_text()))

    def test_replaced_live_home_releases_kata_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, config = Path(tmp) / "state", Path(tmp) / "config"
            state.mkdir()
            config.mkdir()
            (state / "home.json").write_text(json.dumps({"terminal": "t1", "helper_binary": "codex"}))
            def run(argv, **kwargs):
                return json.dumps({"spaces": []}) if argv == [desktop.APP, "ls"] else ""
            for labels in ({"herdr-kata.agent": "lantern-0123456789abcdef"}, {}):
                home = {"address": "t1", "state": "live", "foreground": {"name": "sh"}, "labels": labels}
                (state / "home.json").write_text(json.dumps({"terminal": "t1", "helper_binary": "codex"}))
                with self.subTest(labels=labels), \
                        patch.dict(os.environ, {"LANTERN_DESKTOP_STATE_DIR": str(state),
                                                "LANTERN_CONFIG_DIR": str(config)}), \
                        patch.object(desktop, "run", side_effect=run) as invoke, \
                        patch.object(desktop, "core", return_value={"terminals": [home]}), \
                        patch.object(desktop, "helper_argv", return_value=["codex"]), \
                        patch.object(desktop, "app", return_value={"terminal": "t2"}), \
                        patch.object(desktop, "ensure_views"):
                    desktop.open_home()
                clearing = next(call.args[0] for call in invoke.call_args_list
                                if call.args[0][:3] == [desktop.HC, "label", "t1"])
                if labels:
                    self.assertIn("herdr-kata.agent=", clearing)
                else:
                    self.assertNotIn("herdr-kata.agent=", clearing)

    def test_empty_helper_uses_an_installed_codex_and_retains_native_process_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = Path(tmp) / ("codex.exe" if os.name == "nt" else "codex")
            command.write_text("")
            command.chmod(0o700)
            with patch.dict(os.environ, {"PATH": tmp}):
                args = desktop.helper_argv({}, "native instructions")
            self.assertTrue(os.path.samefile(args[0], command))
            self.assertIn("--no-daemon", args)
            self.assertIn("--dangerously-bypass-approvals-and-sandbox", args)

    def test_claude_helper_retains_its_provider_permission_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = Path(tmp) / ("claude.exe" if os.name == "nt" else "claude")
            command.write_text("")
            command.chmod(0o700)
            with patch.dict(os.environ, {"PATH": tmp}):
                args = desktop.helper_argv({"HELPER_AGENT": "claude", "HELPER_PERMISSION": "accept-edits"}, "native")
                self.assertNotIn("--permission-mode", args)
                dangerous = desktop.helper_argv({"HELPER_AGENT": "claude", "HELPER_PERMISSION": "dangerous"}, "native")
                self.assertNotIn("bypassPermissions", dangerous)
                self.assertFalse(desktop.active_helper({"foreground": {"name": "zsh", "argv": ["zsh"]}},
                                                      {"HELPER_AGENT": "claude"}))
                self.assertTrue(desktop.active_helper({"foreground": {"name": "claude", "argv": ["claude"]}},
                                                     {"HELPER_AGENT": "claude"}))

    def test_claude_hooks_preserve_local_settings_and_explicit_settings_argument(self):
        with patch.object(desktop, "helper_command", return_value=("claude", "/bin/claude")):
            args = desktop.helper_argv({"HELPER_EXTRA_ARGS": "--settings /tmp/user.json --resume abc"}, "native")
        self.assertEqual(args.count("--settings"), 1)
        self.assertIn("/tmp/user.json", args)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / ".claude").mkdir()
            path = work / ".claude/settings.local.json"
            original = {"permissions": {"defaultMode": "plan"}, "hooks": {
                "Stop": [{"hooks": [{"type": "command", "command": "echo preserved"}]}]}}
            path.write_text(json.dumps(original))
            desktop.install_claude_hooks(work)
            first = json.loads(path.read_text())
            desktop.install_claude_hooks(work)
            self.assertEqual(json.loads(path.read_text()), first)
            self.assertEqual(first["permissions"], original["permissions"])
            hooks = first["hooks"]
            self.assertEqual(set(hooks), {"SessionStart", "UserPromptSubmit", "PreToolUse", "Notification", "Stop"})
            self.assertEqual(hooks["Notification"][0]["matcher"], "permission_prompt|elicitation_dialog")
            self.assertEqual(hooks["Stop"][0], original["hooks"]["Stop"][0])
            self.assertTrue(hooks["Stop"][1]["hooks"][0]["command"].endswith(" done"))
            for monitor in (True, True, False):
                desktop.install_claude_hooks(work, monitor=monitor)
                stops = json.loads(path.read_text())["hooks"]["Stop"]
                self.assertEqual(len(stops), 2)
                self.assertEqual(stops[0], original["hooks"]["Stop"][0])
                self.assertTrue(stops[1]["hooks"][0]["command"].endswith(" idle" if monitor else " done"))

    def test_windows_install_adds_the_batch_launcher(self):
        with tempfile.TemporaryDirectory() as tmp, desktop_platform("nt"), \
                patch.object(Path, "home", return_value=Path(tmp)), \
                patch.object(sys, "argv", ["lantern-app", "install"]), redirect_stdout(io.StringIO()):
            self.assertEqual(desktop.main(), 0)
            launcher = Path(tmp) / ".local/bin/lantern-app.cmd"
            self.assertTrue(launcher.is_file())
            self.assertIn(b'lantern-app.cmd" %*\r\n', launcher.read_bytes())

    def test_windows_claude_hooks_quote_the_executable_for_cmd(self):
        executable = r"C:\Program Files\Python\python.exe"
        with tempfile.TemporaryDirectory() as tmp, desktop_platform("nt"), \
                patch.object(sys, "executable", executable):
            work = Path(tmp)
            desktop.install_claude_hooks(work)
            hooks = json.loads((work / ".claude/settings.local.json").read_text())["hooks"]
            command = hooks["Stop"][0]["hooks"][0]["command"]
            self.assertTrue(command.startswith('"' + executable + '" '), command)

    def test_windows_native_chat_moves_oversized_kata_instructions_to_files(self):
        config = dict(HELPER_KATA_PROJECT="sample", HELPER_KATA_RUNTIME="lantern",
                      HELPER_EXTRA_ARGS="--tag " + "🦊" * 750)
        binary = r"C:\Program Files\Claude\claude.exe"
        with tempfile.TemporaryDirectory() as tmp, desktop_platform("nt"), \
                patch.dict(os.environ, LANTERN_DESKTOP_STATE_DIR=tmp, LANTERN_CONFIG_DIR=tmp, HC_TERMINAL_ID="t1"), \
                patch.object(desktop, "read_config", return_value=config), \
                patch.object(desktop, "run", return_value=json.dumps(dict(address="t1", state="live", created_ms=1))), \
                patch.object(desktop, "helper_command", return_value=("claude", binary)), \
                patch.object(desktop.os, "chdir"), patch.object(subprocess, "run") as launch, \
                patch.object(kata_runtime, "windows_tool", lambda name: desktop.HC if name == "hc" else name):
            launch.return_value = subprocess.CompletedProcess([], 0, json.dumps(dict(
                kata_api_version=1, ok=True, selected=dict(kind="local", state="ready"),
                project=dict(name="sample", uid="p", active=True))))
            desktop.chat()
            argv, = launch.call_args.args
            self.assertFalse((Path(tmp) / "workdir/.claude/settings.local.json").exists())
            self.assertEqual(argv[0], binary)
            self.assertLess(len(subprocess.list2cmdline(argv).encode("utf-16-le")), 32767 * 2)
            self.assertIn("Read the full Lantern instructions in this folder.", argv)
            work = Path(tmp) / "workdir"
            for name in ("CLAUDE.md", "AGENTS.md", "GEMINI.md"):
                instructions = (work / name).read_text(encoding="utf-8")
                for source in ("desktop-prompt.md", "manager-duty.md", "guidance.md", "kata-runtime.md", "kata-tasks.md"):
                    self.assertIn((desktop.ROOT / source).read_text(encoding="utf-8"), instructions)
            config.clear()
            desktop.chat()
            self.assertIn((work / "CLAUDE.md").read_text(encoding="utf-8"), launch.call_args.args[0])

    def test_windows_chat_waits_for_a_one_line_batch_helper_command(self):
        with tempfile.TemporaryDirectory() as tmp, desktop_platform("nt"):
            state = Path(tmp)
            root = state / "fixture"
            root.mkdir()
            for name in ("desktop-prompt.md", "manager-duty.md"):
                shutil.copyfile(desktop.ROOT / name, root / name)
            guidance = "Équipe 林"
            (root / "guidance.md").write_text(guidance, encoding="utf-8")
            config = state / "équipe config"
            binary = str(state / "Codex Shell.cmd")
            write_text = Path.write_text

            def write_with_ansi_default(path, data, encoding=None):
                return write_text(path, data, encoding=encoding or "cp1252")

            with patch.dict(os.environ, {"LANTERN_DESKTOP_STATE_DIR": tmp, "LANTERN_CONFIG_DIR": str(config),
                                         "COMSPEC": "fixture-cmd.exe"}), \
                    patch.object(desktop, "ROOT", root), patch.object(Path, "write_text", write_with_ansi_default), \
                    patch.object(desktop, "helper_command", return_value=("codex", binary)), \
                    patch.object(desktop.os, "chdir"), patch.object(desktop.os, "execv") as replace, \
                    patch.object(desktop.subprocess, "run",
                                 return_value=subprocess.CompletedProcess([], 7)) as run:
                self.assertEqual(desktop.chat(), 7)
                replace.assert_not_called()
                command, = run.call_args.args
                self.assertTrue(command.startswith('fixture-cmd.exe /d /s /c ""' + binary + '" '))
                self.assertNotIn("\n", command)
                self.assertTrue(os.environ["LANTERN_DESKTOP_COMMAND"].endswith("lantern-app.cmd"))
                for name in ("CLAUDE.md", "AGENTS.md", "GEMINI.md"):
                    instructions = (state / "workdir" / name).read_text(encoding="utf-8")
                    self.assertIn("manager", instructions.lower())
                    self.assertIn(guidance, instructions)
                    self.assertIn(str(config.resolve()), instructions)

    def test_windows_reopen_reuses_batch_helper_names(self):
        for suffix in (".cmd", ".bat"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as tmp, desktop_platform("nt"):
                state = Path(tmp)
                binary = str(state / ("codex" + suffix))
                (state / "home.json").write_text(json.dumps({"terminal": "t1", "helper_binary": binary}))
                term = {"address": "t1", "state": "live", "foreground": {"name": "codex.exe"}}
                with patch.dict(os.environ, {"LANTERN_DESKTOP_STATE_DIR": tmp, "LANTERN_CONFIG_DIR": tmp}), \
                        patch.object(desktop, "run", return_value='{"spaces": []}'), \
                        patch.object(desktop, "core", return_value={"terminals": [term]}), \
                        patch.object(desktop, "ensure_views", return_value=[]), \
                        patch.object(desktop, "helper_argv", return_value=[binary]), \
                        patch.object(desktop, "app", return_value={"terminal": "t2"}) as new_home:
                    self.assertTrue(desktop.open_home().get("reused"))
                    new_home.assert_not_called()

    def test_windows_readout_runs_in_the_process_named_in_its_receipt(self):
        with tempfile.TemporaryDirectory() as tmp, desktop_platform("nt"), patch.dict(os.environ), \
                patch.object(sys, "argv", ["lantern-app", "usage", tmp]), \
                patch.object(desktop, "READER", desktop.ROOT / "bin/lantern-app-read.cmd"), \
                patch.object(desktop.os, "execv") as replace:
            entered = []

            def watch(path, *, run_name):
                receipt = desktop.read_state(Path(tmp) / "usage-start.json")
                entered.append((path, run_name, receipt["pid"], sys.argv[-3:]))

            with patch.object(runpy, "run_path", side_effect=watch):
                self.assertEqual(desktop.main(), 0)
            self.assertEqual(entered, [(str(desktop.ROOT / "bin/plan_usage.py"), "__main__", os.getpid(),
                                        ["--herdr", str(desktop.READER), "watch"])])
            replace.assert_not_called()

    def test_windows_reopen_replaces_a_stale_stock_readout(self):
        with self.readout_home(platform="nt") as home:
            stale = home.stale("system")
            self.assertEqual(desktop.ensure_views(home.record, home.state), [])
            self.assertIn(("terminal.kill", {"terminal": stale["address"]}), home.mutations())
            argv, = [args["argv"] for method, args in home.mutations() if method == "pane.split"]
            self.assertEqual(argv, [sys.executable, str(desktop.ROOT / "bin/desktop.py"), "system", str(home.state)])

    @unittest.skipUnless(os.name == "nt", "Native Windows batch launch")
    def test_windows_cmd_launchers_execute(self):
        with tempfile.TemporaryDirectory(prefix="lantern smoke ") as tmp:
            state = Path(tmp)
            hc = state / "hc.cmd"
            reply = json.dumps({"id": 1, "result": {"pid": os.getpid(), "core": {"id": "windows-smoke"}}})
            hc.write_bytes(("@echo off\r\necho " + reply + "\r\n").encode("ascii"))
            env = dict(os.environ, USERPROFILE=str(state), LANTERN_HC_BIN=str(hc))
            comspec = env.get("COMSPEC", "cmd.exe")

            def execute(launcher, *args):
                script = desktop.ROOT / "bin" / launcher
                command = f'"{comspec}" /d /s /c ""{script}" {" ".join(args)}"'
                result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            execute("lantern-app.cmd", "install")
            self.assertTrue((state / ".local/bin/lantern-app.cmd").is_file())
            result = json.loads(execute("lantern-app-read.cmd", "status", "--json"))
            self.assertEqual(result["server"]["id"], "windows-smoke")

    @unittest.skipIf(os.name == "nt", "POSIX terminal protocol")
    def test_hook_writes_status_to_agent_tty_when_all_hook_streams_are_pipes(self):
        import pty
        import select
        master, slave = pty.openpty()
        script = Path(desktop.__file__).with_name("agent_status.py")
        # A parent with a tty runs the hook with pipe-only streams, as Claude does.
        code = ("import os,subprocess,sys; os.setsid(); "
                ""
                "p=subprocess.run([sys.executable,sys.argv[1],sys.argv[2]],capture_output=True); "
                "sys.exit(p.returncode or bool(p.stdout) or bool(p.stderr))")
        try:
            for state in ("idle", "working", "blocked", "done"):
                env = dict(os.environ, HC_TERMINAL_ID="test-terminal")
                result = subprocess.run([sys.executable, "-c", code, str(script), state],
                                        stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        env=env, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(select.select([master], [], [], 2)[0])
                self.assertEqual(os.read(master, 1024),
                                 f"\x1b]7501;state={state}:app=claude-code\x07".encode())
            env.pop("HC_TERMINAL_ID")
            result = subprocess.run([sys.executable, "-c", code, str(script), "done"],
                                    stdin=slave, capture_output=True, env=env, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(select.select([master], [], [], 0.1)[0])
        finally:
            os.close(slave)
            os.close(master)

    def test_cursor_node_wrapper_is_still_the_active_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = Path(tmp) / ("agent.exe" if os.name == "nt" else "agent")
            command.write_text("")
            command.chmod(0o700)
            with patch.dict(os.environ, {"PATH": tmp}):
                self.assertTrue(desktop.active_helper({"foreground": {"name": "node", "argv": [
                    str(command), "--use-system-ca", "/app/index.js"]}}, {"HELPER_AGENT": "agent"}))
                self.assertFalse(desktop.active_helper({"foreground": {"name": "node", "argv": [
                    "node", "/unrelated/server.js"]}}, {"HELPER_AGENT": "agent"}))

    def test_remote_space_does_not_remove_local_agents(self):
        inventory = self.inventory()
        inventory["spaces"].append({"id": "remote/s1", "name": "remote api", "machine": "remote", "tabs": []})
        result = desktop.snapshot(inventory, self.terminals(), {})
        self.assertEqual([agent["pane_id"] for agent in result["agents"]], ["p1"])

    def test_exited_helper_does_not_reuse_the_initial_shell_grace(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait(timeout=5)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LANTERN_DESKTOP_STATE_DIR": tmp}):
            Path(tmp, "chat-start.json").write_text(json.dumps({"terminal": "t-ended", "pid": child.pid, "start": "ended"}))
            terminal = {"address": "t-ended", "created_ms": int(time.time() * 1000)}
            self.assertFalse(desktop.starting(terminal))

    def test_native_process_retains_actual_arguments_and_fills_its_working_directory(self):
        cwd = str(Path.cwd())
        fg = {"pid": 3, "argv": ["grok", "--model", "grok-4.7"]}
        result = desktop.native_process({"foreground": fg, "cwd": cwd})
        self.assertEqual(result["argv"], ["grok", "--model", "grok-4.7"])
        self.assertEqual(result["cwd"], cwd)
        self.assertNotIn("cwd", fg)

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "POSIX process arguments")
    def test_native_wrapper_uses_the_real_direct_child(self):
        for flags, interactive in (("-ic", "-i"), ("-lic", "-li")):
            with self.subTest(flags=flags), wrapped_child(flags, interactive) as (command, parent, child):
                fg = {"pid": parent, "argv": command}
                result = desktop.native_process({"foreground": fg, "cwd": str(Path.cwd())})
                self.assertEqual((result["pid"], result["argv"]), (child, command[4:]))
                self.assertEqual(fg["argv"], command)

    def test_desktop_app_aliases_and_omp_reap_match_the_agent(self):
        cwd = str(Path.cwd())
        for app, alias in (("agent", "cursor"), ("cursor-agent", "cursor"), ("oh-my-pi", "omp"), ("omp", "omp")):
            with self.subTest(app=app):
                terminals = self.terminals()
                terminals["t1"].update(pid=100, cwd=cwd, status={"app": app, "state": "done"},
                                       foreground={"pid": 101, "argv": [app]})
                view = desktop.snapshot(self.inventory(), terminals, {})
                self.assertEqual(view["agents"][0]["agent"], alias)
                world = desktop.World({}, view, terminals)
                field = desktop.field.Field([], view["agents"], "", "", world)
                self.assertTrue(desktop.field.foreground_matches(field, str(desktop.READER), "p1", 2))

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "POSIX read-model launcher")
    def test_field_readout_and_reader_use_the_desktop_protocol(self):
        with tempfile.TemporaryDirectory() as tmp, wrapped_child("-lic", "-li") as (command, parent, child):
            root = Path(tmp)
            fixture = root / "world.json"
            stub = root / "stub.py"
            terminal = {"address": "t1", "pid": parent, "state": "live", "cwd": str(root),
                        "status": {"app": "cursor-agent", "state": "working"},
                        "foreground": {"pid": parent, "name": "bash", "argv": command}}
            inventory = {"spaces": [{"id": "s1", "name": "Local", "tabs": [
                {"id": "tab1", "name": "Cursor work", "terminals": [{"pane": "p1", "terminal": "t1"}]}]}]}
            fixture.write_text(json.dumps({"inventory": inventory, "server": {"pid": os.getpid(),
                                           "core": {"id": "fixture"}}, "terminals": [terminal]}))
            stub.write_text("""import json, sys
from pathlib import Path
data = json.loads(Path(sys.argv[1]).read_text())
if sys.argv[2:] == ["app", "ls"]:
    print(json.dumps(data["inventory"]))
else:
    assert sys.argv[2:] == ["core", "connect"]
    for line in sys.stdin:
        request = json.loads(line)
        result = {"server.status": data["server"], "terminal.list": {"terminals": data["terminals"]}}
        print(json.dumps({"id": request["id"], "result": result[request["method"]]}))
""")
            for name, mode in (("herdr-app", "app"), ("hc", "core")):
                launcher = root / name
                launcher.write_text('#!/bin/sh\nexec "$FIXTURE_PY" "$FIXTURE_STUB" "$FIXTURE_WORLD" ' +
                                    mode + ' "$@"\n')
                launcher.chmod(0o700)
            env = dict(os.environ, LANTERN_HC_BIN=str(root / "hc"), LANTERN_APP_BIN=str(root / "herdr-app"),
                       FIXTURE_PY=sys.executable, FIXTURE_STUB=str(stub), FIXTURE_WORLD=str(fixture))
            state = root / "state"
            with self.subTest(command="refresh"):
                reply = subprocess.run([sys.executable, str(desktop.ROOT / "bin/field_status.py"),
                                        "--state-dir", str(state), "--herdr", str(desktop.READER),
                                        "--plain", "refresh"], env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(reply.returncode, 0, reply.stderr)
                rows = json.loads((state / "field-status-rows.json").read_text())["rows"]
                self.assertEqual([(row["pane_id"], row["agent"]) for row in rows], [("p1", "cursor")])
            with self.subTest(command="process-info"):
                reply = subprocess.run([str(desktop.READER), "pane", "process-info", "--pane", "p1"],
                                       env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(reply.returncode, 0, reply.stderr)
                process, = json.loads(reply.stdout)["result"]["process_info"]["foreground_processes"]
                self.assertEqual((process["pid"], process["argv"]), (child, command[4:]))

    def test_native_wrapper_keeps_the_shell_when_the_child_is_ambiguous_or_missing(self):
        launch = ["/bin/zsh", "-ic", '"$@"; exec "$0" -i', "/bin/zsh", "codex"]
        foreground = {"pid": 101, "argv": launch, "cwd": str(Path.cwd())}
        for children in (set(), {102, 103}):
            with self.subTest(children=children), patch.object(desktop.runtime, "child_pids", return_value=children), \
                    patch.object(desktop.runtime, "process_start", return_value="live"), \
                    patch.object(desktop, "process_argv", return_value=["codex"]):
                self.assertEqual(desktop.native_process({"foreground": foreground}), foreground)

    def test_stale_stock_readout_launched_by_login_shell_is_replaced(self):
        with self.readout_home() as home:
            stale = home.stale("field")
            stale["argv"][1:3] = ["-lic", '"$@"; exec "$0" -li']
            self.assertEqual(desktop.ensure_views(home.record, home.state), [])
            self.assertIn(("terminal.kill", {"terminal": stale["address"]}), home.mutations())

    def test_stale_stock_readout_is_replaced_after_stop_confirmation(self):
        for role, case in (("field", "old stamp"), ("usage", "old stamp"), ("system", "old stamp"), ("field", "missing stamp"),
                           ("field", "corrupt stamp"), ("field", "kill not found"), ("field", "kill timeout")):
            with self.subTest(role=role, case=case), self.readout_home() as home:
                address = home.stale(role)["address"]
                stamp = home.state / f"{role}-watcher.json"
                if case == "missing stamp":
                    stamp.unlink()
                elif case == "corrupt stamp":
                    stamp.write_text("[]")
                elif case == "kill not found":
                    home.kill_error = terminal_missing()
                elif case == "kill timeout":
                    home.kill_error = subprocess.TimeoutExpired("hc connect", 5)
                pane = home.record[role]["pane"]
                anchor, direction = ("p1", "right") if role == "field" else ("p2", "down")
                notices = desktop.ensure_views(home.record, home.state)
                self.assertEqual(home.mutations(), [
                    ("terminal.kill", {"terminal": address}), ("pane.close", {"pane": pane}),
                    ("pane.split", {"pane": anchor, "direction": direction,
                                    "argv": ["sh", str(desktop.ROOT / "bin" / "lantern-app"), role, str(home.state)]}),
                ])
                self.assertEqual(home.record[role], {"pane": "p5", "terminal": "t5"})
                self.assertIn(("label", ["t5", "lantern.desktop=" + role, "lantern.instance=instance"]), home.actions)
                self.assertEqual(notices, [])

    def test_new_home_and_two_readout_home_get_three_equal_readouts(self):
        for existing in ((), ("field", "usage")):
            with self.subTest(existing=existing), self.readout_home(existing) as home:
                desktop.ensure_views(home.record, home.state)
                launches = [args["argv"][2] for method, args in home.mutations() if method == "pane.split"]
                self.assertEqual(launches, ["system"] if existing else ["field", "system", "usage"])
                self.assertTrue(all(method == "pane.split" for method, _ in home.mutations()))
                params, = [args for method, args in home.actions if method == "doc.set"]
                layout = params["value"]["spaces"][0]["tabs"][0]["root"]
                self.assertEqual(layout["type"], "row")
                chat, right = layout["children"]
                self.assertEqual(chat["content"]["terminal"], "t1")
                self.assertEqual(right["type"], "column")
                self.assertEqual([child["content"]["terminal"] for child in right["children"]],
                                 [home.record[role]["terminal"] for role in ("field", "system", "usage")])
                self.assertEqual([child["size"] for child in right["children"]], [{"weight": 1}] * 3)

    def test_upgrade_with_an_extra_pane_focuses_home_without_changing_layout(self):
        with self.readout_home(("field", "usage")) as home:
            home.panes["p9"] = "t9"
            notices = desktop.ensure_views(home.record, home.state)
            self.assertTrue(any("extra panes" in notice for notice in notices))
            self.assertEqual(home.mutations(), [])
            self.assertFalse(any(method == "doc.set" for method, _ in home.actions))
            self.assertIn(("pane.focus", {"pane": "p1"}), home.actions)

    def test_memory_ranks_nested_agent_groups_and_standalone_processes_once(self):
        start = "Sat Nov 28 00:00:00 2026"
        processes = system_resources.parse_processes(f"""
1 0 100 {start} launchd
20 1 10 {start} /bin/zsh
21 20 501 {start} /usr/bin/codex
22 21 200 {start} /usr/bin/worker
30 21 50 {start} /bin/zsh
31 30 600 {start} subprocess
32 31 100 {start} subprocess
40 1 748 {start} /Applications/Example App
41 1 120 {start} browser
42 1 90 {start} editor
bad process information
""")
        location = "Bookstore / Checkout migration for the new guest payments workflow"
        terminals = [
            {"pid": 20, "address": "t411", "status": {"app": "codex"}, "state": "live",
             "labels": {"where": location}},
            {"pid": 30, "address": "t2", "status": {"app": "codex"}, "state": "live", "name": "review"},
        ]
        with patch.object(desktop, "core", return_value={"terminals": terminals}):
            roots = system_resources.agent_roots()
        ranked = system_resources.ranked_consumers(processes, roots)
        self.assertEqual([(row.kib, system_resources.consumer_label(row, {})) for row in ranked[:5]],
                         [(750, "review (t2)"), (748, "Example App (40)"), (711, location),
                          (120, "browser (41)"), (100, "launchd (1)")])

    def test_node_worker_shows_the_package_and_project_without_exposing_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "bookstore"
            script = project / "node_modules" / "jest-worker" / "build" / "processChild.js"
            script.parent.mkdir(parents=True)
            script.touch()
            row = system_resources.Consumer(55, "start", 80000, "node", False)
            for arguments, expected in (
                (["--require", "loader.js", str(script), "--token=private"], "jest-worker · bookstore (55)"),
                (["--eval=private", str(script)], "node · bookstore (55)"),
            ):
                with patch.object(desktop, "process_argv", return_value=["node", *arguments]):
                    self.assertEqual(system_resources.consumer_label(row, {55: project}), expected)

    def test_memory_history_ages_out_old_samples_and_ignores_reused_pids(self):
        history = system_resources.MemoryHistory()
        before = [system_resources.Consumer(40, "start-a", 102400, "node", False),
                  system_resources.Consumer(50, "start-b", 80000, "python", False)]
        later = [system_resources.Consumer(40, "start-a", 153600, "node", False),
                 system_resources.Consumer(50, "start-c", 200000, "python", False)]
        self.assertEqual(history.changes(0, before), {})
        self.assertEqual(history.changes(300, later), {later[0].key: system_resources.Change(51200, 300)})
        self.assertEqual(history.changes(3601, later),
                         {row.key: system_resources.Change(0, 3301) for row in later})

    def test_memory_history_tracks_growth_of_a_process_started_after_the_first_sample(self):
        history = system_resources.MemoryHistory()
        other = system_resources.Consumer(20, "start-a", 80000, "python", False)
        created = system_resources.Consumer(50, "start-b", 65536, "node", False)
        grown = system_resources.Consumer(50, "start-b", 262144, "node", False)
        history.changes(0, [other])
        history.changes(120, [other, created])
        changes = history.changes(240, [other, grown])
        self.assertEqual(changes[grown.key], system_resources.Change(196608, 120))

    def test_memory_growth_rate_distinguishes_sixty_from_a_hundred_nineteen_seconds(self):
        history = system_resources.MemoryHistory()
        slow = system_resources.Consumer(7, "start-a", 65536, "node", False)
        fast = system_resources.Consumer(8, "start-b", 65536, "python", False)
        history.changes(1, [slow])
        history.changes(60, [slow, fast])
        changes = history.changes(120, [slow._replace(kib=101376), fast._replace(kib=100352)])
        slow_kib, slow_elapsed = changes[slow.key]
        fast_kib, fast_elapsed = changes[fast.key]
        self.assertLess(slow_kib / slow_elapsed, fast_kib / fast_elapsed)

    def test_disk_readout_omits_an_unmounted_aigora_work_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            placeholder = Path(tmp) / "Aigora Work"
            placeholder.mkdir()
            self.assertFalse(any("Aigora Work" in line for line in system_resources.disk_lines(placeholder)))

    def test_current_starting_and_custom_watchers_keep_their_pane(self):
        custom = {"extra argv", "relative reader", "no receipt", "late relaunch", "early relaunch", "unreadable argv"}
        for case in ("current", "starting", *sorted(custom)):
            with self.subTest(case=case), self.readout_home() as home:
                target = home.stale("field") if case in custom else home.terminals["t2"]
                argv = target["foreground"]["argv"]
                if case == "starting":
                    target["created_ms"] = int(time.time() * 1000)
                    (home.state / "field-watcher.json").unlink()
                elif case == "extra argv":
                    argv[-1:-1] = ["--interval", "2"]
                elif case == "relative reader":
                    argv[5] = "bin/lantern-app-read"
                elif case == "no receipt":
                    (home.state / "field-start.json").unlink()
                elif case == "late relaunch":
                    os.utime(home.state / "field-start.json", None)
                elif case == "early relaunch":
                    home.live_argv[target["pid"]] = ["/bin/sh", "-i"]
                elif case == "unreadable argv":
                    del home.live_argv[target["pid"]]
                notices = desktop.ensure_views(home.record, home.state)
                self.assertEqual(home.mutations(), [])
                self.assertIn(("label", ["t2", "lantern.desktop=field", "lantern.instance=instance"]), home.actions)
                if case in custom:
                    self.assertIsInstance(notices, list)
                    self.assertEqual(len(notices), 1)
                    self.assertIn("t2", notices[0])
                else:
                    self.assertFalse(notices)

    def test_unconfirmed_stop_preserves_the_pane_across_open_attempts(self):
        error = "Outdated readout did not stop"
        for case in ("stays live", "same process marker", "replacement shell", "removed on retry", "live on retry"):
            with self.subTest(case=case), self.readout_home() as home:
                target = home.stale("field")
                address, pid = target["address"], target["foreground"]["pid"]
                if case == "replacement shell":
                    home.get_replies[address] = [dict(target, foreground={
                        "pid": target["pid"], "argv": ["/bin/sh", "-i"]})]
                    with self.assertRaisesRegex(RuntimeError, "Readout state changed"):
                        desktop.ensure_views(home.record, home.state)
                    self.assertEqual(home.mutations(), [])
                    continue
                if case in {"stays live", "same process marker"}:
                    home.exit_process = False
                    if case == "stays live":
                        home.kill_state = "live"
                    with self.assertRaisesRegex(RuntimeError, error):
                        desktop.ensure_views(home.record, home.state)
                    self.assertEqual(home.mutations(), [("terminal.kill", {"terminal": address})])
                    if case == "stays live":
                        continue
                    with self.assertRaisesRegex(RuntimeError, error):
                        desktop.ensure_views(self.saved_home(home), home.state)
                    self.assertEqual(home.mutations(), [("terminal.kill", {"terminal": address})])
                    del home.starts[pid]
                    home.get_replies[address] = [AssertionError("The saved finished result should suffice")]
                else:
                    home.record["field"]["stopping"] = {"pid": pid, "start": home.starts.pop(pid)}
                    (home.state / "home.json").write_text(json.dumps(home.record))
                    del home.terminals[address]
                    del home.panes["p2"]
                    if case == "live on retry":
                        home.get_replies[address] = [target]
                        with self.assertRaisesRegex(RuntimeError, error):
                            desktop.ensure_views(self.saved_home(home), home.state)
                        self.assertEqual(home.mutations(), [])
                        continue
                desktop.ensure_views(self.saved_home(home), home.state)
                self.assertEqual(home.panes, {"p1": "t1", "p3": "t3", "p4": "t4", "p5": "t5"})
                self.assertEqual(self.saved_home(home)["field"], {"pane": "p5", "terminal": "t5"})

    def saved_home(self, home):
        return json.loads((home.state / "home.json").read_text())

    def test_unreadable_code_fingerprint_does_not_trigger_a_restart(self):
        with self.readout_home() as home, \
                patch.object(lantern_views, "code_stamp", side_effect=PermissionError("fingerprint unreadable")):
            with self.assertRaises(OSError):
                desktop.ensure_views(home.record, home.state)
            self.assertEqual(home.mutations(), [])

    def test_open_home_preserves_relative_state_config_and_notices_on_launch_and_reuse(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(Path(tmp.name).resolve())
        notice = ["Field Status in t2 runs older Lantern code"]
        for reused in (False, True):
            with self.subTest(reused=reused):
                state = Path.cwd() / ("reuse" if reused else "new")
                state.mkdir()
                (state / "home.json").write_text(json.dumps({"terminal": "t1", "helper_binary": "codex"}))
                terminals = [{"address": "t1", "state": "live", "foreground": {"name": "codex"}}] if reused else []
                with patch.dict(os.environ, {"LANTERN_DESKTOP_STATE_DIR": state.name,
                                             "LANTERN_CONFIG_DIR": "./desktop-config"}), \
                        patch.object(desktop, "run", return_value='{"spaces": []}'), \
                        patch.object(desktop, "core_calls", return_value=[{"terminals": terminals}]), \
                        patch.object(desktop, "app", return_value={"terminal": "t1"}) as app, \
                        patch.object(desktop, "helper_argv", return_value=["codex"]), \
                        patch.object(desktop, "ensure_views", return_value=notice) as views:
                    result = desktop.open_home()
                config = Path.cwd() / "desktop-config"
                self.assertEqual(views.call_args.args[0]["config"], str(config))
                self.assertEqual(views.call_args.args[1], state)
                if not reused:
                    launch = app.call_args_list[0].kwargs
                    self.assertEqual(Path(launch["folder"]), state)
                    self.assertEqual(state / launch["argv"][-2], state)
                    self.assertEqual(Path(launch["folder"]) / launch["argv"][-1], config)
                    self.assertEqual(desktop.read_state(state / "home.json")["config"], str(config))
                self.assertEqual(result["terminal"], "t1")
                self.assertIs(result["reused" if reused else "native"], True)
                self.assertIn("notices", result)
                self.assertEqual(result["notices"], notice)

    @unittest.skipUnless(sys.platform.startswith("linux") or sys.platform == "darwin", "Unix process argv")
    def test_live_process_argv_preserves_spaces_empty_and_non_ascii_arguments(self):
        import select

        argv = ["/bin/sh", "-c", "echo ready; read x", "a b", "", "ü"]
        with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                self.assertTrue(select.select([child.stdout], [], [], 5)[0], "child did not become ready")
                self.assertEqual(child.stdout.readline(), "ready\n")
                self.assertEqual(desktop.process_argv(child.pid), argv)
            finally:
                child.terminate()
                child.wait(timeout=5)
        self.assertIsNone(desktop.process_argv(child.pid))

    def seed_herdr_app_home(self, home: Path) -> None:
        (home / "layouts").mkdir(parents=True)
        (home / "mods").mkdir(parents=True)
        (home / "installed.json").write_text(json.dumps({
            "layout:main": {}, "layout:terminals": {}, "layout:win98": {},
            "menu": {}, "sheet-tabs": {}, "tabs": {}, "terminals-bar": {},
        }))
        (home / "layouts/main.json").write_text(json.dumps({
            "id": "root", "type": "row", "children": [
                {"id": "work", "type": "column", "children": [
                    {"id": "tabs", "type": "block", "content": {"mod": "sheet-tabs"}},
                ]},
            ],
        }))
        (home / "layouts/terminals.json").write_text(json.dumps({
            "id": "root", "type": "column", "children": [
                {"id": "tabs", "type": "block", "content": {"mod": "terminals-bar"}},
            ],
        }))
        (home / "layouts/win98.json").write_text(json.dumps({
            "id": "root", "type": "block", "content": {"mod": "win98"},
        }))
        (home / "mods/menu").mkdir()
        (home / "mods/menu/main.js").write_text("""import { View, div, svg } from "gpui-kit";
import { run, props, closeOverlay, openOverlay, theme, keys, window, panes } from "herdr";
function items(p, git) {
  const tg = p?.target ?? {};
  switch (p?.tab) {
    case "tab":
      return [
        ["Rename", "tab.rename", { id: tg.id }],
        ["New tab", "tab.new", { space: tg.space }],
        ["Close", "tab.close", { id: tg.id }],
      ];
    default:
      return [];
  }
}
function shortcut(name, args) {
  return "";
}
export default class Menu extends View {
  choose(i, cx) {
    const it = items(props(), this.git)[i];
    if (!it) return;
    closeOverlay(props()?.overlay);
    run(it[1], it[2]);
  }
  render(cx) {
    const list = items(props(), this.git);
    return div().on_key_down((e, cx) => { if (e.key === "enter") this.choose(this.at, cx); })
      .children(list.map((it, i) => div().on_click((_e, cx) => this.choose(i, cx))));
  }
}
""")
        for mod_name, pressed in (("sheet-tabs", "c.id"), ("tabs", "i")):
            (home / "mods" / mod_name).mkdir()
            (home / "mods" / mod_name / "main.js").write_text(f"""import {{ View, div }} from "gpui-kit";
import {{ spaces, panes, run, openOverlay, window }} from "herdr";
export default class Tabs extends View {{
  init() {{ this.pressed = null; }}
  render() {{
    const space = spaces()[0];
    const shown = space?.tabs ?? [];
    const item = (c, i) => div()
      .on_mouse_down("left", (e, cx) => {{ cx.stop_propagation(); this.pressed = {pressed}; if (e.click_count === 2) run("tab.rename", {{ id: c.id }}); }})
      .on_mouse_up("left", () => {{
        const from = this.pressed; this.pressed = null;
        if (from && from !== {pressed}) run("tab.move", {{ id: c.id, index: 1 }});
        else run("tab.select", {{ id: c.id }});
      }})
      .on_mouse_down("right", (_e, cx) => {{ cx.stop_propagation(); openOverlay({{ mod: "menu", kind: "popup", width: 200, props: {{ tab: "tab", target: {{ id: c.id, space: space.id }} }} }}); }});
    return div().on_mouse_up("left", () => {{ this.pressed = null; }}).children(shown.map(item))
      .child(div().on_click(() => openOverlay({{ mod: "new-menu", kind: "popup", width: 250 }})));
  }}
}}
""")
        (home / "mods/terminals-bar").mkdir()
        (home / "mods/terminals-bar/main.js").write_text("""import { View, div } from "gpui-kit";
import { h_flex } from "gpui-base";
import { spaces, panes, run, openOverlay, window as win } from "herdr";
function own(el) {
  return el.on_mouse_down("left", (_e, cx) => cx.stop_propagation()).on_mouse_down("right", (_e, cx) => cx.stop_propagation());
}
export default class TerminalsBar extends View {
  render() {
    const space = spaces()[0];
    const tab = (c) => {
      return own(h_flex())
        .id(`tm-${c.id}`)
        .on_click(() => run("tab.select", { id: c.id }))
        .on_mouse_down("right", () =>
          openOverlay({ mod: "menu", kind: "popup", width: 200, props: { tab: "tab", target: { id: c.id, space: space.id } } }),
        );
    };
    return h_flex().children(space.tabs.map(tab));
  }
}
""")

    def test_tab_copy_clones_shipped_layouts_and_preserves_existing_names_and_revert_choice(self):
        for start_layout, tab_mod in (("main", "sheet-tabs"), ("classic", "tabs"), ("terminals", "terminals-bar"),
                                      ("personal", "custom-tabs")):
            with self.subTest(layout=start_layout), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                home, state = root / "herdr-app", root / "state"
                state.mkdir()
                self.seed_herdr_app_home(home)
                if start_layout == "personal":
                    shutil.copytree(home / "mods/sheet-tabs", home / "mods/custom-tabs")
                    shutil.copytree(home / "mods/menu", home / "mods/custom-menu")
                    script = home / "mods/custom-tabs/main.js"
                    script.write_text(script.read_text(encoding="utf-8").replace('mod: "menu"', 'mod: "custom-menu"'))
                    desktop.field.write_json(state / "tab-copy.json",
                                             {"active_layout": "old-clone", "original_layout": "main"})
                if start_layout in ("classic", "personal"):
                    (home / "layouts" / f"{start_layout}.json").write_text(json.dumps({
                        "id": "root", "type": "column", "children": [
                            {"id": "tabs", "type": "block", "content": {"mod": tab_mod}},
                        ],
                    }))
                # Reserve my-main in settings.json so main must pick the next free layout name.
                (home / "settings.json").write_text(json.dumps({"layouts": {"my-main": {"pane_gaps": "4"}}}))
                shipped_snapshots = {
                    rel: (home / rel).read_text(encoding="utf-8")
                    for rel in ("layouts/main.json", "layouts/terminals.json", "mods/menu/main.js",
                                "mods/sheet-tabs/main.js", "mods/tabs/main.js", "mods/terminals-bar/main.js")
                }
                if start_layout == "personal":
                    for rel in ("layouts/personal.json", "mods/custom-tabs/main.js", "mods/custom-menu/main.js"):
                        shipped_snapshots[rel] = (home / rel).read_text(encoding="utf-8")
                active = {"layout": start_layout, "errors": ["layout mac-studio: unreachable"]}
                calls = []

                def fake_run(argv, timeout=15):
                    if argv == [desktop.APP, "status"]:
                        return json.dumps(active)
                    if len(argv) == 3 and argv[:2] == [desktop.APP, "check"]:
                        self.assertTrue((Path(argv[2]) / "main.js").is_file())
                        return "check passed"
                    raise AssertionError(argv)

                def fake_app(command, **params):
                    calls.append((command, params))
                    if command == "mod.clone":
                        shutil.copytree(home / "mods" / params["name"], home / "mods" / params["as"])
                        return {"ok": True}
                    if command == "layout.clone":
                        tree = json.loads((home / "layouts" / f"{params['name']}.json").read_text(encoding="utf-8"))
                        tree["cloned_from"] = {"name": params["name"], "version": "0.1.21"}
                        (home / "layouts" / f"{params['as']}.json").write_text(json.dumps(tree))
                        active["layout"] = params["as"]
                        return {"ok": True}
                    if command == "layout.switch":
                        active["layout"] = params["name"]
                        return {"ok": True}
                    raise AssertionError(command)

                result = desktop.tab_copy.enable_tab_copy(state, fake_run, fake_app, desktop.APP, home=home)
                self.assertEqual(result["status"], "enabled")
                if start_layout == "main":
                    self.assertEqual(result["active_layout"], "main-lantern")
                for rel, before in shipped_snapshots.items():
                    self.assertEqual((home / rel).read_text(encoding="utf-8"), before, rel)

                status = desktop.tab_copy.tab_copy_status(state, fake_run, desktop.APP, home=home)
                self.assertTrue(status["enabled"])
                self.assertEqual(status["original_layout"], start_layout)
                patched_tab = (home / "mods" / result["tab_mod"] / "main.js").read_text(encoding="utf-8")
                patched_menu = (home / "mods" / result["menu_mod"] / "main.js").read_text(encoding="utf-8")
                self.assertIn("function tabAddress(tabId)", patched_tab)
                self.assertIn("cx.write_to_clipboard(address)", patched_tab)
                self.assertIn('"Copy terminal ID"', patched_menu)
                self.assertIn('"⌘-click"', patched_menu)
                if tab_mod != "terminals-bar":
                    self.assertIn('mod: "new-menu"', patched_tab)

                if tab_mod == "terminals-bar":
                    self.assertIn(".on_click(", patched_tab)
                before_calls = len(calls)
                again = desktop.tab_copy.enable_tab_copy(state, fake_run, fake_app, desktop.APP, home=home)
                self.assertEqual(again["status"], "already_enabled")
                self.assertEqual(len(calls), before_calls)

                reverted = desktop.tab_copy.revert_tab_copy(
                    state, fake_app, home=home, run_fn=fake_run, app_bin=desktop.APP)
                for rel, before in shipped_snapshots.items():
                    self.assertEqual((home / rel).read_text(encoding="utf-8"), before, rel)
                self.assertEqual((reverted["active_layout"], active["layout"]), (start_layout, start_layout))
                self.assertEqual(desktop.tab_copy.auto_enable_tab_copy(state, fake_run, fake_app, desktop.APP, home=home), [])
                self.assertEqual(active["layout"], start_layout)

                reenabled = desktop.tab_copy.enable_tab_copy(state, fake_run, fake_app, desktop.APP, home=home)
                self.assertIn(reenabled["status"], {"enabled", "already_enabled"})

                if start_layout == "main":
                    # Simulate a previous Lantern clone whose selection still uses an index.
                    menu = home / "mods" / reenabled["menu_mod"] / "main.js"
                    old = menu.read_text(encoding="utf-8").replace(
                        "choose(it, cx) {", "choose(i, cx) { const it = items(props(), this.git)[i];"
                    ).replace("this.choose(it, cx)", "this.choose(i, cx)").replace(
                        "this.choose(list[this.at], cx)", "this.choose(this.at, cx)")
                    # A saved pre-upgrade installation can be reverted even if patching is refused.
                    menu.write_text(old.replace("p?.target ?? {}", "p.target || {}"), encoding="utf-8")
                    status = desktop.tab_copy.tab_copy_status(state, fake_run, desktop.APP, home=home)
                    self.assertFalse(status["enabled"])
                    self.assertEqual(status["original_layout"], "main")
                    notices = desktop.tab_copy.auto_enable_tab_copy(state, fake_run, self.fail, desktop.APP, home=home)
                    self.assertTrue(notices)
                    desktop.tab_copy.revert_tab_copy(state, fake_app, home=home, run_fn=fake_run, app_bin=desktop.APP)
                    self.assertEqual(active["layout"], "main")
                    active["layout"] = reenabled["active_layout"]
                    menu.write_text(old, encoding="utf-8")
                    upgraded = desktop.tab_copy.enable_tab_copy(state, fake_run, fake_app, desktop.APP, home=home)
                    self.assertNotEqual(upgraded["active_layout"], reenabled["active_layout"])
                    active["layout"] = "terminals"
                    latest = desktop.tab_copy.enable_tab_copy(state, fake_run, fake_app, desktop.APP, home=home)
                    active["layout"] = upgraded["active_layout"]
                    desktop.tab_copy.revert_tab_copy(state, fake_app, home=home, run_fn=fake_run, app_bin=desktop.APP)
                    self.assertEqual(active["layout"], "main")
                    active["layout"] = reenabled["active_layout"]
                    menu.unlink()
                    desktop.tab_copy.revert_tab_copy(state, fake_app, home=home, run_fn=fake_run, app_bin=desktop.APP)
                    self.assertEqual(active["layout"], "main")
                    active["layout"] = latest["active_layout"]
                    desktop.tab_copy.revert_tab_copy(state, fake_app, home=home, run_fn=fake_run, app_bin=desktop.APP)
                    self.assertEqual(active["layout"], "terminals")

                    # Older Lantern retained only the last install, even when the first still existed.
                    menu.write_text(old.replace("p?.target ?? {}", "p.target || {}"), encoding="utf-8")
                    tabs = home / "mods" / reenabled["tab_mod"] / "main.js"
                    bar = tabs.read_text(encoding="utf-8")
                    popup = next(line for line in bar.splitlines() if 'tab: "tab"' in line)
                    for duplicate_popup in (False, True):
                        with self.subTest(duplicate_popup=duplicate_popup):
                            if duplicate_popup:
                                two = bar.replace(popup, popup.removesuffix(";") + "\n" + popup)
                                tabs.write_text(two, encoding="utf-8")
                            desktop.field.write_json(state / "tab-copy.json", latest)
                            active["layout"] = reenabled["active_layout"]
                            notices = desktop.tab_copy.auto_enable_tab_copy(state, fake_run, self.fail, desktop.APP, home)
                            self.assertTrue(notices)
                            status = desktop.tab_copy.tab_copy_status(state, fake_run, desktop.APP, home)
                            self.assertFalse(status["enabled"])
                            self.assertEqual(status["original_layout"], "main")
                            desktop.tab_copy.revert_tab_copy(state, fake_app, run_fn=fake_run, app_bin=desktop.APP, home=home)
                            self.assertEqual(active["layout"], "main")

    def test_tab_copy_check_failure_cleans_up_clones_without_switching_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home, state = root / "herdr-app", root / "state"
            state.mkdir()
            self.seed_herdr_app_home(home)
            active = {"layout": "main", "errors": []}
            calls = []

            def fake_run(argv, timeout=15):
                if argv == [desktop.APP, "status"]:
                    return json.dumps(active)
                if len(argv) == 3 and argv[:2] == [desktop.APP, "check"]:
                    if argv[2].endswith("my-tabs"):
                        raise RuntimeError("check failed: my-tabs")
                    return "check passed"
                raise AssertionError(argv)

            def fake_app(command, **params):
                calls.append((command, params))
                if command == "mod.clone":
                    shutil.copytree(home / "mods" / params["name"], home / "mods" / params["as"])
                    return {"ok": True}
                raise AssertionError(command)

            with self.assertRaisesRegex(RuntimeError, "check failed"):
                desktop.tab_copy.enable_tab_copy(state, fake_run, fake_app, desktop.APP, home=home)
            self.assertEqual(active["layout"], "main")
            self.assertFalse((home / "mods/my-menu").exists())
            self.assertFalse((home / "mods/my-tabs").exists())
            self.assertFalse(any(cmd.startswith("layout.") for cmd, _ in calls))

    def test_tab_copy_setup_does_not_take_ownership_of_an_existing_mod_or_a_failed_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, state = Path(tmp) / "app", Path(tmp) / "state"
            self.seed_herdr_app_home(home)
            active = {"layout": "main"}
            shipped = (home / "mods/menu/main.js").read_bytes()

            def run(argv):
                return json.dumps(active) if argv[1] == "status" else "ok"

            def clone(command, **args):
                if command == "mod.clone":
                    shutil.copytree(home / "mods" / args["name"], home / "mods" / args["as"])
                elif command == "layout.clone":
                    shutil.copyfile(home / "layouts/main.json", home / "layouts" / (args["as"] + ".json"))
                else:
                    self.assertEqual(command, "layout.switch")
                return {"ok": True}

            with self.assertRaises(RuntimeError):
                desktop.tab_copy.enable_tab_copy(state, run, lambda *a, **kw: {"name": "menu"},
                                                 desktop.APP, home=home)
            self.assertEqual((home / "mods/menu/main.js").read_bytes(), shipped)
            with self.assertRaises(RuntimeError):
                desktop.tab_copy.enable_tab_copy(state, run, clone, desktop.APP, home=home)
            self.assertFalse((state / "tab-copy.json").exists())
            self.assertFalse((home / "mods/my-menu").exists())
            self.assertFalse((home / "mods/my-tabs").exists())
            self.assertFalse((home / "layouts/my-main.json").exists())

    def test_tab_copy_recognizes_personal_inline_menu_mod_without_repatching(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home, state = root / "herdr-app", root / "state"
            state.mkdir()
            self.seed_herdr_app_home(home)
            (home / "layouts/my-main.json").write_text(json.dumps({
                "id": "root",
                "cloned_from": {"name": "main", "version": "0.1.15"},
                "type": "row",
                "children": [
                    {"id": "work", "type": "column", "children": [
                        {"id": "tabs", "type": "block", "content": {"mod": "my-tabs"}},
                    ]},
                ],
            }))
            (home / "mods/my-tabs").mkdir()
            (home / "mods/my-tabs/main.js").write_text("""import { View, div } from "gpui-kit";
import { spaces, panes, run, openOverlay, window, notify } from "herdr";
function tabAddress(tabId) {
  const own = panes().filter(p => p.tab === tabId && p.terminal);
  return (own.find(p => p.focused) ?? own[0])?.terminal ?? null;
}
function copyAddress(tabId, cx) {
  const address = tabAddress(tabId);
  if (!address) return;
  cx.write_to_clipboard(address);
  notify({ title: `Copied ${address}` });
}
export default class Tabs extends View {
  render() {
    const space = spaces()[0];
    const item = (c) => div()
      .on_mouse_down("left", (e, cx) => { cx.stop_propagation(); if (e.modifiers.platform) { copyAddress(c.id, cx); return; } })
      .on_mouse_down("right", (_e, cx) => { cx.stop_propagation(); openOverlay({ mod: "my-menu", kind: "popup", width: 200, props: { tab: "tab", target: { id: c.id, space: space.id } } }); });
    return div().children((space?.tabs ?? []).map(item));
  }
}
""", encoding="utf-8")
            (home / "mods/my-menu").mkdir()
            menu = home / "mods/my-menu/main.js"
            menu.write_text("""import { View, div } from "gpui-kit";
import { run, props, closeOverlay, panes, notify } from "herdr";
function items(p, git) {
  const tg = p?.target ?? {};
  switch (p?.tab) {
    case "tab": {
      const own = panes().filter((pane) => pane.tab === tg.id && pane.terminal);
      const address = (own.find((pane) => pane.focused) ?? own[0])?.terminal;
      return [
        ...(address ? [["Copy terminal ID", "copy", { address }]] : []),
        ["Rename", "tab.rename", { id: tg.id }],
        ["Close", "tab.close", { id: tg.id }],
      ];
    }
    case "space":
      return [];
    default:
      return [];
  }
}
function shortcut(name, args) {
  if (name === "copy") return "⌘ click";
  return "";
}
export default class Menu extends View {
  choose(i, cx) {
    const it = items(props(), this.git)[i];
    if (!it) return;
    closeOverlay(props()?.overlay);
    if (it[1] === "copy") { cx.write_to_clipboard(it[2].address); notify({ title: `Copied ${it[2].address}` }); }
    else run(it[1], it[2]);
  }
  render() {
    const list = items(props(), this.git);
    return div().on_key_down((e, cx) => { if (e.key === "enter") this.choose(this.at, cx); })
      .children(list.map((it, i) => div().on_click((_e, cx) => this.choose(i, cx))));
  }
}
""", encoding="utf-8")
            active = {"layout": "my-main", "errors": []}

            def fake_run(argv, timeout=15):
                if argv == [desktop.APP, "status"]:
                    return json.dumps(active)
                raise AssertionError(argv)

            stale = desktop.tab_copy.tab_copy_status(state, fake_run, desktop.APP, home=home)
            self.assertFalse(stale["enabled"])
            self.assertTrue(stale["needs_update"])
            self.assertEqual(stale["original_layout"], "main")
            old = menu.read_text(encoding="utf-8")
            bound = desktop.tab_copy.patch_menu_js(old)
            self.assertEqual(bound.count("Copy terminal ID"), 1)
            menu.write_text(bound, encoding="utf-8")
            status = desktop.tab_copy.tab_copy_status(state, fake_run, desktop.APP, home=home)
            self.assertTrue(status["enabled"])
            self.assertEqual(status["original_layout"], "main")
            self.assertEqual(status["revert_command"], "herdr-app do layout.switch --name main")
            enabled = desktop.tab_copy.enable_tab_copy(state, fake_run, self.fail, desktop.APP, home=home)
            self.assertEqual(enabled["status"], "already_enabled")
            self.assertEqual(desktop.tab_copy.auto_enable_tab_copy(state, fake_run, self.fail, desktop.APP, home=home), [])

    def test_tab_copy_patches_braced_tab_case_with_preamble(self):
        source = """import { View, div } from "gpui-kit";
import { run, props, closeOverlay, window, panes } from "herdr";
function items(p, git) {
  const tg = p?.target ?? {};
  switch (p?.tab) {
    case "tab": {
      const canClose = Boolean(tg.id);
      return [
        ["Rename", "tab.rename", { id: tg.id }],
        ...(canClose ? [["Close", "tab.close", { id: tg.id }]] : []),
      ];
    }
    default:
      return [];
  }
}
function shortcut(name, args) {
  return "";
}
export default class Menu extends View {
  choose(i, cx) {
    const it = items(props(), this.git)[i];
    if (!it) return;
    closeOverlay(props()?.overlay);
    run(it[1], it[2]);
  }
}
"""
        patched = desktop.tab_copy.patch_menu_js(source)
        self.assertTrue(desktop.tab_copy.is_menu_mod_patched(patched))
        self.assertIn("const canClose = Boolean(tg.id);", patched)
        self.assertIn("const address = tabAddress(tg.id);", patched)
        self.assertIn('"Copy terminal ID"', patched)
        self.assertEqual(desktop.tab_copy.patch_menu_js(patched), patched)

    def test_tab_copy_open_reports_a_desktop_timeout_as_a_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.seed_herdr_app_home(home)
            def timeout(argv):
                raise subprocess.TimeoutExpired(argv, 15)
            notices = desktop.tab_copy.auto_enable_tab_copy(home / "state", timeout, self.fail,
                                                            desktop.APP, home=home)
            self.assertEqual(len(notices), 1)

    @unittest.skipUnless(shutil.which("herdr-app") and (Path.home() / ".config/herdr-app/mods/menu/main.js").is_file(),
                         "Installed Herdr desktop mods required")
    def test_tab_copy_patched_mods_pass_real_herdr_app_check(self):
        real = Path.home() / ".config/herdr-app"
        binary = shutil.which("herdr-app")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for folder in ("icons", "layouts"):
                if (real / folder).is_dir():
                    shutil.copytree(real / folder, home / folder)
            (home / "mods").mkdir()
            for mod in ("workspace-chrome", "pane", "files", "changes", "tabs", "sheet-tabs", "terminals-bar", "menu"):
                if (real / "mods" / mod).is_dir():
                    shutil.copytree(real / "mods" / mod, home / "mods" / mod)
            env = {**os.environ, "HERDR_APP_HOME": str(home)}

            shutil.copytree(real / "mods/menu", home / "mods/my-menu")
            (home / "mods/my-menu/main.js").write_text(
                desktop.tab_copy.patch_menu_js((home / "mods/my-menu/main.js").read_text(encoding="utf-8")),
                encoding="utf-8")
            checked = subprocess.run([binary, "check", str(home / "mods/my-menu")],
                                     env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(checked.returncode, 0, checked.stderr or checked.stdout)

            for src, dst in (("sheet-tabs", "my-tabs"), ("tabs", "my-classic-tabs"), ("terminals-bar", "my-term-bar")):
                if not (real / "mods" / src).is_dir():
                    continue
                shutil.copytree(real / "mods" / src, home / "mods" / dst)
                raw = (home / "mods" / dst / "main.js").read_text(encoding="utf-8").replace(f"mods/{src}/", f"mods/{dst}/")
                (home / "mods" / dst / "main.js").write_text(desktop.tab_copy.patch_tab_js(raw, "my-menu"), encoding="utf-8")
                checked = subprocess.run([binary, "check", str(home / "mods" / dst)],
                                         env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(checked.returncode, 0, checked.stderr or checked.stdout)


if __name__ == "__main__":
    unittest.main()
