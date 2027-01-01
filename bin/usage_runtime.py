"""Private state, kernel locks, and bounded read operations for Lantern views."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import signal
import ssl
import subprocess
import sys
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

import field_status as field
from win_cmd import windows_command


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


SYSTEM_CA_FILES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")


def tls_context() -> ssl.SSLContext:
    """Verify HTTPS when this Python ships without CA certificates, as Homebrew Python can."""
    context = ssl.create_default_context()
    if context.cert_store_stats()["x509_ca"] or os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return context
    for cafile in SYSTEM_CA_FILES:
        if os.path.isfile(cafile):
            return ssl.create_default_context(cafile=cafile)
    try:
        import certifi
    except ImportError:
        return context
    return ssl.create_default_context(cafile=certifi.where())


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise RuntimeError("Private state directory is a symlink")
    if os.name != "nt":
        path.chmod(0o700)
    return path


class FileLock:
    """Hold one descriptor. Never delete the file or steal a live lock."""
    def __init__(self, path: Path):
        private_dir(path.parent)
        if path.is_symlink():
            raise RuntimeError("Lock file is a symlink")
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        if os.name != "nt":
            os.fchmod(self.fd, 0o600)
        self.held = False
        # Windows locks a byte range, including the first byte of this file.
        if os.fstat(self.fd).st_size == 0:
            os.write(self.fd, b"\0")

    def acquire(self) -> bool:
        if self.held:
            return True
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(self.fd, 0, os.SEEK_SET)
                msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        self.held = True
        return True

    def close(self) -> None:
        if self.fd < 0:
            return
        if self.held:
            if os.name == "nt":
                import msvcrt
                os.lseek(self.fd, 0, os.SEEK_SET)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)
        self.fd = -1
        self.held = False


def core_identity(identity: object, started: object) -> dict:
    if not isinstance(identity, str) or not identity or not isinstance(started, str) or not started:
        raise RuntimeError("Herdr core identity unavailable")
    return {"key": digest(["herdr-core", identity]), "lifetime": digest([identity, started])}


def server_identity(binary: str, timeout: float) -> dict:
    import desktop
    if desktop.reads(binary):
        return desktop.server_identity(timeout)
    try:
        proc = subprocess.run(field.herdr_command(binary, ["status", "--json"]),
                              env=field.herdr_environment(binary), capture_output=True,
                              text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        # A busy machine can delay Herdr past the timeout. Report it like any
        # other failed status so the watcher shows it and tries again. The
        # timeout's command and output stay out of the message.
        raise RuntimeError("Herdr server status timed out") from None
    if proc.returncode:
        raise RuntimeError("Herdr server status unavailable")
    return status_identity(json.loads(proc.stdout))


def status_identity(status: dict) -> dict:
    server = status.get("server", {})
    if server.get("running") and server.get("transport") == "herdr-core":
        return core_identity(server.get("id"), server.get("started_at"))
    endpoint = server.get("socket")
    if not server.get("running") or not isinstance(endpoint, str) or not endpoint:
        raise RuntimeError("Herdr server endpoint unavailable")
    lifetime = None
    if os.name != "nt":
        stat = Path(endpoint).stat()
        lifetime = digest([stat.st_dev, stat.st_ino, stat.st_ctime_ns,
                           getattr(stat, "st_birthtime", None)])
        endpoint = str(Path(endpoint).resolve())
    elif server.get("pid") and server.get("started_at"):
        lifetime = digest([server["pid"], server["started_at"]])
    return {"key": digest(endpoint), "lifetime": lifetime}


def shared_dir(server: dict) -> Path:
    base = os.environ.get("XDG_STATE_HOME", "")
    root = Path(base) if base and Path(base).is_absolute() else Path.home() / ".local" / "state"
    return private_dir(root / "herdr" / "plugins" / "aigora.lantern" / "usage" / server["key"])


def darwin_process_info(pid: int) -> bytes:
    # sys/proc_info.h: PROC_PIDTBSDINFO=3, proc_bsdinfo is 136 bytes.
    # Start seconds and microseconds are uint64 fields at offsets 120/128.
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    buffer = ctypes.create_string_buffer(136)
    if lib.proc_pidinfo(pid, 3, 0, buffer, len(buffer)) != len(buffer):
        raise OSError(ctypes.get_errno(), "Process identity unavailable")
    return buffer.raw


def _linux_stat_tail(pid: int) -> list[bytes]:
    # The command name can contain closing parentheses and non-UTF-8 bytes.
    return Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()


def _darwin_start_marker(info: bytes) -> str:
    return f"{int.from_bytes(info[120:128], sys.byteorder)}:{int.from_bytes(info[128:136], sys.byteorder)}"


def process_start(pid: int) -> str:
    """Process creation marker. Used for diagnostics and receipt checks."""
    try:
        if sys.platform.startswith("linux"):
            return _linux_stat_tail(pid)[19].decode("ascii")
        if sys.platform == "darwin":
            return _darwin_start_marker(darwin_process_info(pid))
        if os.name == "nt":
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return ""
            try:
                values = [wintypes.FILETIME() for _ in range(4)]
                if kernel.GetProcessTimes(handle, *(ctypes.byref(v) for v in values)):
                    return str((values[0].dwHighDateTime << 32) | values[0].dwLowDateTime)
            finally:
                kernel.CloseHandle(handle)
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        pass
    return ""


def process_start_ns(marker: str) -> int | None:
    """Convert an observed process start marker to wall-clock nanoseconds."""
    try:
        if sys.platform.startswith("linux"):
            started = int(marker) * 10**9 // os.sysconf("SC_CLK_TCK")
            # Reading realtime first and using the start tick's lower bound
            # avoids accepting writes inside the uncertainty of the conversion.
            now = time.time_ns()
            uptime = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
            if 0 <= started <= uptime:
                return now - uptime + started
        if sys.platform == "darwin":
            seconds, micros = map(int, marker.split(":"))
            return seconds * 10**9 + micros * 1000
        if sys.platform == "win32":
            ticks = int(marker)
            # FILETIME counts 100 ns ticks from 1601. File stat uses Unix time.
            unix_epoch = 116444736000000000
            if unix_epoch <= ticks < 2**64:
                return (ticks - unix_epoch) * 100
    except (AttributeError, OSError, ValueError, ZeroDivisionError):
        pass
    return None


def process_executable(pid: int) -> str:
    """Path of the program a process runs, even after an updater deleted it.

    Callers check that the file still exists before they run it.
    """
    if sys.platform.startswith("linux"):
        target = os.readlink(Path("/proc") / str(pid) / "exe")
        if target.endswith(" (deleted)") and not os.path.exists(target):
            target = target[:-len(" (deleted)")]
        return target
    if sys.platform == "darwin":
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        buffer = ctypes.create_string_buffer(4096)
        if lib.proc_pidpath(pid, buffer, len(buffer)) > 0:
            return buffer.value.decode("utf-8", "strict")
        return darwin_deleted_program(lib, pid)
    if os.name == "nt":
        return windows_program(pid)
    raise RuntimeError("Account unknown")


def darwin_deleted_program(lib: ctypes.CDLL, pid: int) -> str:
    # proc_pidpath fails once the program's file is deleted. The program's own
    # mapping still names it: it is the lowest file-backed memory region.
    # sys/proc_info.h: PROC_PIDREGIONPATHINFO=8, proc_regionwithpathinfo is
    # 1272 bytes. Region address and size are uint64 fields at offsets 80/88,
    # and the mapped file's path starts at offset 248.
    lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    buffer = ctypes.create_string_buffer(1272)
    address = 0
    for _ in range(4096):
        if lib.proc_pidinfo(pid, 8, address, buffer, len(buffer)) != len(buffer):
            break
        path = buffer.raw[248:].split(b"\0", 1)[0]
        if path:
            path = path.decode("utf-8", "strict")
            # A program file that still exists would have come from proc_pidpath.
            if not os.path.exists(path):
                return path
            break
        size = int.from_bytes(buffer.raw[88:96], sys.byteorder)
        if not size:
            break
        address = int.from_bytes(buffer.raw[80:88], sys.byteorder) + size
    raise RuntimeError("Account unknown")


def process_environment(pid: int) -> dict[str, str]:
    """Read privately. Callers retain only allowed selectors, never this block."""
    if not isinstance(pid, int) or pid <= 0:
        raise RuntimeError("Account unknown")
    if sys.platform.startswith("linux"):
        path = Path("/proc") / str(pid) / "environ"
        if path.stat().st_uid != os.geteuid():
            raise RuntimeError("Account unknown")
        with path.open("rb") as stream:
            raw = stream.read(2 * 1024 * 1024 + 1)
    elif sys.platform == "darwin":
        info = darwin_process_info(pid)
        if int.from_bytes(info[20:24], sys.byteorder) != os.geteuid():
            raise RuntimeError("Account unknown")
        libc = ctypes.CDLL(None, use_errno=True)
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
        size = ctypes.c_size_t()
        if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) or not 4 < size.value <= 2 * 1024 * 1024:
            raise RuntimeError("Account unknown")
        buffer = ctypes.create_string_buffer(size.value)
        if libc.sysctl(mib, 3, buffer, ctypes.byref(size), None, 0):
            raise RuntimeError("Account unknown")
        data = buffer.raw[:size.value]
        argc = int.from_bytes(data[:4], sys.byteorder)
        if not 0 < argc < 16384:
            raise RuntimeError("Account unknown")
        offset = data.index(b"\0", 4) + 1  # executable path and padding
        while offset < len(data) and data[offset] == 0:
            offset += 1
        for _ in range(argc):
            offset = data.index(b"\0", offset) + 1
        raw = data[offset:].lstrip(b"\0")
    elif os.name == "nt":
        raw = windows_environment(pid)
    else:
        raise RuntimeError("Account unknown")
    if not raw or len(raw) > 2 * 1024 * 1024:
        raise RuntimeError("Account unknown")
    result = {}
    for entry in raw.split(b"\0"):
        key, sep, value = entry.partition(b"=")
        if sep:
            result[key.decode("utf-8", "strict")] = value.decode("utf-8", "strict")
    if os.name == "nt":
        # Windows names ignore case ("Path"), as os.environ does there. Drive entries such as "=C:=C:\\" have no
        # name. Agents find their home without HOME; see usage_sources.agent_home.
        return {key.upper(): value for key, value in result.items() if key}
    if not result.get("HOME") or not Path(result["HOME"]).is_absolute():
        raise RuntimeError("Account unknown")
    return result


def windows_api() -> tuple:
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    handle, dword = wintypes.HANDLE, wintypes.DWORD
    kernel.OpenProcess.argtypes = [dword, wintypes.BOOL, dword]
    kernel.OpenProcess.restype = handle
    kernel.GetCurrentProcess.restype = handle
    kernel.CloseHandle.argtypes = [handle]
    kernel.QueryFullProcessImageNameW.argtypes = [handle, dword, wintypes.LPWSTR, ctypes.POINTER(dword)]
    kernel.ReadProcessMemory.argtypes = [handle, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                         ctypes.POINTER(ctypes.c_size_t)]
    if hasattr(kernel, "IsWow64Process2"):  # Windows 10 1511 and later
        kernel.IsWow64Process2.argtypes = [handle, ctypes.POINTER(wintypes.USHORT), ctypes.POINTER(wintypes.USHORT)]
    advapi.OpenProcessToken.argtypes = [handle, dword, ctypes.POINTER(handle)]
    advapi.GetTokenInformation.argtypes = [handle, ctypes.c_int, ctypes.c_void_p, dword, ctypes.POINTER(dword)]
    advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi.GetLengthSid.restype = dword
    ntdll.NtQueryInformationProcess.argtypes = [handle, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
                                                ctypes.POINTER(wintypes.ULONG)]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    return kernel, advapi, ntdll


def windows_program(pid: int) -> str:
    from ctypes import wintypes
    kernel = windows_api()[0]
    process = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        raise RuntimeError("Account unknown")
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            raise RuntimeError("Account unknown")
        return buffer.value
    finally:
        kernel.CloseHandle(process)


def windows_profile() -> str:
    """The current user's profile folder, as Windows itself reports it."""
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    shell, ole = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
    shell.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                                           ctypes.POINTER(ctypes.c_void_p)]
    shell.SHGetKnownFolderPath.restype = ctypes.c_long
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    # FOLDERID_Profile {5E6C858F-0E22-4760-9AFE-EA3317B67173}
    profile = GUID(0x5E6C858F, 0x0E22, 0x4760, (ctypes.c_ubyte * 8)(0x9A, 0xFE, 0xEA, 0x33, 0x17, 0xB6, 0x71, 0x73))
    path = ctypes.c_void_p()
    try:
        # The caller frees the buffer whether or not the call succeeds.
        if shell.SHGetKnownFolderPath(ctypes.byref(profile), 0, None, ctypes.byref(path)) or not path.value:
            raise RuntimeError("Account unknown")
        return ctypes.wstring_at(path.value)
    finally:
        ole.CoTaskMemFree(path)


