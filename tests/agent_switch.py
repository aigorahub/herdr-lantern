"""Exercise the Desktop switch CLI with simulated Desktop, Core and model tools."""
from __future__ import annotations

import base64
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import desktop


class SwitchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "state & 50%"
        self.task = self.root / "task.md"
        self.task.write_bytes('Continue “résumé” & %PATH%\r\n'.encode("utf-8"))
        self.source = self.agent(1, "claude", "blocked")
        self.dest = self.agent(2, "codex", "idle")
        self.model, self.available = "gpt-x", True
        self.quota = {}
        self.core = "local"
        self.screen = "Workspace /repo/login\n› "
        self.creations, self.sends = [], []
        self.reply = {"terminal": "t2", "pane": "p2"}
        self.started = True
        self.after_read = lambda: None
        for boundary in (patch.dict(os.environ, LANTERN_DESKTOP_STATE_DIR=str(self.state)),
                         patch.multiple(desktop, HC="hc", APP="herdr-app"),
                         patch("subprocess.run", side_effect=self.invoke)):
            boundary.start()
            self.addCleanup(boundary.stop)
        self.configure()

    def agent(self, number, kind, status):
        return {"address": f"t{number}", "pid": number, "state": "live", "cwd": str(self.root),
                "created_ms": 123, "status_ms": 234, "status": {"app": kind, "state": status},
                "foreground": {"pid": 100 + number, "name": kind, "argv": [kind]}}

    def invoke(self, argv, **kwargs):
        def result(value, code=0):
            return subprocess.CompletedProcess(argv, code, value if isinstance(value, str) else json.dumps(value), "")

        if argv[0] == sys.executable:
            kind = argv[2]
            if Path(argv[1]).name == "model-route.py":
                return result({"kind": kind, "model": self.model, "argv": ["-m", self.model]})
            if Path(argv[1]).name == "model-preflight.py":
                return result({"kind": kind, "model": argv[3], "available": self.available, **self.quota},
                              0 if self.available else 3)
        if argv == ["herdr-app", "ls"]:
            tabs = [{"id": "tb1", "name": "source", "terminals": [{"pane": "p1", "terminal": "t1"}]}]
            if self.creations:
                tabs.append({"id": "tb2", "name": self.creations[0]["name"],
                             "terminals": [{"pane": "p2", "terminal": "t2"}]})
            return result({"spaces": [{"id": "s1", "name": "work", "tabs": tabs}]})
        if argv == ["hc", "connect"]:
            answers = {"server.status": {"core": {"id": self.core}, "pid": os.getpid()},
                       "terminal.list": {"terminals": [self.source, self.dest] if self.creations else [self.source]}}
            return result("\n".join(json.dumps({"id": req["id"], "result": answers[req["method"]]})
                                    for req in map(json.loads, kwargs["input"].splitlines())))
        if argv[:3] == ["herdr-app", "do", "tab.new"]:
            self.creations.append(json.loads(argv[3]))
            if self.reply is None:
                raise subprocess.TimeoutExpired(argv, 15)
            return result(self.reply)
        if argv == ["hc", "wait", "--timeout", "30", "t2"]:
            return result({})
        if argv == ["hc", "read", "--lines", "0", "t2"]:
            self.after_read()
            return result(self.screen)
        if argv[:5] == ["hc", "send", "--if", "idle", "t2"]:
            self.sends.append(argv[5])
            return result({"started": self.started})
        self.fail(f"Unexpected call: {argv}")

    def cli(self, *args, fails=False):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["lantern-app", "switch", *args]), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(desktop.main(), 2 if fails else 0, err.getvalue() or out.getvalue())
        return json.loads(err.getvalue() if fails else out.getvalue())

    def configure(self, phrase="x"):
        self.cli("configure", "backup", "--kind", "codex", "--model", phrase)

    def offer(self, **opts):
        return self.cli("offer", "--pane", "p1", "--reason", "limit", **opts)

    def start(self, offer, **opts):
        return self.cli("start", "--pane", "p1", "--token", offer["token"], "--route", "backup",
                        "--context-file", str(self.task), **opts)

    def test_explicit_handoff_preserves_source_and_private_context(self):
        self.source["status"]["state"] = "error"
        offer = self.offer()
        self.assertEqual((offer["limit_reason"], offer["alternatives"][0]["quota"]), ("limit", "unknown"))
        self.assertFalse(self.creations or self.sends)
        done = self.start(offer)
        self.assertEqual(self.creations, [{"name": done["replacement_label"], "space": "s1",
                                           "folder": str(self.root), "focus": False,
                                           "argv": ["codex", "--no-daemon", "-m", "gpt-x"]}])
        prompt, = self.sends
        self.assertNotIn("résumé", prompt)
        context = Path(base64.b64decode(prompt.split()[-1]).decode("utf-8"))
        self.assertEqual(context.parent, self.state)
        if os.name != "nt":
            self.assertEqual(context.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(context.read_text(encoding="utf-8"))["context"].encode(), self.task.read_bytes())
        self.assertEqual(self.start(offer, fails=True)["replacement_terminal"], "t2")
        self.assertEqual((len(self.creations), len(self.sends)), (1, 1))

    def test_concurrent_start_waits_for_explicit_retry(self):
        offer = self.offer()
        lock = desktop.runtime.FileLock(self.state / "switch.lock")
        try:
            self.assertTrue(lock.acquire())
            self.start(offer, fails=True)
            self.assertFalse(self.creations or self.sends)
        finally:
            lock.close()
        self.start(offer)
        self.assertEqual((len(self.creations), len(self.sends)), (1, 1))

    def test_core_turn_process_and_directory_are_bound_to_offer(self):
        for obj, key, value in ((self.source, "status_ms", 999), (self.source, "created_ms", 999),
                                (self.source["foreground"], "pid", 981), (self.source, "cwd", str(self.state)),
                                (self.source, "turn", 3), (self.source, "foreground", {"pid": 101, "name": "sh"}),
                                (self.source["status"], "state", "working")):
            with self.subTest(key=key):
                offer = self.offer()
                with patch.dict(obj, {key: value}):
                    self.start(offer, fails=True)
        offer = self.offer()
        self.core = "new"
        self.start(offer, fails=True)
        self.source.pop("created_ms")
        self.offer(fails=True)
        self.assertFalse(self.creations or self.sends)

    def test_route_catalog_and_preflight_must_still_match(self):
        offer = self.offer()
        self.configure("new phrase")
        self.start(offer, fails=True)
        offer = self.offer()
        self.model = "another"
        self.start(offer, fails=True)
        offer = self.offer()
        self.available = False
        self.start(offer, fails=True)
        unavailable = self.offer()
        self.assertEqual(unavailable["alternatives"][0]["quota"], "unknown")
        self.available = True
        self.start(unavailable, fails=True)
        self.available = False
        self.quota = {"quota": "unavailable"}
        self.assertEqual(self.offer()["alternatives"][0]["quota"], "unavailable")
        self.assertFalse(self.creations or self.sends)

    def test_ambiguous_creation_consumes_offer(self):
        offer = self.offer()
        self.reply = None
        error = self.start(offer, fails=True)
        self.assertEqual(error["replacement_label"], self.creations[0]["name"])
        self.start(offer, fails=True)
        self.assertEqual((len(self.creations), len(self.sends)), (1, 0))

    def test_unconfirmed_delivery_consumes_offer(self):
        offer = self.offer()
        self.started = False
        self.start(offer, fails=True)
        self.start(offer, fails=True)
        self.assertEqual((len(self.creations), len(self.sends)), (1, 1))

    def test_busy_agent_login_dialog_or_stale_destination_gets_no_task(self):
        for screen in ("Choose a theme\n> ", "Sign in\n› ", "Waiting for login...",
                       "Choose login method\n> Browser", "Authentication method:\n> ChatGPT",
                       "How would you like to continue?\n› 1. Sign in with ChatGPT\n  2. Enter API key",
                       "Would you like to update now?\n> 1. Update now\n› ",
                       "Quick safety check\n❯ 1. Yes, I trust this folder\nEnter to confirm · Esc to cancel",
                       "› 1. Yes, proceed\n  2. No, cancel", "› \nEnter to confirm · Esc to cancel",
                       "❯ An unfinished draft"):
            with self.subTest(screen=screen):
                self.screen = screen
                self.creations.clear()
                offer = self.offer()
                self.start(offer, fails=True)
                self.start(offer, fails=True)
                self.assertEqual(len(self.creations), 1)
        self.screen = "› "
        for obj, key, value in ((self.dest, "cwd", str(self.state)), (self.dest["status"], "state", "working"),
                                (self.dest["status"], "app", "claude"), (self.reply, "terminal", "t1"),
                                (self.reply, "pane", "p1"), (self.dest, "foreground", {"pid": 12, "argv": ["sh"]})):
            with self.subTest(key=key), patch.dict(obj, {key: value}):
                self.creations.clear()
                self.start(self.offer(), fails=True)
        self.creations.clear()
        self.after_read = lambda: self.source.update(status_ms=345)
        self.start(self.offer(), fails=True)
        self.assertFalse(self.sends)


if __name__ == "__main__":
    unittest.main()
