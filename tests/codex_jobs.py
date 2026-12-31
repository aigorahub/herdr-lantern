"""Safety and persistence tests for bounded headless Codex jobs."""

import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))


def load():
    spec = importlib.util.spec_from_file_location("codex_headless", BIN / "codex_headless.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


jobs = load()


ROUTE = {
    "kind": "codex",
    "model": "gpt-6-astra",
    "effort": "medium",
    "fast": False,
    "argv": ["-m", "gpt-6-astra", "-c", 'model_reasoning_effort="medium"'],
}


class RouteError(RuntimeError):
    pass


class CheckError(RuntimeError):
    pass


def route_module():
    return types.SimpleNamespace(codex_route=lambda phrase: ROUTE, RouteError=RouteError)


def checker_module(status=0, report='{"available":true}'):
    def check(kind, model, effort):
        print(report)
        return status

    return types.SimpleNamespace(check=check, CheckError=CheckError)


class Runner:
    def __init__(self, returncode=0, write_result=True):
        self.returncode = returncode
        self.write_result = write_result
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.write_result:
            output = Path(command[command.index("-o") + 1])
            output.write_text("saved result\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode)


class CodexJobs(unittest.TestCase):
    def run_one(self, mode, runner=None):
        runner = runner or Runner()
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            cwd = root / "repo"
            state = root / "state"
            cwd.mkdir()
            report = jobs.run_job(
                mode=mode,
                cwd=cwd,
                state_dir=state,
                job=f"daily-{mode}",
                model_phrase="default",
                prompt="Do one bounded thing.",
                route_module=route_module(),
                checker_module=checker_module(),
                runner=runner,
                resolver=lambda command: command,
            )
            command, kwargs = runner.calls[0]
            self.assertEqual(Path(report["result"]).read_text(encoding="utf-8"), "saved result\n")
            self.assertFalse(report["session_persisted"])
            self.assertIn("--ephemeral", command)
            self.assertIn("--skip-git-repo-check", command)
            self.assertEqual(command[:2], ["codex", "exec"])
            self.assertNotIn("resume", command)
            self.assertNotIn("fork", command)
            self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", command)
            self.assertNotIn("Do one bounded thing.", command)
            self.assertIn("Do not expose, copy, or persist authentication material", kwargs["input"])
            self.assertIsNone(kwargs.get("env"))
            return command

    def test_windows_batch_shim_escapes_cmd_metacharacters(self):
        from win_cmd import cmd_argv

        argv = cmd_argv(
            [r"C:\Tools\codex.cmd", "exec", "-C", r"C:\Work\R&D\repo", "-o", r"C:\Users\O\R&D Space\out.md"],
            r"C:\Windows\System32\cmd.exe",
        )
        self.assertEqual(argv[:4], [r"C:\Windows\System32\cmd.exe", "/d", "/s", "/c"])
        self.assertIn(r"C:\Work\R^&D\repo", argv[4])
        self.assertIn(r'"C:\Users\O\R&D Space\out.md"', argv[4])
        self.assertNotIn("R&D Space", argv[4].split('"')[0])

    def test_research_is_ephemeral_and_read_only(self):
        command = self.run_one("research")
        self.assertIn("read-only", command)
        self.assertNotIn("--approve-for-me", command)

    def test_update_is_ephemeral_workspace_write_without_yolo(self):
        command = self.run_one("update")
        self.assertIn("--approve-for-me", command)
        self.assertNotIn("danger-full-access", command)

    def test_live_route_passes_current_fast_tier_to_headless_codex(self):
        actual_route = jobs.load_module("headless_route_integration", "model-route.py")
        catalog = json.dumps({"models": [{
            "slug": "gpt-5.6-luna", "display_name": "GPT-5.6 Luna",
            "visibility": "list", "default_reasoning_level": "medium",
            "supported_reasoning_levels": [{"effort": "xhigh"}, {"effort": "medium"}],
            "service_tiers": [{"id": "live-fast", "name": "Fast"}],
            "additional_speed_tiers": ["fast"],
        }]})
        runner = Runner()
        with tempfile.TemporaryDirectory() as root, patch.object(
            actual_route, "run_catalog", return_value=catalog
        ):
            cwd = Path(root) / "repo"
            cwd.mkdir()
            report = jobs.run_job(
                mode="research", cwd=cwd, state_dir=Path(root) / "state",
                job="luna-route", model_phrase="5.6 luna xhigh fast",
                prompt="Read only.", route_module=actual_route,
                checker_module=checker_module(), runner=runner,
                resolver=lambda command: command,
            )
        command = runner.calls[0][0]
        self.assertEqual(report["model"], "gpt-5.6-luna")
        self.assertIn('model_reasoning_effort="xhigh"', command)
        self.assertIn('service_tier="live-fast"', command)

    def test_result_must_be_outside_checkout_and_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            cwd = Path(root) / "repo"
            cwd.mkdir()
            common = dict(
                mode="research",
                cwd=cwd,
                job="once",
                model_phrase="default",
                prompt="Inspect.",
                route_module=route_module(),
                checker_module=checker_module(),
                runner=Runner(),
                resolver=lambda command: command,
            )
            with self.assertRaisesRegex(jobs.JobError, "outside the product checkout"):
                jobs.run_job(state_dir=cwd / ".state", **common)
            self.assertFalse((cwd / ".state").exists())
            state = Path(root) / "state"
            jobs.run_job(state_dir=state, **common)
            with self.assertRaisesRegex(jobs.JobError, "refusing to overwrite"):
                jobs.run_job(state_dir=state, **common)

    def test_overlapping_jobs_cannot_share_an_output(self):
        with tempfile.TemporaryDirectory() as root:
            cwd = Path(root) / "repo"
            cwd.mkdir()
            common = dict(mode="research", cwd=cwd, state_dir=Path(root) / "state",
                          job="one", model_phrase="default", prompt="Inspect.",
                          route_module=route_module(), checker_module=checker_module(),
                          resolver=lambda command: command)
            second = Runner()

            def first(command, **kwargs):
                with self.assertRaises(jobs.JobError):
                    jobs.run_job(runner=second, **common)
                return Runner()(command, **kwargs)

            result = jobs.run_job(runner=first, **common)
            self.assertEqual(second.calls, [])
            self.assertEqual(Path(result["result"]).read_text(), "saved result\n")
            common["job"] = "two"
            with self.assertRaisesRegex(jobs.JobError, "status 9"):
                jobs.run_job(runner=Runner(returncode=9), **common)
            with self.assertRaisesRegex(jobs.JobError, "refusing to overwrite"):
                jobs.run_job(runner=second, **common)
            self.assertEqual(second.calls, [])

    def test_interrupted_launcher_requires_writer_check_before_retry(self):
        with tempfile.TemporaryDirectory() as root:
            cwd = Path(root) / "repo"
            cwd.mkdir()
            common = dict(mode="update", cwd=cwd, state_dir=Path(root) / "state",
                          job="one", model_phrase="default", prompt="Update.",
                          route_module=route_module(), checker_module=checker_module(),
                          resolver=lambda command: command)

            def interrupted(command, **kwargs):
                raise KeyboardInterrupt

            with self.assertRaises(KeyboardInterrupt):
                jobs.run_job(runner=interrupted, **common)
            second = Runner()
            with self.assertRaises(jobs.JobError):
                jobs.run_job(runner=second, **common)
            self.assertFalse(second.calls)

    def test_preserve_both_results_if_an_older_launcher_publishes(self):
        with tempfile.TemporaryDirectory() as root:
            cwd = Path(root) / "repo"
            cwd.mkdir()
            state = Path(root) / "state"
            final = state / "headless" / "one.md"

            def finish(command, **kwargs):
                final.write_text("earlier result")
                return Runner()(command, **kwargs)

            with self.assertRaises(jobs.JobError):
                jobs.run_job(mode="research", cwd=cwd, state_dir=state, job="one",
                             model_phrase="default", prompt="Inspect.", runner=finish,
                             resolver=lambda command: command, route_module=route_module(),
                             checker_module=checker_module())
            self.assertEqual(final.read_text(), "earlier result")
            self.assertIn("saved result\n", [file.read_text() for file in final.parent.glob("*.md")])

    def test_output_directory_cannot_be_the_checkout_or_a_sibling_inside_it(self):
        with tempfile.TemporaryDirectory() as root:
            checkout = Path(root) / "headless"
            cwd = checkout / "source"
            cwd.mkdir(parents=True)
            (checkout / ".git").mkdir()
            runner = Runner()
            original = checkout.stat().st_mode
            for state in (Path(root), checkout / "other"):
                with self.subTest(state=state), self.assertRaisesRegex(jobs.JobError, "outside"):
                    jobs.run_job(mode="research", cwd=cwd, state_dir=state, job="one",
                                 model_phrase="default", prompt="Inspect.", runner=runner,
                                 resolver=lambda command: command, route_module=route_module(),
                                 checker_module=checker_module())
            self.assertEqual(checkout.stat().st_mode, original)
            self.assertFalse((checkout / "other").exists())
            self.assertFalse(runner.calls)

    def test_failed_or_empty_run_is_not_reported_complete(self):
        for runner, message in ((Runner(returncode=9), "status 9"),
                                (Runner(write_result=False), "without a final result")):
            with self.subTest(message=message), tempfile.TemporaryDirectory() as root:
                cwd = Path(root) / "repo"
                cwd.mkdir()
                with self.assertRaisesRegex(jobs.JobError, message):
                    jobs.run_job(
                        mode="update",
                        cwd=cwd,
                        state_dir=Path(root) / "state",
                        job="one-shot",
                        model_phrase="default",
                        prompt="Update.",
                        route_module=route_module(),
                        checker_module=checker_module(),
                        runner=runner,
                        resolver=lambda command: command,
                    )

    def test_preflight_failure_stops_before_codex(self):
        runner = Runner()
        with tempfile.TemporaryDirectory() as root:
            cwd = Path(root) / "repo"
            cwd.mkdir()
            with self.assertRaisesRegex(jobs.JobError, "quota exhausted"):
                jobs.run_job(
                    mode="research",
                    cwd=cwd,
                    state_dir=Path(root) / "state",
                    job="research-once",
                    model_phrase="default",
                    prompt="Research.",
                    route_module=route_module(),
                    checker_module=checker_module(
                        status=3,
                        report='{"available":false,"reason":"quota exhausted"}',
                    ),
                    runner=runner,
                    resolver=lambda command: command,
                )
        self.assertEqual(runner.calls, [])

    def test_cli_passes_cwd_and_model_phrase_to_a_fresh_ephemeral_run(self):
        report = {"status": "complete", "session_persisted": False}
        with patch.object(jobs, "run_job", return_value=report) as run:
            stdout = io.StringIO()
            with patch.object(sys, "stdout", stdout), patch.dict(
                jobs.os.environ, {"LANTERN_HERD_STATE_DIR": r"C:\private\lantern"}
            ):
                status = jobs.main([
                    "research",
                    "--cwd", r"C:\work\notes",
                    "--model", "astra high",
                    "--job", "state-2026-09-15",
                    "Read durable context and report current state.",
                ])
        self.assertEqual(status, 0)
        self.assertEqual(run.call_args.kwargs["cwd"], Path(r"C:\work\notes"))
        self.assertEqual(run.call_args.kwargs["model_phrase"], "astra high")
        self.assertEqual(run.call_args.kwargs["mode"], "research")
        self.assertFalse(json_from(stdout.getvalue())["session_persisted"])

    def test_non_ascii_prompt_reaches_codex_as_utf8_in_a_legacy_locale(self):
        prompt = "Check caf\u00e9 \u2192 deploy"
        driver = """
import functools, sys
sys.path.insert(0, sys.argv[1])
import codex_jobs as t
child = "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())"
t.jobs.run_job = functools.partial(
    t.jobs.run_job, route_module=t.route_module(), checker_module=t.checker_module(),
    resolver=lambda command: [sys.executable, "-c", child, command[command.index("-o") + 1]])
argv = ["research", "--cwd", sys.argv[2], "--state-dir", sys.argv[3], "--job", "one"]
sys.exit(t.jobs.main(argv + sys.argv[4:]))
"""
        # Windows ignores LC_ALL and uses its ANSI code page.
        env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
        env.pop("PYTHONIOENCODING", None)
        # POSIX passes raw bytes to the interpreter. Windows passes Unicode.
        argument = prompt.encode("utf-8") if os.name == "posix" else prompt
        cases = [
            ("argument", [argument], b"", 0),
            ("stdin", [], prompt.encode("utf-8"), 0),
            ("stdin that is not UTF-8", [], b"caf\xe9", 2),
        ]
        if os.name == "posix":
            cases.append(("argument that is not UTF-8", [b"caf\xe9"], b"", 2))
        for source, extra, stdin, status in cases:
            with self.subTest(source=source), tempfile.TemporaryDirectory() as root:
                cwd, state = Path(root) / "repo", Path(root) / "state"
                cwd.mkdir()
                done = subprocess.run(
                    [sys.executable, "-c", driver, str(Path(__file__).parent), str(cwd),
                     str(state), *extra], input=stdin, capture_output=True, env=env)
                self.assertEqual(done.returncode, status, done.stderr)
                self.assertNotIn(b"Traceback", done.stderr)
                if status == 0:
                    received = (state / "headless" / "one.md").read_bytes()
                    self.assertIn(prompt.encode("utf-8"), received)
                else:
                    self.assertIn(b"UTF-8", done.stderr)
                    self.assertFalse((state / "headless").exists())

    def test_cli_requires_cwd_and_names_the_removed_profile(self):
        cases = (
            (["research", "--job", "once", "Read only."], "--cwd is required"),
            (["research", "--profile", "old", "--job", "once", "Read only."],
             "--profile was removed; pass --cwd"),
        )
        for argv, message in cases:
            with self.subTest(argv=argv), patch.object(jobs, "run_job") as run:
                stderr = io.StringIO()
                with patch.object(sys, "stderr", stderr), patch.dict(
                    jobs.os.environ, {"LANTERN_HERD_STATE_DIR": r"C:\private\lantern"}
                ):
                    status = jobs.main(argv)
                self.assertEqual(status, 2)
                self.assertIn(message, stderr.getvalue())
                run.assert_not_called()


def json_from(value):
    import json
    return json.loads(value)


if __name__ == "__main__":
    unittest.main()