def windows_owner(kernel, advapi, process) -> bytes:
    """The SID of the user a Windows process runs as."""
    from ctypes import wintypes
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(process, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        raise RuntimeError("Account unknown")
    try:
        size = wintypes.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        buffer = ctypes.create_string_buffer(max(size.value, 16))
        if not advapi.GetTokenInformation(token, 1, buffer, len(buffer), ctypes.byref(size)):
            raise RuntimeError("Account unknown")
        # TOKEN_USER starts with a pointer to the SID, which sits later in the same buffer.
        sid = ctypes.c_void_p.from_buffer(buffer).value
        return ctypes.string_at(sid, advapi.GetLengthSid(sid))
    finally:
        kernel.CloseHandle(token)


def windows_environment(pid: int) -> bytes:
    """A same-user process's environment, as NUL-separated UTF-8 like Linux's /proc/<pid>/environ."""
    from ctypes import wintypes
    # The offsets below are the 64-bit layout; a 32-bit reader or target would read other fields.
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise RuntimeError("Account unknown")
    kernel, advapi, ntdll = windows_api()
    process = kernel.OpenProcess(0x0410, False, pid)  # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
    if not process:
        raise RuntimeError("Account unknown")
    try:
        if windows_owner(kernel, advapi, process) != windows_owner(kernel, advapi, kernel.GetCurrentProcess()):
            raise RuntimeError("Account unknown")
        # IsWow64Process says FALSE for a 32-bit program on Windows 10 on Arm; IsWow64Process2 names any 32-bit guest.
        guest, host = wintypes.USHORT(), wintypes.USHORT()
        if (not hasattr(kernel, "IsWow64Process2")
                or not kernel.IsWow64Process2(process, ctypes.byref(guest), ctypes.byref(host)) or guest.value):
            raise RuntimeError("Account unknown")

        def read(address: int, size: int) -> bytes:
            buffer, done = ctypes.create_string_buffer(size), ctypes.c_size_t()
            if (not address or not kernel.ReadProcessMemory(process, address, buffer, size, ctypes.byref(done))
                    or done.value != size):
                raise RuntimeError("Account unknown")
            return buffer.raw

        basic = ctypes.create_string_buffer(48)  # PROCESS_BASIC_INFORMATION; PebBaseAddress at 8
        if ntdll.NtQueryInformationProcess(process, 0, basic, len(basic), None):
            raise RuntimeError("Account unknown")
        peb = int.from_bytes(basic.raw[8:16], "little")
        if not peb:
            raise RuntimeError("Account unknown")
        # PEB.ProcessParameters is at 0x20; there, Environment is at 0x80 and EnvironmentSize at 0x3F0.
        parameters = int.from_bytes(read(peb + 0x20, 8), "little")
        if not parameters:
            raise RuntimeError("Account unknown")
        block = int.from_bytes(read(parameters + 0x80, 8), "little")
        size = int.from_bytes(read(parameters + 0x3F0, 8), "little")
        if not 0 < size <= 4 * 1024 * 1024:
            raise RuntimeError("Account unknown")
        data = read(block, size)
    finally:
        kernel.CloseHandle(process)
    # UTF-16 entries end at an empty one (two NUL units on a unit boundary); the space after it is unused.
    end = data.find(b"\0\0\0\0")
    while end >= 0 and end % 2:
        end = data.find(b"\0\0\0\0", end + 1)
    if end < 0:
        raise RuntimeError("Account unknown")
    return data[:end].decode("utf-16-le", "strict").encode("utf-8", "strict")


def stop_process(proc: subprocess.Popen) -> None:
    """Stop the owned group, including on successful reads with helper children."""
    tracker = getattr(proc, "_usage_tracker", None)
    if tracker:
        tracker[0].set()
        tracker[1].join(timeout=2)
        # PTY helpers can create another process group. Verify each start
        # marker before stopping it so a reused PID never receives a signal.
        with tracker[3]:
            recorded = list(tracker[2].items())
        for pid, marker in recorded:
            if marker and process_start(pid) == marker:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    if os.name == "nt":
        if proc.poll() is None:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                           check=False)
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            proc.kill()
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait(timeout=2)
    if os.name != "nt":
        # The parent can exit before a helper in its owned group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def spawn(argv: list[str], env: dict[str, str], cwd: str | None = None) -> subprocess.Popen:
    lease_fd = None
    if os.name != "nt":
        # A separate lease survives an abrupt watcher exit. It owns and reaps
        # the provider tree when the watcher dies or the deadline expires.
        marker = process_start(os.getpid())
        if not marker:
            raise RuntimeError("Provider parent identity unavailable")
        argv = [sys.executable, str(Path(__file__).with_name("usage_child.py")),
                str(os.getpid()), marker, "100", *argv]
        if env.get("LANTERN_USAGE_LOCK_FD"):
            lease_fd = int(env["LANTERN_USAGE_LOCK_FD"])
            os.fstat(lease_fd)
    else:
        # A pinned Claude can be npm's claude.cmd, which runs through cmd.exe; a path such as C:\R&D needs cmd quoting.
        argv = windows_command(argv, env.get("COMSPEC", "cmd.exe"))
    return spawn_owned(argv, env, lease_fd, cwd)


