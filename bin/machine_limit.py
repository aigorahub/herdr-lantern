"""Share agent starts, heavy command slots and one CPU sample across this user's workspaces."""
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
from field_status import herdr_list, read_json, write_json
from lantern_session import process_state
from win_cmd import windows_command


def account_home() -> Path:
    if os.name == "nt":
        return Path(runtime.windows_profile())
    import pwd
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def settings_path() -> Path:
    return account_home() / ".config/herdr/plugins/config/aigora.lantern/limits.json"


def configured_limits() -> bytes:
    with suppress(OSError):
        return settings_path().read_bytes()
    return b""


def queue_path() -> Path:
    return account_home() / ".local/state/herdr/plugins/aigora.lantern/limit/queue.json"


def settings() -> dict:
    path = settings_path()
    try:
        data = read_json(path, None)
    except ValueError as exc:
        raise ValueError(f"Invalid JSON in {path}") from exc
    if data is None:
        return {}
    cpu = data.get("cpu_percent")
    counts = [data[k] for k in ("slots", "agents") if k in data]
    if not counts or any(type(n) is not int or n < 1 for n in counts) or type(cpu) is not int or not 1 <= cpu <= 100:
        raise ValueError(f"{path} needs whole numbers: slots, agents or both (1 or more) and cpu_percent (1 to 100)")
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


def live(entry: dict) -> bool:
    pid, expected = entry["pid"], entry["start"]
    if process_state(pid) == "exited":
        return False
    try:
        if sys.platform.startswith("linux"):
            stat = runtime._linux_stat_tail(pid)
            if stat[0] == b"Z":
                return False
            start = stat[19].decode("ascii")
        elif sys.platform == "darwin":
            start = runtime._darwin_start_marker(runtime.darwin_process_info(pid))
        else:
            start = runtime.process_start(pid)
    except (OSError, IndexError) as exc:
        return getattr(exc, "errno", None) != errno.ESRCH
    return not start or not expected or expected == start


def working_agents(binary: str) -> set[str]:
    import desktop

    working = set()
    binaries = {binary} if binary else set()
    # Connecting to a missing core would start it for legacy-only users.
    home = account_home()
    if not binary or ((desktop.state_path(home) / "home.json").exists() and shutil.which(desktop.HC)):
        terminals = desktop.core_calls([("terminal.list", {})], env=dict(os.environ, HOME=str(home)))[0]["terminals"]
        if not isinstance(terminals, list):
            raise ValueError("Invalid terminal list")
        for terminal in terminals:
            if terminal["state"] != "live" or terminal.get("machine"):
                continue
            status = terminal.get("status") or {}
            if bridge := desktop.bridge(terminal):
                binaries.add(os.path.realpath(bridge[0]))
            elif status.get("app") and status.get("state") == "working":
                working.add(desktop.inventory_id(terminal, "address"))
    if not binary:
        working.discard(os.getenv("HC_TERMINAL_ID"))
    for server in binaries:
        for row in herdr_list(server, "agent", 5):
            status = row["agent_status"]
            if not isinstance(status, str) or not status:
                raise ValueError("Invalid agent status")
            if status == "working":
                key = row.get("pane_id") or row["terminal_id"]
                if not isinstance(key, str) or not key:
                    raise ValueError("Invalid agent identity")
                working.add(key)
    return working


def admit(queue: dict, entry: dict, limits: dict, line="waiting", observed=None) -> str:
    waiting = queue[line]
    if entry not in waiting:
        waiting.append(entry)
    cpu, level = cpu_percent(queue), limits["cpu_percent"]
    if line == "starts":
        if waiting[0] != entry:
            return f"in line ({waiting.index(entry)} ahead)"
    else:
        busy = len({item["id"] for item in queue["running"]})
        if waiting[0] != entry or busy >= limits["slots"]:
            return f"a turn ({busy} of {limits['slots']} slots busy, {waiting.index(entry)} ahead)"
    if cpu is None:
        return "a CPU reading"
    if cpu >= level:
        if line == "starts":
            return f"CPU {cpu:.0f}%, must be below {level}%"
        return f"CPU use to fall below {level}% (now {cpu:.0f}%)"
    if line == "starts":
        if observed is None:
            return "can't count working agents"
        busy = len(observed.union(item["key"] for item in queue["held"]))
        if busy >= limits["agents"]:
            return f"{busy} of {limits['agents']} working or starting"
        queue["held"].append({"key": entry["key"], "until": time.time() + 60})
    else:
        queue["running"].append(entry)
    waiting.pop(0)
    return ""


