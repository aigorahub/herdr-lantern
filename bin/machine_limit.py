"""Share heavy command slots and one CPU sample across this user's workspaces."""
from __future__ import annotations

import ctypes
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import usage_runtime as runtime
from field_status import read_json, write_json
from lantern_session import process_state
from win_cmd import windows_command


def settings_path() -> Path:
    return Path.home() / ".config/herdr/plugins/config/aigora.lantern/limits.json"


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
    if not isinstance(previous, dict) or any(type(v) not in (int, float) for v in previous.values()):
        previous = {}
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


def live(entry: dict) -> bool:
    pid = entry["pid"]
    if type(pid) is not int or pid <= 0 or not entry.get("id"):
        return False
    if process_state(pid) == "exited":
        return False
    if sys.platform.startswith("linux"):
        try:
            if runtime._linux_stat_tail(pid)[0] == b"Z":
                return False
        except (OSError, IndexError):
            pass
    start = runtime.process_start(pid)
    return not start or not entry["start"] or entry["start"] == start


def admit(queue: dict, entry: dict, limits: dict) -> str:
    waiting, running = queue["waiting"], queue["running"]
    if entry not in waiting:
        waiting.append(entry)
    cpu = cpu_percent(queue)
    slots, level = limits["slots"], limits["cpu_percent"]
    if waiting[0] != entry or len(running) >= slots:
        return f"a turn ({len(running)} of {slots} slots busy, {waiting.index(entry)} ahead)"
    if cpu is None:
        return "a CPU reading"
    if cpu >= level:
        return f"CPU use to fall below {level}% (now {cpu:.0f}%)"
    waiting.pop(0)
    running.append(entry)
    return ""


def wait_for_slot(argv: list[str] | str) -> subprocess.Popen | None:
    folder = Path.home() / ".local/state/herdr/plugins/aigora.lantern/limit"
    path = folder / "queue.json"
    entry = {"id": uuid.uuid4().hex, "pid": os.getpid(), "start": runtime.process_start(os.getpid())}
    inherited = os.getenv("LANTERN_LIMIT_SLOT")
    last = ""
    while True:
        lock = runtime.FileLock(folder / "queue.lock")
        try:
            while not lock.acquire():
                time.sleep(0.05)
            limits = settings()
            try:
                queue = read_json(path, {})
                for key in ("waiting", "running"):
                    queue[key] = [item for item in queue.get(key, []) if live(item)]
            except (OSError, ValueError, KeyError, TypeError, OverflowError):
                queue = {"waiting": [], "running": []}
            if not limits:
                # After exec the PID stays live, so it must leave the waiting line first.
                if entry in queue["waiting"]:
                    queue["waiting"].remove(entry)
                    write_json(path, queue)
                return None
            if any(item["id"] == inherited for item in queue["running"]):
                return None
            child = None
            reason = admit(queue, entry, limits)
            if not reason:
                os.environ["LANTERN_LIMIT_SLOT"] = entry["id"]
                if os.name == "nt":
                    child = subprocess.Popen(argv)
                    entry.update(pid=child.pid, start=runtime.process_start(child.pid))
            write_json(path, queue)
        finally:
            lock.close()
        if not reason:
            return child
        kind = reason.split(" (")[0]
        if kind != last:
            print(f"lantern: waiting for {reason}", file=sys.stderr, flush=True)
            last = kind
        time.sleep(1)


def run(args: list[str]) -> int:
    if len(args) < 2 or args[0] != "--":
        raise ValueError("Usage: lantern-app run -- COMMAND [ARG...]")
    argv = args[1:]
    program = shutil.which(argv[0])
    if not program:
        print(f"lantern-app: command not found: {argv[0]}", file=sys.stderr)
        return 127
    if os.name == "nt":
        argv[0] = program
        argv = windows_command(argv, os.environ.get("COMSPEC", "cmd.exe"))
    child = wait_for_slot(argv) if settings() else None
    if os.name == "nt":
        child = child or subprocess.Popen(argv)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        return child.wait()
    for sig in (signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(sig, signal.SIG_DFL)
    os.execvp(argv[0], argv)
