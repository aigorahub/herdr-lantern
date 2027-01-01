"""Desktop protocol and configuration boundaries. No live user processes."""
from __future__ import annotations

from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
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


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(tmp.cleanup)
    home = patch.object(desktop.machine_limit, "account_home", return_value=Path(tmp.name))
    home.start()
    unittest.addModuleCleanup(home.stop)


class CommandLimitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.settings = self.home / ".config/herdr/plugins/config/aigora.lantern/limits.json"
        self.settings.parent.mkdir(parents=True)
        self.queue = self.home / ".local/state/herdr/plugins/aigora.lantern/limit/queue.json"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("LANTERN_", "HERDR_", "HC_", "KATA_"))}
        # The real launcher and nested commands must never see the account's limits.
        (self.home / "sitecustomize.py").write_text("""
import os, sys, types
from pathlib import Path
home = str(Path(__file__).parent)
if Path(sys.argv[0]).name == "desktop.py":
    Path(home, "launcher-isolated").touch()
if os.name == "nt":
    import usage_runtime
    usage_runtime.windows_profile = lambda: home
else:
    import pwd
    pwd.getpwuid = lambda uid: types.SimpleNamespace(pw_dir=home)
""", encoding="utf-8")
        self.env.update(HOME=tmp.name, USERPROFILE=tmp.name, LANTERN_HC_BIN=str(self.home / "hc"),
                        LANTERN_APP_BIN=str(self.home / "app"),
                        PYTHONPATH=os.pathsep.join((tmp.name, str(desktop.ROOT / "bin"))))
        self.launch = [str(desktop.launcher("lantern-app")), "run", "--"]
        driver = self.home / "driver.py"
        driver.write_text(f"""
import sys, time, types
sys.path.insert(0, {str(desktop.ROOT / 'bin')!r})
import desktop
import machine_limit as limit
# Older macOS Python gives each process its own monotonic clock origin.
if sys.argv[1] == "run":
    limit.time = types.SimpleNamespace(time=lambda: time.time() * 10, sleep=lambda n: time.sleep(n / 10))
limit.counters = lambda: ((idle := int(time.time() * 100)), idle * 2)
sys.exit(desktop.main())
""", encoding="utf-8")
        self.driver = [sys.executable, str(driver), "run", "--"]

    def enable(self):
        self.settings.write_text('{"slots": 1, "cpu_percent": 75}')

    @unittest.skipIf(os.name == "nt", "POSIX exec and shell fixture")
    def test_two_starts_share_the_last_place(self):
        self.settings.write_text('{"agents":2,"cpu_percent":75}')
        hc = self.home / "hc"
        hc.write_text('#!/bin/sh\nread -r request\ncommand cat "$HOME/reply"\n')
        hc.chmod(0o700)

        def working(*addresses):
            rows = [dict(address=a, state="live", status=dict(app="pi", state="working")) for a in addresses]
            (self.home / "next").write_text(json.dumps(dict(id=1, result=dict(terminals=rows))))
            (self.home / "next").replace(self.home / "reply")

        working("busy")
        task = "two words\nnext line"
        redirected = self.home / "redirected"
        redirected.mkdir()
        script = ('import pathlib,sys,os; '
                  'pathlib.Path(os.environ["HOME"], os.environ["HC_TERMINAL_ID"]).write_text(sys.argv[1])')
        processes = []
        for address in ("first", "second"):
            proc = subprocess.Popen(self.driver[:2] + ["start", "--", sys.executable, "-c", script, task],
                                    env=dict(self.env, HOME=str(redirected), HC_TERMINAL_ID=address))
            processes.append(proc)
            self.addCleanup(proc.wait, 3)
            self.addCleanup(proc.kill)

        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            started = [a for a in ("first", "second") if (redirected / a).exists()]
            waiting = desktop.field.read_json(self.queue, {}).get("starts", [])
            if started and waiting and "2 of 2" in waiting[0]["reason"]:
                break
            time.sleep(.03)
        else:
            self.fail("expected one agent running and one waiting for capacity")

        first, = started
        working(first)
        for proc in processes:
            self.assertEqual(proc.wait(15), 0)
        for name in ("first", "second"):
            self.assertEqual((redirected / name).read_text(), task)

    def test_windows_start_keeps_a_multiline_task(self):
        shim = self.home / "agent shim.cmd"
        script = shim.with_suffix(".ps1")
        shim.write_bytes(b'@"%TEST_PYTHON%" "%~dp0agent.py" %*\r\n')
        script.write_text('& $env:TEST_PYTHON "$PSScriptRoot/agent.py" @args\nexit $LASTEXITCODE\n', encoding="ascii")
        task = "Fix the login bug.\nKeep %PATH% and  100% intact.\r\nReport back."
        if os.name == "nt":
            (self.home / "agent.py").write_text("import json, sys; print(json.dumps(sys.argv[1:]))", encoding="ascii")
            result = subprocess.run(self.driver[:2] + ["start", "--", str(shim), task],
                                    env=dict(self.env, TEST_PYTHON=sys.executable), capture_output=True,
                                    check=True, text=True, timeout=15)
            self.assertEqual(json.loads(result.stdout), [task])

        limit = desktop.machine_limit
        with patch.object(limit, "os", SimpleNamespace(name="nt", environ={})), \
                patch.object(limit.shutil, "which", side_effect=lambda name: str(shim) if name == "agent" else None), \
                patch.object(limit, "account_home", return_value=self.home), patch.object(limit.signal, "signal"), \
                patch.object(limit.subprocess, "Popen") as popen:
            limit.run(["--", "agent", task], "start")
            self.assertEqual(popen.call_args.args[0], ["powershell.exe", "-NoProfile", "-ExecutionPolicy",
                                                       "RemoteSigned", "-File", str(script), task])
            script.unlink()
            self.settings.write_text('{"agents":1,"cpu_percent":50}')
            with patch.object(limit, "counters", side_effect=AssertionError("unexpected wait")), \
                    self.assertRaisesRegex(ValueError, "line break"):
                limit.run(["--", "agent", task], "start")
            popen.assert_called_once()

    def start_inventory(self):
        binary = self.home / "legacy" / "herdr"
        binary.parent.mkdir()
        shim = self.home / "shim"
        shim.touch()
        try:
            binary.symlink_to(shim)
        except OSError:
            if os.name != "nt":
                raise
        bridge = {"argv": [str(self.home / "herdr"), "terminal", "attach", "pane"]}
        helper = dict(address="helper", state="live", status=dict(app="pi", state="working"))
        terminals = [helper, dict(helper, address="box/t7"), dict(helper, address="caller"),
                     dict(helper, address="box/t8", foreground={"argv": [
                         str(self.home / "remote" / "herdr"), "terminal", "attach", "pane"]}),
                     dict(helper, address="bridge", foreground=bridge)]
        state = self.home / ".local/state/herdr/plugins/aigora.lantern/desktop"
        state.mkdir(parents=True)
        (state / "home.json").touch()
        return str(binary), terminals

    def test_start_waits_for_inventory_cpu_and_expiry(self):
        limit = desktop.machine_limit
        self.settings.write_text('{"agents":6,"cpu_percent":50}')
        subprocess.run(self.driver + [sys.executable, "-V"], env=self.env, check=True, timeout=15)
        self.assertFalse(self.queue.exists())
        binary, terminals = self.start_inventory()
        now = [0]
        reasons = []

        def advance(seconds):
            reasons.append(limit.start_status())
            now[0] = next(ticks)

        ticks = iter([2, 4, 6, 65, 67])
        clock = SimpleNamespace(time=lambda: now[0], sleep=advance)

        inventory = [dict(terminal_id="one", agent_status="working"),
                     dict(terminal_id="two", agent_status="working"),
                     dict(pane_id="p", terminal_id="three", agent_status="working")]

        with patch.object(limit, "account_home", return_value=self.home), patch.object(limit, "time", clock), \
                patch.dict(os.environ, HC_TERMINAL_ID="caller", HOME=str(self.home / "other")), \
                patch.object(desktop, "HC", sys.executable), \
                patch.object(desktop, "core_calls", side_effect=[[dict(terminals=terminals)], RuntimeError(),
                                                                 *[[dict(terminals=terminals)]] * 3]), \
                patch.object(limit, "herdr_list", return_value=inventory) as queries, \
                patch.object(limit, "counters", side_effect=[(0, 0), (50, 100), (150, 200), (250, 300),
                                                            (350, 400), (450, 500)]):
            os.environ.pop("LANTERN_DESKTOP_STATE_DIR", None)
            with self.subTest(source="desktop"):
                self.assertEqual(limit.working_agents(""), {"caller", "helper", "one", "two", "p"})
            for pane in ("a", "b"):
                limit.run(["--herdr", binary, "--pane", pane], "start")
            self.assertEqual({call.args[0] for call in queries.call_args_list}, {binary, str(self.home / "herdr")})
        self.assertTrue(any("6 of 6" in reason for reason in reasons))
        self.assertIn("can't count", reasons[2])
        self.assertTrue(any("50%" in reason for reason in reasons))

    def check_apple_launcher(self):
        keys = ("CPATH", "LIBRARY_PATH", "SDKROOT", "MANPATH")
        env = dict(self.env, PATH="/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin")
        for key in keys:
            env.pop(key, None)
        result = subprocess.run(self.launch + ["/usr/bin/env"], capture_output=True,
                                text=True, env=env, check=True, timeout=6)
        self.assertTrue((self.home / "launcher-isolated").exists())
        self.assertFalse(set(keys).intersection(line.partition("=")[0] for line in result.stdout.splitlines()))

    def test_streams_path_and_exit(self):
        if sys.platform == "darwin":
            self.check_apple_launcher()
        script = "import os,sys; print(os.environ['PATH'], sys.argv[1], input()); sys.exit(7)"
        command = [sys.executable, "-c", script, "two words"]
        if os.name != "nt":
            (self.home / "bin").mkdir()
            self.env["PATH"] = "/usr/bin:/bin"
        for prefix in (self.launch, self.driver):
            result = subprocess.run(prefix + command, input="hello", capture_output=True,
                                    text=True, env=self.env, check=False, timeout=6)
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertEqual(result.stdout, self.env["PATH"] + " two words hello\n")
            if prefix == self.launch:
                self.assertFalse(self.queue.parent.exists())
                self.enable()
            else:
                self.assertEqual(result.stderr.count("CPU"), 1)

    def test_bad_settings_and_broken_queue(self):
        for bad in ("{", '{"slots": true, "cpu_percent": 75}'):
            self.settings.write_text(bad)
            result = subprocess.run(self.driver + [sys.executable, "-V"], capture_output=True,
                                    text=True, env=self.env, check=False, timeout=5)
            self.assertIn("limits.json", result.stderr)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
        self.enable()
        holder = self.slot_command()
        self.assertIn("CPU", holder.stdout.readline())
        self.assertTrue(holder.stdout.readline().strip())
        waiter = self.slot_command()
        self.assertIn("slots busy", waiter.stdout.readline())
        # Finish any admission attempt that already read the valid settings.
        with closing(desktop.runtime.FileLock(self.queue.with_suffix(".lock"))) as lock:
            deadline = time.monotonic() + 5
            while not lock.acquire():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
            self.settings.write_text("{")
        holder.communicate(timeout=5)
        output, _ = waiter.communicate(timeout=5)
        self.assertEqual(waiter.returncode, 0, output)
        self.assertEqual(subprocess.run(self.driver + ["missing-lantern-test-command"],
                                        env=self.env, check=False, timeout=5).returncode, 127)

        self.enable()
        self.queue.write_text("{")
        result = subprocess.run(self.driver + [sys.executable, "-V"], capture_output=True,
                                text=True, env=self.env, check=False, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(self.queue), result.stderr)
        self.assertFalse(result.stdout)
        self.assertEqual(self.queue.read_text(), "{")

    def test_shared_readings_threshold_failure_and_wrap(self):
        import machine_limit as limit
        queue = {"waiting": [], "running": []}
        entries = [{"id": str(i), "pid": os.getpid(), "start": ""} for i in range(2)]
        settings = {"slots": 2, "cpu_percent": 50}
        readings = [(0, 0), (50, 100), OSError(), (100, 200), (200, 300),
                    (2**32 - 20, 2**32 - 10), (40, 90), (40, 170)]
        with patch.object(limit, "counters", side_effect=readings) as read, patch.object(limit.time, "time") as clock:
            for second in (0, 1, 2, 4, 5, 6, 17, 18):
                clock.return_value = second
                for entry in entries:
                    self.assertTrue(limit.admit(queue, entry, settings))
                self.assertFalse(queue["running"])
            self.assertEqual(read.call_count, 5)
            clock.return_value = 30
            self.assertTrue(limit.admit(queue, entries[0], settings))
            clock.return_value = 32
            with patch.object(sys, "platform", "darwin"):
                self.assertTrue(limit.admit(queue, entries[1], settings))
                self.assertFalse(limit.admit(queue, entries[0], settings))
            clock.return_value = 34
            self.assertIn("CPU", limit.admit(queue, entries[1], settings))
            self.assertEqual(queue["running"], entries[:1])

    def test_system_cpu_counters(self):
        import machine_limit
        idle, total = machine_limit.counters()
        self.assertGreater(total, 0)
        self.assertLessEqual(0, idle)
        self.assertLessEqual(idle, total)

    def slot_command(self, **env):
        script = "import os,sys; print(os.environ['LANTERN_LIMIT_SLOT'], flush=True); sys.stdin.read()"
        proc = subprocess.Popen(self.driver + [sys.executable, "-c", script], env=dict(self.env, **env),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(proc.__exit__, None, None, None)
        self.addCleanup(proc.kill)
        return proc

    def test_parallel_nested_commands_keep_one_slot_after_parent_exits(self):
        self.enable()
        outer = self.slot_command()
        self.assertIn("CPU", outer.stdout.readline())
        slot = outer.stdout.readline().strip()
        inner = [self.slot_command(LANTERN_LIMIT_SLOT=slot) for _ in range(2)]
        for proc in inner:
            self.assertEqual(proc.stdout.readline().strip(), slot)
        outer.communicate(timeout=5)
        self.settings.write_text('{"slots": 2, "cpu_percent": 75}')
        other = self.slot_command()
        output, _ = other.communicate(timeout=5)
        self.assertEqual(other.returncode, 0, output)
        self.assertNotIn("slots busy", output)
        self.settings.write_text('{"slots": 1, "cpu_percent": 75}')
        inner[0].communicate(timeout=5)
        if os.name == "nt":
            inner[1].kill()
            inner[1].wait(timeout=5)
        waiter = self.slot_command()
        self.assertIn("1 of 1 slots busy", waiter.stdout.readline())
        # Closing stdin lets the surviving command release its inherited pipes.
        inner[1].communicate(timeout=5)
        output, _ = waiter.communicate(timeout=5)
        self.assertEqual(waiter.returncode, 0, output)

    def test_one_slot_survives_dead_waiter_and_follows_command(self):
        self.enable()
        processes = {}
        script = "import os,sys,pathlib; pathlib.Path(os.environ['HOME'], str(os.getpid())).touch(); sys.stdin.read()"

        def start():
            home = str(self.home / str(len(processes)))
            env = dict(self.env, HOME=home, USERPROFILE=home, LANTERN_CONFIG_DIR=home, LANTERN_LIMIT_SLOT="expired")
            proc = subprocess.Popen(self.driver + [sys.executable, "-c", script], stdin=subprocess.PIPE, env=env)
            processes[proc.pid] = proc

        def ready(waiters):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                lock = desktop.runtime.FileLock(self.queue.with_suffix(".lock"))
                try:
                    data = desktop.field.read_json(self.queue, {}) if lock.acquire() else {}
                finally:
                    lock.close()
                if data.get("running") and len(data["waiting"]) == waiters:
                    pid = data["running"][0]["pid"]
                    if list(self.home.glob(f"*/{pid}")):
                        return pid, [item["pid"] for item in data["waiting"]]
                time.sleep(0.02)
            self.fail(str(data))

        try:
            for index in range(4):
                (self.home / str(index)).mkdir()
                start()
                if index:
                    holder, waiting = ready(index)
            self.assertEqual(len(list(self.home.glob("*/*[0-9]"))), 1)
            first, middle, last = waiting
            processes[middle].kill()
            processes[middle].wait(3)
            proc, = (p for pid, p in processes.items() if pid not in waiting)
            if os.name == "nt":
                proc.kill()
                proc.wait(3)
                self.assertEqual(ready(2), (holder, [first, last]))
                proc.stdin.close()
            else:
                proc.terminate()
            with proc:
                self.assertEqual(ready(1)[1], [last])
            if os.name != "nt":
                self.assertEqual(proc.returncode, -signal.SIGTERM)
            processes[first].stdin.close()
            self.assertEqual(processes[first].wait(3), 0)
            ready(0)
        finally:
            for proc in processes.values():
                proc.kill()
                proc.stdin.close()
                proc.wait(5)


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

    def kata(self, *args, code=0):
        output = io.StringIO()
        with patch.object(sys, "argv", ["lantern-app", "kata", *args]), redirect_stdout(output), redirect_stderr(output), \
                patch.object(kata_runtime, "windows_tool", lambda name: desktop.HC if name == "hc" else name):
            result = desktop.main()
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    @unittest.skipIf(os.name == "nt", "Creating symlinks can require Windows privileges")
    def test_edit_config_rejects_retargeted_link_with_identical_contents(self):
        from onboard_apply import edit_config

        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "helper.conf"
            first, second = Path(tmp) / "first", Path(tmp) / "second"
            original = b'HELPER_MODEL="one"\n'
            first.write_bytes(original)
            second.write_bytes(original)
            conf.symlink_to(first)

            def retarget(draft):
                conf.unlink()
                conf.symlink_to(second)

            with self.assertRaisesRegex(RuntimeError, "helper.conf changed"):
                edit_config(conf, {"HELPER_MODEL": "two"}, guard=retarget)
            self.assertEqual(conf.resolve(), second.resolve())
            self.assertEqual(first.read_bytes(), original)
            self.assertEqual(second.read_bytes(), original)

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
        monitor_uid, monitor_event = "2" * 26, "3" * 26
        preview_error = False
        active = f"--project=acme cron run list --status=running --limit=100 --executor-label={target} --json"
        history = f"--project=acme cron run list --status=failed,succeeded --limit=100 --executor-label={target} --json"
        issue = dict(uid="issue", short_id="ab12", status="open", labels=[], owner="SECRET", assignment_expires_on="2099-01-01T00:00:00Z")
        show = dict(issue=issue, children=[dict(status="open")], verification=dict(required=True, confirmed=[]))
        replies = {
            "version --json": dict(version="v0.28.0"), "health --json": health,
            "projects show --json -- acme": project,
            "--project=acme list --status open --limit 1 --json": dict(issues=[]),
            "--project=acme ready --sort priority --limit 16 --json": dict(issues=[]),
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
            if argv[3:5] == ["job", "next"]:
                self.assertEqual(argv[1:7], ["--project=acme", "cron", "job", "next", monitor_uid, "--from"])
                if preview_error:
                    return subprocess.CompletedProcess(argv, 3, "", '{"error":{"code":"cron_preview_unavailable"}}')
                start = datetime.strptime(argv[7], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                times = [(start + timedelta(minutes=i + 1)).strftime("%Y-%m-%dT%H:%M:%SZ") for i in range(int(argv[9]))]
                data = dict(kata_api_version=1, job_uid=monitor_uid, definition_event_uid=monitor_event, as_of=argv[7],
                            basis="adapter_trigger", timezone="UTC", status="ready",
                            occurrences=[dict(at=t, local=t) for t in times])
                return subprocess.CompletedProcess(argv, 0, json.dumps(data))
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
            conf.write_bytes(b'\xef\xbb\xbfHELPER_KATA_PROJECT="acme"\r\nHELPER_KATA_RUNTIME=""\r\n')
            check("external monitor")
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
                check("daemon: ready", "open issues: empty", "ready issues: empty", "priority", "authority: local",
                      "define: allowed", "observe: allowed", "Field Status: running", "chat: idle", "runs: none")
            with patch.dict(replies, {"--project=acme ready --sort priority --limit 16 --json": "daemon_api_too_old",
                                      "--project=acme ready --json": dict(issues=[])}):
                check("ready issues: empty", "unlimited")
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
            job = dict(uid="1" * 26, definition_event_uid="4" * 26,
                       definition=dict(definition, trigger=dict(kind="once", at=now)))
            jobs.extend([job, dict(uid=monitor_uid, definition_event_uid=monitor_event, definition=definition)])
            with self.subTest("unapproved schedule beside a working monitor"):
                self.assertNotIn("jobs: blocked", check("monitor: configured", "rejected"))
            with self.subTest("unavailable preview blocks the monitor"):
                preview_error = True
                self.assertNotIn("monitor: configured", check("monitor: blocked", "preview", "runs: none"))
                preview_error = False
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

    def test_kata_recover_only_reads_and_never_adopts_a_live_claim(self):
        real_run, calls = subprocess.run, []
        live, past = "2099-01-01T00:00:00Z", "2026-01-01T00:00:00Z"
        url = "https://example.org/" + "repository-" * 9 + "/pull/7"
        issues = [
            dict(uid="1", short_id="mine", title="Mine", owner="bot", assignment_expires_on=live),
            dict(uid="2", short_id="kept", title="Kept", owner="bot"),
            dict(uid="3", short_id="gone", title="Fix\x1b\u202e parser", owner="bot", assignment_expires_on=past,
                 metadata={"work.attention_msg": "run tests", "work.pr_state": "merged"}),
            dict(uid="4", short_id="wait", title="Wait", blocked=True, blocked_by=[dict(short_id="mine", qualified_id="tools#mine", status="open")]),
            dict(uid="5", short_id="head", title="Parent", owner="bot", assignment_expires_on=live,
                 child_counts=dict(open=1, total=3)),
            dict(uid="6", short_id="asks", title="Pay", metadata={"work.attention": "needs-human"}),
            dict(uid="7", short_id="jams", title="Ship", metadata={"work.attention": "stuck"}),
            dict(uid="8", short_id="late", title="Retry", metadata={
                "work.attention": "needs-human", "work.attention_msg": "claim expired without hand-off"}),
        ]
        for issue in issues:
            issue.setdefault("metadata", {})["work.pr_url"] = url
        issues.append(dict(uid="9", short_id="free", title="Free"))
        page = dict(issues=issues, complete=True)
        replies = {
            "health --json": dict(ok=True, selected=dict(kind="local", state="ready")),
            "projects show --json -- acme": dict(project=dict(name="acme", uid="p", active=True)),
            "--project=acme list --status open --label lantern-task --limit 20 --include-total --json": page,
        }

        def run(argv, **kwargs):
            if argv[0] != "kata":
                return real_run(argv, **kwargs)
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(replies[" ".join(argv[1:])], kata_api_version=1)))

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, dict(
                LANTERN_CONFIG_DIR=tmp, LANTERN_DESKTOP_STATE_DIR=tmp)), patch.object(subprocess, "run", run):
            conf = Path(tmp) / "helper.conf"
            conf.write_text('HELPER_KATA_PROJECT="acme"\n')
            self.assertIn("record mode", self.kata("recover", code=1))
            self.assertFalse(calls)
            conf.write_text('HELPER_KATA_PROJECT="acme"\nHELPER_KATA_RUNTIME="lantern"\n')
            desktop.field.write_json(Path(tmp) / "field-status-outcomes.json",
                                     dict(tasks={"w3:p1": dict(id="gone", issue_uid="3")}, outcomes={}))
            before = sorted((p.name, p.read_bytes()) for p in Path(tmp).iterdir())
            output = self.kata("recover")
            self.assertEqual(before, sorted((p.name, p.read_bytes()) for p in Path(tmp).iterdir()))
            # Another chat can share the actor name, so a live claim is never offered.
            steps = [line.split("next: ")[1] for line in output.splitlines() if "next: " in line]
            self.assertEqual(len(steps), len(issues))
            self.assertEqual([issue["short_id"] for issue, step in zip(issues, steps)
                              if step == "ask Lantern to take it"], ["free"])
            for i in (0, 1, 4):
                self.assertIn("leave it", steps[i])
                self.assertNotIn("check the PR", steps[i])
            for i in (2, 3, 5, 6, 7):
                with self.subTest(linked=issues[i]["short_id"]):
                    self.assertIn("check the PR for finished work", steps[i])
            self.assertIn("PR state: merged", output)
            self.assertIn("clear what blocks", steps[3])
            self.assertIn("needs your decision", steps[5])
            self.assertIn("clear what blocks", steps[6])
            for label in ("needs you", "blocked"):
                with self.subTest(label=label):
                    self.assertIn(f"{label}: no reason recorded", output)
            self.assertIn("check the previous agent", steps[7])
            self.assertIn("check the PR", steps[7])
            self.assertNotIn("kata ", output)
            for part in ("gone  Fix parser · unclaimed · registered to w3:p1", "remains: run tests",
                         "PR: " + url, "blocked by tools#mine", "2/3 children closed", "needs your decision"):
                self.assertIn(part, output)
            page["total"] = 40
            del issues[2]["metadata"]["work.pr_state"]
            del issues[7]["metadata"]["work.pr_url"]
            output = self.kata("recover")
            self.assertIn("9 open assignments shown, more in Kata", output)
            self.assertIn("check the PR", output.split("gone  Fix parser")[1].split("wait  Wait")[0])
            retry = output.split("late  Retry")[1].split("free  Free")[0]
            self.assertIn("check the previous agent", retry)
            self.assertNotIn("check the PR", retry)
            for metadata in ({"work.attention": ["stuck"], "work.attention_msg": "run tests"}, ["stuck"]):
                with self.subTest(malformed=metadata), patch.dict(issues[2], metadata=metadata):
                    output = self.kata("recover")
                    row = output.split("gone  Fix parser")[1].split("wait  Wait")[0]
                    self.assertNotIn("ask Lantern to take it", row)
                    self.assertIn("free  Free", output)
                    if isinstance(metadata, dict):
                        self.assertIn("remains: run tests", row)
            for issue, label in zip(issues[5:7], ("needs you", "blocked")):
                with self.subTest(checklist=label), patch.dict(issue["metadata"], {
                        "work.attention_msg": "\x1b ", "checklist": [dict(done=True), dict(done=True)]}):
                    self.assertIn(f"{label}: no reason recorded · 2/2 steps", self.kata("recover"))
            desktop.field.write_json(Path(tmp) / "chat-start.json", dict(project="acme", project_uid="original"))
            calls.clear()
            with self.subTest("project name reused"):
                self.assertIn("project changed", self.kata("recover", code=1))
                self.assertFalse(any("list" in argv for argv in calls))
            desktop.field.write_json(Path(tmp) / "chat-start.json", dict(project="other", project_uid="elsewhere"))
            page["issues"] = [dict(uid="9", short_id="plan", title="Ship", labels=["lantern-task", "lantern-parent"],
                                   child_counts=dict(open=0, total=0), metadata={"work.pr_url": url})]
            output = self.kata("recover")
            self.assertIn("planned assignments", output)
            self.assertNotIn("ask Lantern to take it", output)
            parent = page["issues"][0]
            for remaining, action in ((2, "check the open children"), (0, "every planned assignment is linked and closed as done")):
                labels = ["lantern-task"] if remaining else parent["labels"]
                with self.subTest(remaining=remaining), patch.dict(parent, labels=labels, child_counts=dict(open=remaining, total=3)):
                    output = self.kata("recover")
                    self.assertIn(action, output)
                    self.assertIn("check the PR", output)
                    self.assertNotIn("taking it", output)
            for attention in ("stuck", "needs-human"):
                parent["metadata"] = {"work.attention": attention}
                output = self.kata("recover")
                self.assertIn("clear what blocks" if attention == "stuck" else "needs your decision", output)
                self.assertNotIn("link the missing", output)
            parent["metadata"]["work.attention_msg"] = "claim expired without hand-off"
            self.assertNotIn("take it again", self.kata("recover"))
            parent.update(blocked=True, metadata={})
            self.assertIn("clear what blocks", self.kata("recover"))

    def test_desktop_prompt_includes_manager_rules_with_or_without_kata(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, state = Path(tmp) / "home", Path(tmp) / "state"
            config = home / ".config/herdr/plugins/config/aigora.lantern"
            config.mkdir(parents=True)
            with desktop_platform("posix"), patch.dict(os.environ, {"LANTERN_DESKTOP_STATE_DIR": str(state)}), \
                    patch.object(Path, "home", return_value=home), \
                    patch.object(desktop.machine_limit, "account_home", return_value=home), \
                    patch.object(desktop, "launcher", return_value=Path("test folder/lantern-app")), \
                    patch.object(desktop, "helper_argv", side_effect=lambda conf, prompt, *_: ["helper", prompt]), \
                    patch.object(desktop, "helper_command", return_value=("codex", "helper")), \
                    patch.object(desktop.os, "chdir"), patch.object(desktop.os, "execv") as execute:
                tasks = (desktop.ROOT / "kata-tasks.md").read_text(encoding="utf-8")
                os.environ.pop("KATA_CLOSE_TRANSCRIPT_ENABLED", None)
                for limits in ('', '{', '{"slots":1}', '{"agents":2}', '{"slots":1,"agents":2}'):
                    project = "example-project" if limits else ""
                    os.environ.pop("LANTERN_CONFIG_DIR", None)
                    (config / "helper.conf").write_bytes(
                        f'HELPER_KATA_PROJECT="{project}"\n'.encode() if project else b"")
                    if project:
                        (config / "limits.json").write_text(limits)
                    desktop.chat()
                    prompt = execute.call_args.args[1][1]
                    self.assertEqual(f"'{desktop.launcher('lantern-app')}' run --" in prompt, "slots" in limits)
                    self.assertEqual(json.dumps(desktop.desktop_launch("start", "--")) in prompt, "agents" in limits)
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
                    # Recreating a project under the same name must not rebind the new chat.
                    start = state / "chat-start.json"
                    desktop.field.write_json(start, dict(desktop.read_state(start), project_uid="previous"))
                    previous = start.read_bytes()
                    original = conf.read_text()
                    conf.write_text('HELPER_KATA_RUNTIME="lantern"\n')
                    with patch.dict(os.environ, HC_TERMINAL_ID="t-failed"), self.assertRaises(RuntimeError):
                        desktop.chat()
                    self.assertEqual(start.read_bytes(), previous)
                    terminal = dict(address="t-failed", created_ms=int(time.time() * 1000))
                    with patch.object(desktop.runtime, "process_start", return_value=None):
                        self.assertFalse(desktop.starting(terminal, state))
                        self.assertTrue(desktop.starting(dict(terminal, address="t-new"), state))
                    conf.write_text(original)
                    for _ in range(2):
                        with self.assertRaisesRegex(RuntimeError, "project changed"):
                            desktop.chat()
                        self.assertEqual(start.read_bytes(), previous)
                        self.assertIn("project changed", self.kata("recover", code=1))
                    conf.write_text(conf.read_text() + 'HELPER_KATA_PROJECT_UID="p"\n')
                    desktop.chat()
                    self.assertEqual(desktop.read_state(start)["project_uid"], "p")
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
                        patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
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

    def test_codex_launch_preserves_listed_hidden_and_unlisted_model_ids(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, PATH=tmp):
            shutil.copyfile(Path(__file__).parent / "fixtures/codex-helper-models.json", Path(tmp) / "models.json")
            command = Path(tmp) / ("codex.cmd" if os.name == "nt" else "codex")
            if os.name == "nt":
                command.write_text('@type "%~dp0models.json"\n')
            else:
                command.write_text('#!/bin/sh\n/bin/cat "${0%/*}/models.json"\n')
                command.chmod(0o700)
            for model in ("gpt-5.1-codex-max", "gpt-5.6-sol", "sol", "gpt-5.6"):
                with self.subTest(model=model):
                    args = desktop.helper_argv({"HELPER_AGENT": "codex", "HELPER_MODEL": model}, "prompt")
                    self.assertEqual(args[args.index("--model") + 1], model)
                    self.assertNotIn('model_reasoning_effort="max"', args)
            args = desktop.helper_argv({"HELPER_AGENT": "codex", "HELPER_MODEL": "astra high"}, "prompt")
            self.assertEqual(args[args.index("--model") + 1], "gpt-6.3-astra")
            self.assertIn('model_reasoning_effort="high"', args)

    def test_codex_coordinator_uses_catalog_persistent_when_no_effort_is_set(self):
        with patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                patch.object(desktop, "codex_route_info",
                             return_value=("gpt-6.3-astra", "persistent", "default", "persistent", False)) as resolve:
            args = desktop.helper_argv({"HELPER_AGENT": "codex", "HELPER_MODEL": "astra"}, "native instructions")
        self.assertIn("--config", args)
        self.assertIn('model_reasoning_effort="persistent"', args)
        self.assertIn('service_tier="default"', args)
        self.assertIn("gpt-6.3-astra", args)
        resolve.assert_called_once_with("astra", coordinator=True)

    def test_codex_phrase_preserves_explicit_effort_and_fast_tier(self):
        with patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                patch.object(desktop, "codex_route_info",
                             return_value=("gpt-6.3-astra", "high", "priority", "high", True)) as resolve:
            args = desktop.helper_argv({
                "HELPER_AGENT": "codex", "HELPER_MODEL": "astra high fast",
            }, "native instructions")
        self.assertIn('model_reasoning_effort="high"', args)
        self.assertIn('service_tier="priority"', args)
        resolve.assert_called_once_with("astra high fast", coordinator=True)

    def test_codex_coordinator_keeps_explicit_effort(self):
        with patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                patch.object(desktop, "codex_route_info",
                             return_value=("gpt-6.3-astra", "medium", "default", "", False)) as resolve:
            args = desktop.helper_argv({
                "HELPER_AGENT": "codex", "HELPER_MODEL": "astra", "HELPER_EFFORT": "high",
            }, "native instructions")
        self.assertIn('model_reasoning_effort="high"', args)
        self.assertIn("gpt-6.3-astra", args)
        self.assertNotIn('model_reasoning_effort="medium"', args)
        self.assertNotIn('service_tier="default"', args)
        resolve.assert_called_once_with("astra", coordinator=False, ignore_effort=True)

    def test_codex_explicit_effort_wins_over_a_phrase_effort(self):
        with patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                patch.object(desktop, "codex_route_info",
                             return_value=("gpt-6.3-astra", "medium", "default", "", False)) as resolve:
            args = desktop.helper_argv({
                "HELPER_AGENT": "codex", "HELPER_MODEL": "astra minimal",
                "HELPER_EFFORT": "high",
            }, "native instructions")
        self.assertIn("gpt-6.3-astra", args)
        self.assertIn('model_reasoning_effort="high"', args)
        self.assertNotIn("astra minimal", args)
        resolve.assert_called_once_with("astra minimal", coordinator=False, ignore_effort=True)

    def test_codex_ordinary_route_keeps_legacy_effort_and_tier_defaults(self):
        with patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                patch.object(desktop, "codex_route_info",
                             return_value=("gpt-5.6-sol", "medium", "default", "", False)) as resolve:
            args = desktop.helper_argv({"HELPER_AGENT": "codex", "HELPER_MODEL": "sol"}, "native instructions")
        self.assertIn("gpt-5.6-sol", args)
        self.assertNotIn("model_reasoning_effort", " ".join(args))
        self.assertNotIn("service_tier", " ".join(args))
        resolve.assert_called_once_with("sol", coordinator=True)

    def test_codex_coordinator_falls_back_without_implicit_settings(self):
        with patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                patch.object(desktop, "codex_route_info",
                             return_value=("gpt-6.3-astra", "medium", "default", "", False)) as resolve:
            args = desktop.helper_argv({"HELPER_AGENT": "codex", "HELPER_MODEL": "astra"}, "native instructions")
        self.assertIn("gpt-6.3-astra", args)
        self.assertNotIn("model_reasoning_effort", " ".join(args))
        self.assertNotIn("service_tier", " ".join(args))
        resolve.assert_called_once_with("astra", coordinator=True)

    def test_codex_coordinator_does_not_assume_model_from_profile_or_extra_config(self):
        for config in (
            {"HELPER_AGENT": "codex", "HELPER_EXTRA_ARGS": "--profile sol"},
            {"HELPER_AGENT": "codex", "HELPER_MODEL": "astra", "HELPER_EXTRA_ARGS": "--config model=sol"},
            {"HELPER_AGENT": "codex", "HELPER_MODEL": "astra",
             "HELPER_EXTRA_ARGS": '--config model_reasoning_effort="high"'},
            {"HELPER_AGENT": "codex", "HELPER_MODEL": ""},
        ):
            with self.subTest(config=config), \
                    patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                    patch.object(desktop, "codex_route_info",
                                 return_value=("gpt-6.3-astra", "medium", "default", "", False)) as resolve:
                args = desktop.helper_argv(config, "native instructions")
            self.assertNotIn('model_reasoning_effort="persistent"', args)
            if config.get("HELPER_EXTRA_ARGS", "").startswith("--config model_reasoning_effort"):
                self.assertIn("gpt-6.3-astra", args)
                resolve.assert_called_once_with("astra", coordinator=False, ignore_effort=True)
            else:
                resolve.assert_not_called()

    def test_codex_coordinator_allows_unrelated_config_extra_args(self):
        with patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                patch.object(desktop, "codex_route_info",
                             return_value=("gpt-6.3-astra", "persistent", "priority", "persistent", True)) as resolve:
            args = desktop.helper_argv({
                "HELPER_AGENT": "codex",
                "HELPER_MODEL": "astra",
                "HELPER_EXTRA_ARGS": "--config service_tier=default",
            }, "native instructions")
        self.assertIn('model_reasoning_effort="persistent"', args)
        self.assertIn("--config", args)
        self.assertIn("service_tier=default", args)
        self.assertNotIn('service_tier="priority"', args)
        resolve.assert_called_once_with("astra", coordinator=True, ignore_fast=True)

    def test_codex_extra_args_recognize_attached_short_overrides(self):
        for extra in ("-mwork", "-m=work", "-pwork", "-p=work", "-cmodel=sol"):
            with self.subTest(extra=extra), \
                    patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                    patch.object(desktop, "codex_route_info") as resolve:
                desktop.helper_argv({
                    "HELPER_AGENT": "codex", "HELPER_MODEL": "astra",
                    "HELPER_EXTRA_ARGS": extra,
                }, "native instructions")
            resolve.assert_not_called()

    def test_codex_unrelated_argument_does_not_disable_coordinator_route(self):
        with patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                patch.object(desktop, "codex_route_info",
                             return_value=("gpt-6.3-astra", "persistent", "default", "persistent", False)) as resolve:
            args = desktop.helper_argv({
                "HELPER_AGENT": "codex", "HELPER_MODEL": "astra",
                "HELPER_EXTRA_ARGS": "--add-dir /work/model_reasoning_effort",
            }, "native instructions")
        self.assertIn('model_reasoning_effort="persistent"', args)
        resolve.assert_called_once_with("astra", coordinator=True)

    def test_codex_extra_args_keep_effort_and_service_tier_overrides_out_of_route(self):
        for extra in ("-cmodel_reasoning_effort=high", "-cservice_tier=default"):
            with self.subTest(extra=extra), \
                    patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                    patch.object(desktop, "codex_route_info",
                                 return_value=("gpt-6.3-astra", "persistent", "priority", "", True)) as resolve:
                args = desktop.helper_argv({
                    "HELPER_AGENT": "codex", "HELPER_MODEL": "astra",
                    "HELPER_EXTRA_ARGS": extra,
                }, "native instructions")
            expected = {"coordinator": extra.startswith("-cservice")}
            if "reasoning_effort" in extra:
                expected["ignore_effort"] = True
            else:
                expected["ignore_fast"] = True
            resolve.assert_called_once_with("astra", **expected)
            if "reasoning_effort" in extra:
                self.assertNotIn('model_reasoning_effort="persistent"', args)
            else:
                self.assertIn("-cservice_tier=default", args)
                self.assertNotIn('service_tier="priority"', args)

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

    def test_desktop_cursor_agent_without_agent(self):
        def assert_helper(config, expected_kind, expected_binary):
            kind, command = desktop.helper_command(config)
            self.assertEqual(kind, expected_kind)
            self.assertTrue(os.path.samefile(command, expected_binary), (command, expected_binary))

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, PATH=tmp):
            binary = Path(tmp) / ("cursor-agent.exe" if os.name == "nt" else "cursor-agent")
            binary.touch(mode=0o755)
            for config in ({}, {"HELPER_AGENT": "cursor"}):
                assert_helper(config, "agent", binary)
            claude = binary.with_name("claude" + binary.suffix)
            claude.touch(mode=0o755)
            assert_helper({}, "claude", claude)
            assert_helper({"HELPER_AGENT": "cursor"}, "agent", binary)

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
                "Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "echo /bin/agent_status.py done"}]}]}}
            personal = work / "personal/bin/agent_status.py"
            personal.parent.mkdir(parents=True)
            personal.touch()
            original["hooks"]["Stop"].append({"matcher": "", "hooks": [
                {"type": "command", "command": f'python3 "{personal}" done'}]})
            offline = work / "offline/bin/agent_status.py"
            for python in ("python3", sys.executable):
                original["hooks"]["Stop"].append({"matcher": "", "hooks": [
                    {"type": "command", "command": f'"{python}" "{offline}" done'}]})
            path.write_text(json.dumps(original))
            with patch.object(desktop, "ROOT", work / "old lantern"):
                desktop.install_claude_hooks(work)
            desktop.install_claude_hooks(work)
            first = json.loads(path.read_text())
            self.assertNotIn("old lantern", path.read_text())
            for event, entries in first["hooks"].items():
                self.assertEqual(len(entries), 5 if event == "Stop" else 1)
                self.assertIn("agent_status.py", entries[-1]["hooks"][0]["command"])
            desktop.install_claude_hooks(work)
            self.assertEqual(json.loads(path.read_text()), first)
            self.assertEqual(first["permissions"], original["permissions"])
            hooks = first["hooks"]
            self.assertEqual(set(hooks), {"SessionStart", "UserPromptSubmit", "PreToolUse", "Notification", "Stop"})
            self.assertEqual(hooks["Notification"][0]["matcher"], "permission_prompt|elicitation_dialog")
            self.assertEqual(hooks["Stop"][:-1], original["hooks"]["Stop"])
            self.assertTrue(hooks["Stop"][-1]["hooks"][0]["command"].endswith(" done"))
            for monitor in (True, True, False):
                desktop.install_claude_hooks(work, monitor=monitor)
                stops = json.loads(path.read_text())["hooks"]["Stop"]
                self.assertEqual(len(stops), 5)
                self.assertEqual(stops[:-1], original["hooks"]["Stop"])
                self.assertTrue(stops[-1]["hooks"][0]["command"].endswith(" idle" if monitor else " done"))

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

    def test_windows_codex_oversized_prompt_routes_once(self):
        config = {"HELPER_AGENT": "codex", "HELPER_MODEL": "astra"}
        binary = r"C:\Program Files\Codex\codex.exe"
        with tempfile.TemporaryDirectory() as tmp, desktop_platform("nt"), \
                patch.dict(os.environ, LANTERN_DESKTOP_STATE_DIR=tmp, LANTERN_CONFIG_DIR=tmp), \
                patch.object(desktop, "read_config", return_value=config), \
                patch.object(desktop, "helper_command", return_value=("codex", binary)), \
                patch.object(desktop, "codex_route_info", return_value=(
                    "gpt-6.3-astra", "persistent", "default", "persistent", False)) as route, \
                patch.object(desktop.os, "chdir"), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as launch, \
                patch.object(Path, "read_text", return_value="x" * 33000):
            desktop.chat()
        route.assert_called_once_with("astra", coordinator=True)
        argv, = launch.call_args.args
        self.assertLess(len(subprocess.list2cmdline(argv).encode("utf-16-le")), 32767 * 2)
        self.assertIn("Read the full Lantern instructions in this folder.", argv[-1])
        self.assertIn('model_reasoning_effort="persistent"', argv)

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
                fg["argv"] = command[:4] + desktop.desktop_launch("start", "--") + command[4:]
                self.assertEqual(desktop.native_process({"foreground": fg, "cwd": str(Path.cwd())})["pid"], child)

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
                (["--no-warnings", str(script)], "jest-worker · bookstore (55)"),
                (["--enable-source-maps", str(script)], "jest-worker · bookstore (55)"),
                (["--eval=private", str(script)], "node · bookstore (55)"),
            ):
                with patch.object(desktop, "process_argv", return_value=["node", *arguments]):
                    self.assertEqual(system_resources.consumer_label(row, {55: project}), expected)

    def test_isolated_python_worker_shows_the_relative_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "bookstore"
            project.mkdir()
            (project / "worker.py").touch()
            row = system_resources.Consumer(55, "start", 80000, "python3", False)
            with patch.object(desktop, "process_argv", return_value=["python3", "-I", "worker.py"]):
                self.assertEqual(system_resources.consumer_label(row, {55: project}), "worker.py · bookstore (55)")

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

    def test_open_home_preserves_layout_on_first_open_and_reuse(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(Path(tmp.name).resolve())
        notice = ["Field Status in t2 runs older Lantern code"]
        home = Path.cwd() / "herdr-app"
        self.seed_herdr_app_home(home)

        def fake_run(argv):
            return '{"layout": "main"}' if argv == [desktop.APP, "status"] else '{"spaces": []}'

        for reused in (False, True):
            with self.subTest(reused=reused):
                state = Path.cwd() / ("reuse" if reused else "new")
                state.mkdir()
                if reused:
                    (state / "home.json").write_text(json.dumps({"terminal": "t1", "helper_binary": "codex"}))
                terminals = [{"address": "t1", "state": "live", "foreground": {"name": "codex"}}] if reused else []
                with patch.dict(os.environ, {"LANTERN_DESKTOP_STATE_DIR": state.name,
                                             "LANTERN_CONFIG_DIR": "./desktop-config",
                                             "HERDR_APP_HOME": str(home)}), \
                        patch.object(desktop, "run", side_effect=fake_run), \
                        patch.object(desktop, "core_calls", return_value=[{"terminals": terminals}]), \
                        patch.object(desktop, "app", return_value={"terminal": "t1"}) as app, \
                        patch.object(desktop, "helper_command", return_value=("codex", "codex")), \
                        patch.object(desktop, "helper_argv", return_value=["codex"]), \
                        patch.object(desktop, "ensure_views", return_value=notice.copy()) as views:
                    result = desktop.open_home()
                for call in app.call_args_list:
                    self.assertNotIn(call.args[0], {"mod.clone", "layout.clone", "layout.switch"})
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

                if start_layout == "main":
                    with patch.dict(os.environ, HERDR_APP_HOME=str(home), LANTERN_DESKTOP_STATE_DIR=str(state)), \
                            patch.multiple(desktop, run=fake_run, app=fake_app):
                        status = desktop.tab_copy_command([])
                    self.assertEqual(calls, [])
                    self.assertFalse(status["enabled"])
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

                if start_layout == "main":
                    desktop.tab_copy.revert_tab_copy(
                        state, fake_app, layout_name="terminals", run_fn=fake_run, app_bin=desktop.APP, home=home)
                    retry = desktop.tab_copy.revert_tab_copy(state, self.fail, run_fn=fake_run, app_bin=desktop.APP, home=home)
                    self.assertEqual(retry["active_layout"], "terminals")
                    with self.subTest(retry="original"):
                        active["layout"] = "main"
                        retry = desktop.tab_copy.revert_tab_copy(state, self.fail, run_fn=fake_run, app_bin=desktop.APP, home=home)
                        self.assertEqual(retry["active_layout"], "main")
                    active["layout"] = "classic"
                    with self.assertRaisesRegex(RuntimeError, "No matching active copy"):
                        desktop.tab_copy.revert_tab_copy(state, self.fail, run_fn=fake_run, app_bin=desktop.APP, home=home)
                    active["layout"] = result["active_layout"]

                reverted = desktop.tab_copy.revert_tab_copy(
                    state, fake_app, home=home, run_fn=fake_run, app_bin=desktop.APP)
                for rel, before in shipped_snapshots.items():
                    self.assertEqual((home / rel).read_text(encoding="utf-8"), before, rel)
                self.assertEqual((reverted["active_layout"], active["layout"]), (start_layout, start_layout))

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
                    with self.assertRaises(desktop.tab_copy.TabCopyUnsupported):
                        desktop.tab_copy.enable_tab_copy(state, fake_run, self.fail, desktop.APP, home=home)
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

                    with self.subTest(retry="managed"):
                        desktop.tab_copy.revert_tab_copy(
                            state, fake_app, layout_name=upgraded["active_layout"], run_fn=fake_run, app_bin=desktop.APP, home=home)
                        before_calls = len(calls)
                        retry = desktop.tab_copy.revert_tab_copy(state, fake_app, run_fn=fake_run, app_bin=desktop.APP, home=home)
                        self.assertEqual(retry["active_layout"], upgraded["active_layout"])
                        self.assertEqual(len(calls), before_calls)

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
                            with self.assertRaises(desktop.tab_copy.TabCopyUnsupported):
                                desktop.tab_copy.enable_tab_copy(state, fake_run, self.fail, desktop.APP, home)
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
