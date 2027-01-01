"""Share heavy command slots and one CPU sample across this user's workspaces."""
from __future__ import annotations

import ctypes
import errno
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from contextlib import closing, suppress
from pathlib import Path

import usage_runtime as runtime
from field_status import read_json, write_json
from lantern_session import process_state
from win_cmd import windows_command


def account_home() -> Path:
    if os.name == "nt":
        return Path(runtime.windows_profile())
    import pwd
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def settings_path() -> Path:
    return account_home() / ".config/herdr/plugins/config/aigora.lantern/limits.json"


def settings() -> dict:
    path = settings_path()
    try:
        data = read_json(path, None)
    except ValueError as exc:
        raise ValueError(f"Invalid JSON in {path}") from exc
    if data is None:
        return {}
    slots, cpu = data.get("slots"), data.get("cpu_percent")
    if type(slots) is not int or slots < 1 or type(cpu) is not int or not 1 <= cpu <= 100:
        raise ValueError(f"{path} needs whole numbers: slots 1 or more, cpu_percent 1 to 100")
    return data


def counters() -> tuple[int, int]:
    """Return cumulative idle and total CPU ticks."""
    if sys.platform == "darwin":
        lib = ctypes.CDLL(None)
        ticks = (ctypes.c_uint * 4)()
        size = ctypes.c_uint(4)
        host = lib.mach_host_self()
        try:
            if lib.host_statistics(host, 3, ticks, ctypes.byref(size)):  # HOST_CPU_LOAD_INFO
                raise OSError("host_statistics failed")
            return ticks[2], sum(ticks)
        finally:
            lib.mach_port_deallocate(ctypes.c_uint.in_dll(lib, "mach_task_self_"), host)
    if os.name == "nt":
        idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
        if not ctypes.windll.kernel32.GetSystemTimes(*(ctypes.byref(v) for v in (idle, kernel, user))):
            raise ctypes.WinError()
        return idle.value, kernel.value + user.value
    with open("/proc/stat", "rb") as stream:
        ticks = list(map(int, stream.readline().split()[1:9]))  # Guest time is already in user/nice.
    return ticks[3] + ticks[4], sum(ticks)


def cpu_percent(queue: dict) -> float | None:
    now = time.time()
    previous = queue.get("sample", {})
    age = now - previous.get("time", now + 1)
    if 0 <= age < 2:
        return previous.get("percent")
    sample = queue["sample"] = {"time": now}
    try:
        idle, total = counters()
    except (OSError, ValueError, IndexError):
        return None
    sample.update(idle=idle, total=total)
    if 2 <= age <= 10 and "idle" in previous and "total" in previous:
        idle -= previous["idle"]
        total -= previous["total"]
        if sys.platform == "darwin":
            idle %= 2**32
            total %= 2**32
        if total > 0 and 0 <= idle <= total:
            sample["percent"] = 100 * (total - idle) / total
    return sample.get("percent")


def live_process(pid: int, expected: str) -> bool:
    if process_state(pid) == "exited":
        return False
    if sys.platform == "darwin":
        try:
            start = runtime._darwin_start_marker(runtime.darwin_process_info(pid))
        except OSError as exc:
            return exc.errno != errno.ESRCH
    else:
        start = runtime.process_start(pid)
    return not start or not expected or expected == start


def live(entry: dict) -> bool:
    pid = entry["pid"]
    if sys.platform.startswith("linux"):
        try:
            stat = runtime._linux_stat_tail(pid)
            return stat[0] != b"Z" and (not entry["start"] or stat[19].decode("ascii") == entry["start"])
        except (OSError, IndexError):
            return process_state(pid) != "exited"
    return live_process(pid, entry["start"])


def admit(queue: dict, entry: dict, limits: dict) -> str:
    waiting, running = queue["waiting"], queue["running"]
    if entry not in waiting:
        waiting.append(entry)
    cpu, busy = cpu_percent(queue), len({item["id"] for item in running})
    slots, level = limits["slots"], limits["cpu_percent"]
    if waiting[0] != entry or busy >= slots:
        return f"a turn ({busy} of {slots} slots busy, {waiting.index(entry)} ahead)"
    if cpu is None:
        return "a CPU reading"
    if cpu >= level:
        return f"CPU use to fall below {level}% (now {cpu:.0f}%)"
    waiting.pop(0)
    running.append(entry)
    return ""


def live_queue(path: Path) -> dict:
    try:
        queue = read_json(path, {})
        for key in ("waiting", "running"):
            queue[key] = [item for item in queue.get(key, []) if live(item)]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(
            f"{path} is damaged. If no command started with `lantern-app run` "
            "is still running, delete it and try again."
        ) from exc
    return queue


def wait_for_slot(argv: list[str] | str, limits: dict) -> subprocess.Popen | None:
    path = account_home() / ".local/state/herdr/plugins/aigora.lantern/limit/queue.json"
    entry = {"id": uuid.uuid4().hex, "pid": os.getpid(), "start": runtime.process_start(os.getpid())}
    inherited = os.getenv("LANTERN_LIMIT_SLOT")
    last = ""
    while True:
        with closing(runtime.FileLock(path.with_suffix(".lock"))) as lock:
            while not lock.acquire():
                time.sleep(0.05)
            with suppress(ValueError):  # Keep the last valid limits during an edit.
                limits = settings()
            queue = live_queue(path)
            if not limits:
                # After exec the PID stays live, so it must leave the waiting line first.
                if entry in queue["waiting"]:
                    queue["waiting"].remove(entry)
                    write_json(path, queue)
                return None
            if any(item["id"] == inherited for item in queue["running"]):
                entry["id"] = inherited
                queue["running"].append(entry)
                write_json(path, queue)
                return None
            child = None
            reason = admit(queue, entry, limits)
            if not reason:
                os.environ["LANTERN_LIMIT_SLOT"] = entry["id"]
                if os.name == "nt":
                    write_json(path, queue)
                    child = subprocess.Popen(argv)
                    entry.update(pid=child.pid, start=runtime.process_start(child.pid))
            write_json(path, queue)
        if not reason:
            return child
        if (kind := reason.split(" (")[0]) != last:
            print(f"lantern: waiting for {reason}", file=sys.stderr, flush=True)
            last = kind
        time.sleep(1)


def run(args: list[str]) -> int:
    if len(args) < 2 or args[0] != "--":
        raise ValueError("Usage: lantern-app run -- COMMAND [ARG...]")
    argv = args[1:]
    if not (program := shutil.which(argv[0])):
        print(f"lantern-app: command not found: {argv[0]}", file=sys.stderr)
        return 127
    if os.name == "nt":
        argv[0] = program
        argv = windows_command(argv, os.environ.get("COMSPEC", "cmd.exe"))
    child = wait_for_slot(argv, limits) if (limits := settings()) else None
    if os.name == "nt":
        child = child or subprocess.Popen(argv)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        return child.wait()
    for sig in (signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(sig, signal.SIG_DFL)
    os.execvp(argv[0], argv)
