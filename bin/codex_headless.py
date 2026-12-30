#!/usr/bin/env python3
"""Run a bounded Codex exec job with session persistence disabled."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Callable, Sequence

BIN = Path(__file__).resolve().parent
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
from usage_runtime import FileLock
from win_cmd import cmd_argv

JOB_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
PROMPT_PREFIX = """This is a bounded, one-shot Codex job.
Do not expose, copy, or persist authentication material.
If the work needs repeated steering or a durable live session, stop and say so instead of expanding scope.

Task:
"""


class JobError(RuntimeError):
    """A safe headless job could not be started or completed."""


def load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, BIN / filename)
    if spec is None or spec.loader is None:
        raise JobError(f"could not load {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def inside(path: Path, parent: Path) -> bool:
    # Case and Unicode aliases on macOS can name the same checkout.
    for ancestor in (path, *path.parents):
        try:
            if ancestor.samefile(parent):
                return True
        except FileNotFoundError:
            continue
    return False


def result_paths(cwd: Path, state_dir: Path, job: str) -> tuple[Path, Path]:
    # Linked worktrees have a .git file. A non-Git task still owns its working directory.
    checkout = next((path for path in (cwd, *cwd.parents) if (path / ".git").exists()), cwd)
    output_dir = (state_dir / "headless").resolve()
    if inside(state_dir, checkout) or inside(output_dir, checkout):
        raise JobError("headless result directory must be outside the product checkout")
    return output_dir / f"{job}.md", output_dir / f".{job}.partial.md"


def require_vacant(final: Path, partial: Path) -> None:
    for path in (final, partial):
        if path.exists() or path.is_symlink():
            raise JobError(f"refusing to overwrite headless result: {path}")


def resolve_codex(argv: list[str]) -> list[str]:
    executable = shutil.which(argv[0])
    if executable is None:
        raise JobError("codex command not found")
    command = [executable, *argv[1:]]
    if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
        return cmd_argv(command, os.environ.get("COMSPEC", "cmd.exe"))
    return command


def build_command(
    mode: str,
    cwd: Path,
    partial: Path,
    route: dict[str, object],
) -> list[str]:
    model_argv = route.get("argv")
    if not isinstance(model_argv, list) or not all(isinstance(item, str) for item in model_argv):
        raise JobError("model route returned invalid argv")
    permission_argv = ["-s", "read-only"] if mode == "research" else ["--approve-for-me"]
    command = [
        "codex",
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        *model_argv,
        *permission_argv,
        "-C",
        str(cwd),
        "-o",
        str(partial),
        "-",
    ]
    forbidden = {"resume", "fork", "--dangerously-bypass-approvals-and-sandbox"}
    if forbidden.intersection(command):
        raise JobError("unsafe or persistent Codex argv in headless route")
    return command


def preflight(route: dict[str, object], checker) -> None:
    model = route.get("model")
    effort = route.get("effort") or ""
    if not isinstance(model, str) or not isinstance(effort, str):
        raise JobError("model route returned invalid identity")
    output = io.StringIO()
    try:
        with redirect_stdout(output):
            status = checker.check("codex", model, effort)
    except checker.CheckError as error:
        raise JobError(str(error)) from error
    if status == 0:
        return
    try:
        report = json.loads(output.getvalue())
        reason = report.get("reason", "model is unavailable")
    except (json.JSONDecodeError, AttributeError):
        reason = "model preflight failed"
    raise JobError(str(reason))


def run_job(
    *,
    mode: str,
    cwd: Path,
    state_dir: Path,
    job: str,
    model_phrase: str,
    prompt: str,
    route_module=None,
    checker_module=None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    resolver: Callable[[list[str]], list[str]] = resolve_codex,
) -> dict[str, object]:
    cwd = cwd.expanduser().resolve()
    state_dir = state_dir.expanduser().resolve()
    if mode not in {"research", "update"}:
        raise JobError("mode must be research or update")
    if not cwd.is_dir():
        raise JobError(f"working directory does not exist: {cwd}")
    if not prompt.strip():
        raise JobError("task prompt is empty")
    if not JOB_RE.fullmatch(job):
        raise JobError("job must match [a-z][a-z0-9_-]{0,63}")

    final, partial = result_paths(cwd, state_dir, job)
    # Keep the descriptor open through publication. Never remove a competing writer's lock.
    lock = FileLock(final.parent / f".{job}.lock")
    try:
        if not lock.acquire():
            raise JobError(f"headless job already running: {job}")
        require_vacant(final, partial)
        return run_reserved(mode, cwd, job, model_phrase, prompt, route_module, checker_module,
                            runner, resolver, final, partial)
    finally:
        lock.close()


def run_reserved(mode, cwd, job, model_phrase, prompt, route_module, checker_module,
                 runner, resolver, final, partial) -> dict[str, object]:
    marker = final.parent / f".{job}.running"
    if marker.exists():
        raise JobError(f"Interrupted job. Check its writer and saved work before clearing {marker}")
    route_module = route_module or load_module("lantern_model_route", "model-route.py")
    checker_module = checker_module or load_module("lantern_model_preflight", "model-preflight.py")
    try:
        route = route_module.codex_route(model_phrase)
    except route_module.RouteError as error:
        raise JobError(str(error)) from error
    preflight(route, checker_module)
    command = build_command(mode, cwd, partial, route)

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{job}.", suffix=".md", dir=final.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    temporary.unlink()
    command[command.index(str(partial))] = str(temporary)
    try:
        try:
            argv = resolver(command)
            # A child can survive its launcher. An interrupted wait must leave the reservation.
            with marker.open("x", encoding="utf-8") as handle:
                json.dump({"cwd": str(cwd), "output": str(temporary), "launcher": os.getpid()}, handle)
                handle.flush()
                os.fsync(handle.fileno())
            completed = runner(
                argv,
                input=PROMPT_PREFIX + prompt.strip() + "\n",
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except OSError as error:
            raise JobError(f"could not run Codex: {error}") from error
        if temporary.exists() and temporary.stat().st_size:
            destination = partial if completed.returncode else final
            # A previous launcher may not take the reservation. Link never replaces its result.
            try:
                temporary.chmod(0o600)
                require_vacant(final, partial)
                os.link(temporary, destination)
            except (JobError, OSError) as error:
                raise JobError(f"could not publish {destination}. Result retained at {temporary}") from error
            temporary.unlink()
        elif completed.returncode == 0:
            marker.unlink()
            raise JobError("Codex completed without a final result")
        marker.unlink()
        if completed.returncode != 0:
            raise JobError(f"Codex exited with status {completed.returncode}")
    finally:
        if not marker.exists() and temporary.exists() and not temporary.stat().st_size:
            temporary.unlink()

    return {
        "status": "complete",
        "mode": mode,
        "job": job,
        "model": route["model"],
        "effort": route.get("effort"),
        "fast": route.get("fast", False),
        "result": str(final),
        "session_persisted": False,
    }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Run a bounded Codex job via exec --ephemeral and save its final response privately."
    )
    result.add_argument("mode", choices=("research", "update"))
    result.add_argument("--cwd", type=Path)
    # Pinned profiles were removed. A private prompt.md seeded before that can
    # still pass --profile, so main() names the replacement flags instead of
    # letting argparse print a bare usage error.
    result.add_argument("--profile", help=argparse.SUPPRESS)
    result.add_argument("--job", required=True)
    result.add_argument("--model", help="spoken Codex model phrase (default: live Codex default)")
    result.add_argument(
        "--state-dir",
        type=Path,
        help="Lantern state root (defaults to LANTERN_HERD_STATE_DIR)",
    )
    result.add_argument("prompt", nargs="?", help="task text; omit to read stdin")
    return result


def main(argv: Sequence[str] | None = None) -> int:
    # The optional prompt may follow flags after the mode positional. Python
    # 3.12 parse_args rejects that order; the CLI has always documented it.
    args = parser().parse_intermixed_args(argv)
    cwd = args.cwd
    model_phrase = args.model or "default"
    if args.profile is not None:
        print("codex-headless: --profile was removed; pass --cwd <folder> and, "
              "if needed, --model <phrase>", file=sys.stderr)
        return 2
    if cwd is None:
        print("codex-headless: --cwd is required", file=sys.stderr)
        return 2
    state_dir = args.state_dir
    if state_dir is None:
        value = os.environ.get("LANTERN_HERD_STATE_DIR", "")
        if not value:
            print("codex-headless: LANTERN_HERD_STATE_DIR is not set", file=sys.stderr)
            return 2
        state_dir = Path(value)
    prompt = args.prompt
    if prompt is None:
        # Windows decodes a pipe with the ANSI code page unless told otherwise.
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8", errors="strict")
        try:
            prompt = sys.stdin.read()
        except UnicodeDecodeError:
            print("codex-headless: the prompt on stdin is not UTF-8", file=sys.stderr)
            return 2
    elif os.name == "posix" and re.search(r"[\udc80-\udcff]", prompt):
        # In an ASCII locale, Python preserves non-ASCII argv bytes as surrogate escapes.
        try:
            prompt = os.fsencode(prompt).decode("utf-8")
        except UnicodeError:
            print("codex-headless: the prompt argument is not UTF-8", file=sys.stderr)
            return 2
    try:
        report = run_job(
            mode=args.mode,
            cwd=cwd,
            state_dir=state_dir,
            job=args.job,
            model_phrase=model_phrase,
            prompt=prompt,
        )
    except (OSError, RuntimeError) as error:
        print(f"codex-headless: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