def spawn_owned(argv: list[str] | str, env: dict[str, str], lease_fd: int | None = None,
                cwd: str | None = None) -> subprocess.Popen:
    options = {"pass_fds": (lease_fd,)} if lease_fd is not None and os.name != "nt" else {}
    proc = subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, bufsize=0, start_new_session=os.name != "nt",
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0, **options)
    attach_tracker(proc)
    return proc


_PROC_PPID_ONLY = 6
_libproc = None
_linux_has_proc_children = None


def _darwin_child_pids(pid: int) -> set[int]:
    global _libproc
    libproc = _libproc
    if libproc is None:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        libproc.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        libproc.proc_listpids.restype = ctypes.c_int
        _libproc = libproc

    def list_pids(buffer, size: int) -> int:
        # libproc reports errors and an empty list with the same return value.
        ctypes.set_errno(0)
        count = libproc.proc_listpids(_PROC_PPID_ONLY, pid, buffer, size)
        errno = ctypes.get_errno()
        if count < 0 or (count == 0 and errno):
            raise OSError(errno, "proc_listpids failed")
        return count

    estimate = list_pids(None, 0)
    if estimate == 0:
        return set()
    entry_size = ctypes.sizeof(ctypes.c_int)
    capacity = estimate // entry_size + 32
    for _ in range(9):
        buffer = (ctypes.c_int * capacity)()
        size = ctypes.sizeof(buffer)
        count = list_pids(buffer, size)
        if count < size:
            return {child for child in buffer[:count // entry_size] if child > 0}
        capacity *= 2
    raise OSError("proc_listpids buffer did not stabilize")


def _native_children(pid: int) -> set[int] | None:
    global _linux_has_proc_children
    if pid <= 0:
        return set()
    if sys.platform == "darwin":
        return _darwin_child_pids(pid)
    if not sys.platform.startswith("linux"):
        return None
    if _linux_has_proc_children is None:
        _linux_has_proc_children = Path(f"/proc/self/task/{os.getpid()}/children").exists()
    if not _linux_has_proc_children:
        return None
    tasks = Path(f"/proc/{pid}/task")
    try:
        tids = os.listdir(tasks)
    except (FileNotFoundError, ProcessLookupError):
        return set()
    children = set()
    for tid in tids:
        try:
            children.update(map(int, (tasks / tid / "children").read_bytes().split()))
        except (FileNotFoundError, ProcessLookupError):
            # A departing thread can move children to a thread already scanned.
            return None
    return children


def _linux_parent_table() -> dict[int, int]:
    parents = {}
    for entry in os.listdir("/proc"):
        if entry.isdecimal():
            pid = int(entry)
            try:
                parents[pid] = int(_linux_stat_tail(pid)[1])
            except (FileNotFoundError, ProcessLookupError, PermissionError, IndexError, ValueError):
                continue
    if not parents:
        raise OSError("Process table unavailable in procfs")
    return parents


def _parent_table() -> dict[int, int]:
    if sys.platform.startswith("linux"):
        try:
            return _linux_parent_table()
        except OSError:
            pass
    output = subprocess.check_output(["/bin/ps", "-axo", "pid=,ppid="], text=True, timeout=1)
    return {int(parts[0]): int(parts[1]) for line in output.splitlines()
            if len(parts := line.split()) == 2}


def _try_native(pid: int) -> set[int] | None:
    try:
        return _native_children(pid)
    except (OSError, ValueError, AttributeError):
        return None


def child_pids(pid: int) -> set[int]:
    if pid <= 0:
        return set()
    children = _try_native(pid)
    if children is not None:
        return children
    return {child for child, parent in _parent_table().items() if parent == pid}


def _process_identity(pid: int) -> tuple[int, str] | None:
    try:
        if sys.platform.startswith("linux"):
            tail = _linux_stat_tail(pid)
            return int(tail[1]), tail[19].decode("ascii")
        if sys.platform == "darwin":
            info = darwin_process_info(pid)
            if int.from_bytes(info[12:16], sys.byteorder) == pid:
                return int.from_bytes(info[16:20], sys.byteorder), _darwin_start_marker(info)
    except (OSError, IndexError, ValueError):
        pass
    return None


def _owned_tree(root: int, root_marker: str, recorded: dict[int, str]) -> dict[int, str]:
    roots = {root: root_marker, **recorded}
    pending = deque(roots.items())
    found = {}
    fallback = None
    while pending:
        node, marker = pending.popleft()
        if fallback is None:
            candidates = _try_native(node)
            if candidates is None:
                fallback = defaultdict(set)
                for child, parent in _parent_table().items():
                    fallback[parent].add(child)
                pending = deque(roots.items())
                found.clear()
                continue
        else:
            candidates = fallback.get(node, ())
        if not marker or process_start(node) != marker:
            continue
        for child in candidates:
            if child in roots or child in found:
                continue
            # A candidate edge can outlive the parent PID's original generation.
            identity = _process_identity(child)
            if identity is None:
                continue
            parent, child_marker = identity
            if parent == node and child_marker:
                found[child] = child_marker
                pending.append((child, child_marker))
    return found


def attach_tracker(proc: subprocess.Popen) -> None:
    if os.name != "nt":
        stopped, children, guard = threading.Event(), {}, threading.Lock()
        root_marker = process_start(proc.pid)

        def track() -> None:
            nonlocal root_marker
            while not stopped.is_set():
                if proc.poll() is not None:
                    break
                try:
                    if not root_marker:
                        root_marker = process_start(proc.pid)
                    with guard:
                        recorded = dict(children)
                    found = _owned_tree(proc.pid, root_marker, recorded)
                    for pid, marker in found.items():
                        if marker and not stopped.is_set():
                            with guard:
                                children[pid] = marker
                except (OSError, ValueError, subprocess.SubprocessError):
                    pass
                if proc.poll() is not None:
                    break
                stopped.wait(0.2)

        thread = threading.Thread(target=track, daemon=True)
        proc._usage_tracker = (stopped, thread, children, guard)
        thread.start()


def capture(argv: list[str], env: dict[str, str], deadline: float,
            cancel: threading.Event | None = None, limit: int = 1024 * 1024,
            cwd: str | None = None) -> tuple[int, bytes]:
    """Bound output during execution, not after communicate has allocated it."""
    proc = spawn(argv, env, cwd)
    output = bytearray()
    overflow = threading.Event()
    done = threading.Event()

    def drain() -> None:
        try:
            while True:
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                if len(output) + len(chunk) > limit:
                    overflow.set()
                    break
                output.extend(chunk)
        except OSError:
            pass
        finally:
            done.set()

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        proc.stdin.close()
        while not (done.is_set() and proc.poll() is not None):
            if overflow.is_set():
                raise RuntimeError("Usage response too large")
            if time.monotonic() >= deadline or (cancel and cancel.is_set()):
                raise RuntimeError("Usage request timed out")
            done.wait(0.05) if not done.is_set() else time.sleep(0.05)
        if overflow.is_set():
            raise RuntimeError("Usage response too large")
        return proc.returncode, bytes(output)
    finally:
        stop_process(proc)
        reader.join(timeout=2)
        proc.stdout.close()