def live_queue(path: Path) -> dict:
    try:
        queue = read_json(path, {})
        for key in ("waiting", "running", "starts"):
            queue[key] = [item for item in queue.get(key, []) if live(item)]
        queue["held"] = [item for item in queue.get("held", []) if item["until"] > time.time()]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(
            f"{path} is damaged. If no command started with `lantern-app run` "
            "is still running, delete it and try again."
        ) from exc
    return queue


def start_status() -> str:
    try:
        limits = settings()
        if "agents" in limits and (queue := live_queue(queue_path()))["starts"]:
            first, *rest = queue["starts"]
            behind = f" ({len(rest)} behind)" if rest else ""
            text = f"Agent start waiting: {first['reason']}{behind}."
            if "slots" in limits:
                busy = len({item["id"] for item in queue["running"]})
                text += f" Heavy commands {busy} of {limits['slots']}."
            return text
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return ""


def wait_for_slot(argv: list[str] | str, limits: dict, limit="slots", binary="", pane="") -> subprocess.Popen | None:
    path = queue_path()
    starting = limit == "agents"
    line = "starts" if starting else "waiting"
    entry = {"id": uuid.uuid4().hex, "pid": os.getpid(), "start": runtime.process_start(os.getpid())}
    if starting:
        destination = pane if binary else os.getenv("HC_TERMINAL_ID")
        entry.update(key=destination or entry["id"], reason="checking working agents")
    inherited = None if starting else os.getenv("LANTERN_LIMIT_SLOT")
    held = None
    last = ""
    while True:
        observed = None
        if held is not None:
            with suppress(RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
                observed = held | working_agents(binary)
        with closing(runtime.FileLock(path.with_suffix(".lock"))) as lock:
            while not lock.acquire():
                time.sleep(0.05)
            with suppress(ValueError):  # Keep the last valid limits during an edit.
                limits = settings()
            queue = live_queue(path)
            if limit not in limits:
                # After exec the PID stays live, so it must leave the waiting line first.
                if entry in queue[line]:
                    queue[line].remove(entry)
                    write_json(path, queue)
                return None
            if inherited and any(item["id"] == inherited for item in queue["running"]):
                entry["id"] = inherited
                queue["running"].append(entry)
                reason = ""
            else:
                waiting = queue[line]
                if (starting and held is None and (not waiting or waiting[0] == entry)
                        and (cpu := cpu_percent(queue)) is not None and cpu < limits["cpu_percent"]):
                    if not waiting:
                        waiting.append(entry)
                    write_json(path, queue)
                    # Keep reservations that expire while the inventory is read outside the lock.
                    held = {item["key"] for item in queue["held"]}
                    continue
                reason = admit(queue, entry, limits, line, observed)
                if starting and reason:
                    entry = waiting[waiting.index(entry)]
                    entry["reason"] = reason
            child = None
            if not starting and not reason:
                os.environ["LANTERN_LIMIT_SLOT"] = entry["id"]
                if os.name == "nt":
                    write_json(path, queue)
                    child = subprocess.Popen(argv)
                    entry.update(pid=child.pid, start=runtime.process_start(child.pid))
            write_json(path, queue)
        held = None
        if not reason:
            return child
        kind = "capacity" if reason[0].isdigit() else reason.split(" (")[0]
        if reason.startswith("CPU "):
            kind = "CPU"
        if kind != last:
            prefix = "agent start waiting:" if starting else "waiting for"
            print(f"lantern: {prefix} {reason}", file=sys.stderr, flush=True)
            last = kind
        time.sleep(1)


def run(args: list[str], command="run") -> int:
    limit = "agents" if command == "start" else "slots"
    if command == "start" and len(args) == 4 and args[::2] == ["--herdr", "--pane"]:
        if limit in (limits := settings()):
            wait_for_slot([], limits, limit, os.path.realpath(args[1]), args[3])
        return 0
    if len(args) < 2 or args[0] != "--":
        raise ValueError(f"Usage: lantern-app {command} -- COMMAND [ARG...]")
    argv = args[1:]
    if not (program := shutil.which(argv[0])):
        print(f"lantern-app: command not found: {argv[0]}", file=sys.stderr)
        return 127
    if os.name == "nt":
        argv[0] = program
        argv = windows_command(argv, os.environ.get("COMSPEC", "cmd.exe"))
    child = wait_for_slot(argv, limits, limit) if limit in (limits := settings()) else None
    if os.name == "nt":
        child = child or subprocess.Popen(argv)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        return child.wait()
    for sig in (signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(sig, signal.SIG_DFL)
    os.execvp(argv[0], argv)
