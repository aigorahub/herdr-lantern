"""Desktop goal and local Elves reports, with no live terminal calls."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import desktop
import floors


class Floors(unittest.TestCase):
    def test_goals_reads_only_local_agent_screens_and_omits_unrelated_text(self):
        spaces = [{"id": "s1", "name": "work", "tabs": [{
            "id": "b1", "name": "login", "terminals": [
                {"pane": "p1", "terminal": "t1"}, {"pane": "p2", "terminal": "t2"},
                {"pane": "p3", "terminal": None, "mod": "files"},
                {"pane": "p4", "terminal": "t4"}, {"pane": "p5", "terminal": "t5"}]}]},
            {"id": "s2", "name": "away", "machine": "ssh", "tabs": [{
                "id": "b2", "name": "remote", "terminals": [{"pane": "p6", "terminal": "ssh/t6"}]}]}]
        terminals = [
            {"address": "t1", "state": "live", "cwd": "/work", "status": {"app": "claude", "state": "done"}},
            {"address": "t2", "state": "live", "cwd": "/work", "status": None},
            {"address": "t3", "state": "live", "parent": "t1", "status": {"app": "codex", "state": "idle"}},
            {"address": "t4", "state": "live", "cwd": "/work", "status": {"app": "codex", "state": "blocked"}},
            {"address": "t5", "state": "live", "cwd": "/work", "status": {"app": "codex", "state": "working"},
             "foreground": {"argv": [str(Path.cwd() / "herdr"), "terminal", "attach", "legacy"]}},
        ]
        seen = []

        def reply(argv, **kwargs):
            if argv == [desktop.APP, "ls"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"spaces": spaces}), "")
            if argv == [desktop.HC, "connect"]:
                data = {"server.status": {"core": {"id": "test"}, "pid": os.getpid()},
                        "terminal.list": {"terminals": terminals}}
                lines = [json.dumps({"id": call["id"], "result": data[call["method"]]})
                         for call in map(json.loads, kwargs["input"].splitlines())]
                return subprocess.CompletedProcess(argv, 0, "\n".join(lines), "")
            self.assertEqual(argv[:-1], [desktop.HC, "read", "--lines", "0"])
            self.assertLessEqual(kwargs["timeout"], desktop.READ_SECONDS)
            seen.append(argv[-1])
            if argv[-1] == "t4":
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            screen = ("private text\n※ recap: Goal: fix login. Next: your go-ahead to merge #12.\n"
                      "private text\n◎ /goal active (2h)\n")
            return subprocess.CompletedProcess(argv, 0, screen, "")

        with patch.object(subprocess, "run", side_effect=reply), redirect_stdout(io.StringIO()) as out:
            floors.main(["goals"])
        self.assertCountEqual(seen, ["t1", "t4"])
        for item in ("fix login", "merge #12", "/goal 2h", "t4", "blocked", "unavailable"):
            self.assertIn(item, out.getvalue())
        self.assertNotIn("private text", out.getvalue())

    def test_explicit_elves_root_replaces_defaults_and_displays_only_freshest_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            scan = home / "scan"

            def record(folder, run, status, days=0):
                folder.mkdir(parents=True)
                path = folder / ".elves-session.json"
                path.write_text(json.dumps({"run_id": run, "status": status,
                                            "batches": [{"id": "B1", "status": "open"}]}), encoding="utf-8")
                stamp = time.time() - days * 86400
                os.utime(path, (stamp, stamp))

            record(home / "Projects/outside", "bait", "running")
            record(scan / "old", "same", "executing", 21)
            record(scan / "new", "same", "reviewing")
            record(scan / "quiet", "other", "running", 21)
            record(scan / "new/out-of-depth", "too-deep", "running")
            (scan / ".elves-session.json").write_bytes(b"\xff")
            with patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(floors.main(["elves", "--root", str(scan), "--max-depth", "1"]), 0)
            self.assertIn("reviewing", out.getvalue())
            self.assertIn("B1", out.getvalue())
            self.assertIn("stale 1", out.getvalue())
            for other in ("outside", "executing", "out-of-depth"):
                self.assertNotIn(other, out.getvalue())

    def test_broken_desktop_inventory_still_reports_local_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".elves-session.json").write_text('{"status":"executing"}', encoding="utf-8")
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "{}", "")), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertNotEqual(floors.main(["--root", tmp]), 0)
            self.assertIn("unavailable", out.getvalue())
            self.assertIn("executing", out.getvalue())

    def test_elves_cli_honors_configured_root_without_following_session_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scan = root / "My Projects"
            scan.mkdir()
            outside = root / "Projects"
            (outside / ".elves/runtime").mkdir(parents=True)
            (outside / ".elves/runtime/job").write_text("active", encoding="utf-8")
            (outside / ".elves-session.json").write_text('{"status":"reviewing"}', encoding="utf-8")
            (root / "helper.conf").write_text('HELPER_CWD="~/My Projects"\n', encoding="utf-8")
            record = scan / ".elves-session.json"
            record.write_text(json.dumps({"status": "running", "worktree_path": str(outside)}), encoding="utf-8")
            old = time.time() - 21 * 86400
            os.utime(record, (old, old))
            env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, LANTERN_CONFIG_DIR=tmp,
                       LANTERN_HC_BIN=str(root / "no-hc"), LANTERN_APP_BIN=str(root / "no-app"))
            result = subprocess.run([sys.executable, str(desktop.ROOT / "bin/desktop.py"), "floors", "elves"],
                                    env=env, capture_output=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("stale 1", result.stdout)
            self.assertNotIn("reviewing", result.stdout)


if __name__ == "__main__":
    unittest.main()
