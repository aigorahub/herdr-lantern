"""Read plan limits from the login profile of an open agent. No model turns."""
from __future__ import annotations

import base64
import errno
import hashlib
import http.client
import json
import math
import os
import platform
import queue
import re
import select
import shlex
import shutil
import socket
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

import field_status as field
import model_catalog
import usage_runtime as runtime

VERSION = "0.74.0"
# Plan Usage notes say what is missing and what to do about it.
CODEXBAR_MISSING = f"CodexBar {VERSION} not found. Ask Lantern to install it"
CODEXBAR_SETTING = f"LANTERN_CODEXBAR_BIN is not CodexBar {VERSION}"
CODEXBAR_WINDOWS = "CodexBar has no Windows build"
CODEXBAR_PLATFORM = "CodexBar has no build for this system"
DEPENDENCY_STATES = (CODEXBAR_MISSING, CODEXBAR_SETTING, CODEXBAR_WINDOWS, CODEXBAR_PLATFORM)
FUGU_KEY_MISSING = "Sakana API key missing"
NEEDS_PYTHON = "Needs Python 3.11 or newer"
RESET_NEEDS_TZDATA = "Reset time needs the tzdata Python package"
NPM_CMD_PATH = "npm's claude.cmd can't run from a path with & ^ % or !; pin claude.exe or move npm"
AUTO_INSTALL_LOCK = threading.Lock()
AUTO_INSTALL_TRIED: set[str] = set()
SUPPORTED = {"codex", "claude", "grok", "agy", "fugu", "teamclaude"}
SELECTORS = {"codex": ["CODEX_HOME"], "claude": ["CLAUDE_CONFIG_DIR"], "grok": ["GROK_HOME"], "agy": []}
OVERRIDES = {
    "codex": ["OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY"],
    "claude": ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
               "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
               "CLAUDE_CODE_USE_FOUNDRY"],
    # API keys do not select the saved Grok subscription login. Read its OAuth
    # quota even when an agent has an API key. Never pass that key to the probe.
    "grok": ["GROK_OAUTH_TOKEN"],
    "agy": ["AGY_HOME", "ANTIGRAVITY_HOME", "GEMINI_CLI_HOME"],
}


class SourceError(RuntimeError):
    def __init__(self, state: str, retry_after: float = 0, provider: str | None = None):
        super().__init__(state)
        self.state = state
        self.retry_after = retry_after
        self.provider = provider


def stat_stamp(info: os.stat_result) -> list:
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def stamp(path: Path) -> list:
    try:
        return stat_stamp(path.stat())
    except FileNotFoundError:
        return []


def current_stamp(scope: dict) -> str:
    values = []
    if scope.get("agy_keychain"):
        try:
            values.append(agy_keychain_stamp(scope["env"]["HOME"]))
        except SourceError:
            values.append(None)
    for value in scope["files"]:
        path = Path(value)
        if scope["provider"] == "claude" and path.name == ".claude.json":
            # Claude writes UI counters here during the usage probe. Only
            # account metadata binds auth. Settings and credentials below
            # still use their complete file identity and change stamp.
            if path.exists():
                with path.open("rb") as stream:
                    raw = stream.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise SourceError("Account unknown")
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise SourceError("Account unknown")
                values.append(runtime.digest(data.get("oauthAccount")))
            else:
                values.append(runtime.digest(None))
        else:
            values.append(stamp(path))
    return runtime.digest(values)


def agy_uses_os_home(home: str) -> bool:
    if platform.system() != "Darwin":
        return False
    import pwd
    try:
        return Path(home).resolve() == Path(pwd.getpwuid(os.geteuid()).pw_dir).resolve()
    except (OSError, KeyError):
        return False


def agy_keychain_stamp(home: str) -> str:
    # macOS Keychain belongs to the OS user, not an arbitrary HOME selector.
    if not agy_uses_os_home(home):
        raise SourceError("Sign in required")
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", "gemini", "-a", "antigravity", "-w"],
            capture_output=True, timeout=3, check=False,
        )
        raw = result.stdout.strip()
        if result.returncode or not raw.startswith(b"go-keyring-base64:"):
            raise ValueError("No supported login")
        data = json.loads(base64.b64decode(raw.split(b":", 1)[1], validate=True))
        if not isinstance(data, dict) or not data.get("token") or not data.get("id_token_email"):
            raise ValueError("No login identity")
        return hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        raise SourceError("Sign in required") from None


def agent_home(provider: str, env: dict[str, str]) -> str:
    """The home folder a Windows agent itself uses."""
    # Codex's Rust lookup asks Windows for the profile folder and ignores USERPROFILE; Node and Go read it first.
    if provider == "codex":
        return runtime.windows_profile()
    return env.get("USERPROFILE") or runtime.windows_profile()


def agent_env(provider: str, env: dict[str, str]) -> dict[str, str]:
    """A real environment as scope_for reads it: on Windows, HOME becomes the home the agent finds itself."""
    return dict(env, HOME=agent_home(provider, env)) if os.name == "nt" else env


def route_hint(provider: str, argv: object) -> str:
    if provider != "codex" or not isinstance(argv, list):
        return provider
    profile = ""
    for index, value in enumerate(argv):
        if value in ("-p", "--profile") and index + 1 < len(argv):
            profile = str(argv[index + 1])
        elif str(value).startswith("--profile="):
            profile = str(value).split("=", 1)[1]
    if profile == "fugu" or profile.startswith("fugu-") or (argv and "codex-fugu" in Path(str(argv[0])).name):
        return "fugu"
    return provider


def scope_for(provider: str, process: dict, env: dict[str, str], pool: dict | None = None) -> dict:
    hint = route_hint(provider, process.get("argv"))
    try:
        return _scope_for(provider, process, env, pool)
    except SourceError as exc:
        if hint == "fugu":
            exc.provider = "fugu"
        raise
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise SourceError("Account unknown", provider=hint) from None


def codex_profile_path(root: Path, name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise SourceError("Account unknown")
    return root / f"{name}.config.toml"


def merge_toml_tables(base: dict, override: dict) -> dict:
    merged = dict(base)
    pending = [(merged, override)]
    while pending:
        table, layer = pending.pop()
        for key, value in layer.items():
            previous = table.get(key)
            if isinstance(previous, dict) and isinstance(value, dict):
                child = dict(previous)
                table[key] = child
                pending.append((child, value))
            else:
                table[key] = value
    return merged


def read_codex_toml(path: Path, loads) -> dict:
    text = path.read_text(encoding="utf-8")
    try:
        return loads(text)
    except RecursionError:
        # Some Python releases limit dotted key depth even in a flat table
        # header. Only fold bare provider paths, never values or string data.
        if '"""' in text or "'" * 3 in text:
            raise
        lines = text.split("\n")
        paths = []
        for index, line in enumerate(lines):
            match = re.fullmatch(
                r"[ \t]*\[((?:profiles\.[\w-]+\.)?model_providers\.[\w-]+)\.([\w.-]+)\][ \t]*(?:#.*)?",
                line, re.ASCII)
            if not match:
                continue
            try:
                loads(line)
            except RecursionError:
                parent, suffix = match.groups()
                parts = suffix.split(".")
                if not all(parts):
                    raise ValueError("Invalid provider table") from None
                paths.append((parent, suffix, parts))
                lines[index] = f"[{parent}.'{suffix}']"
        if not paths:
            raise
    data = loads("\n".join(lines))
    for parent, suffix, parts in sorted(paths, key=lambda item: len(item[2])):
        table = data
        for key in parent.split("."):
            if not isinstance(table, dict):
                raise ValueError("Ambiguous provider table")
            table = table[key]
        if not isinstance(table, dict):
            raise ValueError("Ambiguous provider table")
        value = table.pop(suffix)
        for part in parts[:-1]:
            table = table.setdefault(part, {})
            if not isinstance(table, dict):
                raise ValueError("Conflicting provider setting")
        if parts[-1] in table:
            raise ValueError("Duplicate provider table")
        table[parts[-1]] = value
    return data


def codex_settings(root: Path, profile: list[str], optional: bool = False, *, for_pool: bool = False) -> tuple | None:
    config = root / "config.toml"
    modern = codex_profile_path(root, profile[0]) if profile else None
    files = [root / "auth.json", config]
    if not config.exists() and not (modern and modern.is_file()):
        if optional:
            return None
        if profile:
            raise SourceError("Limits unavailable" if profile == ["fugu"] else "Account unknown")
        return {}, {}, {}, files
    try:
        import tomllib
    except ImportError:
        # Codex settings are TOML, which Python reads from 3.11 on. Without
        # them a configured Fugu profile is only known from its own file.
        if optional and not (modern and modern.is_file()):
            return None
        raise SourceError(NEEDS_PYTHON) from None
    try:
        data = read_codex_toml(config, tomllib.loads) if config.exists() else {}
    except (ValueError, RecursionError):
        if optional and not (root / "fugu.config.toml").exists():
            return None
        raise
    selected = data
    extra = {}
    if modern is not None:
        profiles = data.get("profiles") or {}
        if optional and not modern.is_file() and (not isinstance(profiles, dict)
                                                  or not isinstance(profiles.get(profile[0]), dict)):
            return None
        if not isinstance(profiles, dict):
            raise SourceError("Account unknown")
        # Creating an override also changes the account selected by a legacy profile.
        files.append(modern)
        if modern.is_file():
            profile_data = read_codex_toml(modern, tomllib.loads)
        elif isinstance(profiles.get(profile[0]), dict):
            profile_data = profiles[profile[0]]
        elif optional:
            return None
        else:
            raise SourceError("Limits unavailable" if profile == ["fugu"] else "Account unknown")
        selected = dict(data, **profile_data)
        extra = profile_data.get("model_providers") or {}
        if not isinstance(extra, dict):
            raise SourceError("Account unknown")
    providers = data.get("model_providers") or {}
    if not isinstance(providers, dict):
        raise SourceError("Account unknown")
    providers = merge_toml_tables(providers, extra) if for_pool else dict(providers, **extra)
    return data, selected, providers, files


def stored_fugu_key(path: Path, key_name: str) -> str:
    """Read one key from the installer's private dotenv store. Never source it."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return ""
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or path.is_symlink() or info.st_size > 65536
                or os.name != "nt" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)):
            raise SourceError("Account unknown", provider="fugu")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise SourceError("Account unknown", provider="fugu")
        credential = ""
        for line in raw.decode("utf-8").splitlines():
            match = re.fullmatch(r"\s*(?:export\s+)?" + re.escape(key_name) + r"\s*=\s*(.*)", line)
            if match:
                values = shlex.split(match[1], comments=True)
                if len(values) > 1:
                    raise SourceError("Account unknown", provider="fugu")
                credential = values[0] if values else ""
        return credential
    finally:
        os.close(fd)


def configured_fugu_scope(env: dict[str, str]) -> dict | None:
    """Keep the local Fugu plan visible when short review commands have exited."""
    home = env.get("HOME") or (env.get("USERPROFILE", "") if os.name == "nt" else "")
    root_value = env.get("CODEX_HOME", str(Path(home) / ".codex"))
    if not home or not Path(home).is_absolute() or not root_value or not Path(root_value).is_absolute():
        return None
    root = Path(root_value)
    try:
        before = {path: stamp(path) for path in (root / "auth.json", root / "config.toml",
                                                root / "fugu.config.toml", root / ".env")}
        settings = codex_settings(root, ["fugu"], optional=True)
        if settings is None:
            return None
        _, selected, providers, files = settings
        provider = providers.get(selected.get("model_provider", "openai")) or {}
        if not isinstance(provider, dict) or provider.get("base_url", "").rstrip("/") != "https://api.sakana.ai/v1":
            raise SourceError("Limits unavailable", provider="fugu")
        key_name = provider.get("env_key")
        if not isinstance(key_name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key_name):
            raise SourceError("Account unknown", provider="fugu")
        credentials = {key_name: env.get(key_name, "")}
        if not credentials[key_name]:
            store = root / ".env"
            credentials[key_name] = stored_fugu_key(store, key_name)
            files.append(store)
        scope = fugu_scope({"HOME": home, "CODEX_HOME": str(root)}, credentials, root, files, provider)
        if scope["stamp"] != runtime.digest([before[path] for path in files]):
            raise SourceError("Account unknown", provider="fugu")
        return scope
    except SourceError as exc:
        exc.provider = "fugu"
        raise
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, ImportError):
        raise SourceError("Account unknown", provider="fugu") from None


def teamclaude_origin(url: str, paths: tuple[str, ...]) -> str:
    if "?" in url or "#" in url or any(not 33 <= ord(char) <= 126 for char in url):
        raise ValueError("Invalid TeamClaude URL")
    parsed = urllib.parse.urlsplit(url)
    if (not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[A-Fa-f0-9:.]+\])(?::[0-9]+)?", parsed.netloc)
            or parsed.path not in paths
            or parsed.scheme != "https" and not (
                parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "::1", "localhost"))):
        raise ValueError("Invalid TeamClaude URL")
    # urllib decodes the request authority. Build it only from validated parts.
    port = parsed.port
    host = parsed.hostname
    authority = f"[{host}]" if ":" in host else host
    default_port = 443 if parsed.scheme == "https" else 80
    if port is not None and port != default_port:
        authority += f":{port}"
    return f"{parsed.scheme}://{authority}"


def configured_teamclaude_scope(env: dict[str, str]) -> dict | None:
    """Read only the explicitly selected proxy; never infer it from a model URL."""
    url = env.get("LANTERN_TEAMCLAUDE_URL")
    if not url:
        return None
    try:
        origin = teamclaude_origin(url, ("", "/"))
    except ValueError:
        raise SourceError("Invalid TeamClaude URL") from None
    credential = env.get("LANTERN_TEAMCLAUDE_API_KEY")
    if not credential:
        raise SourceError("TeamClaude API key missing")
    if any(ord(char) < 32 or ord(char) > 126 for char in credential):
        raise SourceError("Invalid TeamClaude API key")
    scope = {"provider": "teamclaude", "env": {}, "files": [],
             "origin": origin, "url": origin + "/teamclaude/quota", "api_key": credential}
    scope["stamp"] = current_stamp(scope)
    scope["key"] = runtime.digest(["teamclaude-pool-v2", scope["url"], credential])
    return scope


def configured_teamclaude_codex_scope(configured: dict) -> dict:
    scope = dict(configured, kind="codex", row="teamclaude_codex", url=configured["url"].removesuffix("/quota") + "/status")
    scope["key"] = runtime.digest(["teamclaude-codex-pool-v2", scope["url"], scope["api_key"]])
    return scope


def teamclaude_windows(contributions: dict) -> list:
    windows = []
    for period, label, minutes in (("session", "Session", 300), ("week", "Weekly", 10080)):
        values = contributions[period]
        if not values:
            continue
        resets = [epoch(number(reset) / 1000) for _, _, reset in values if number(reset) is not None]
        resets = [reset for reset in resets if reset is not None]
        # Normalize first so finite weights cannot overflow their total.
        largest = max(weight for _, weight, _ in values)
        weighted = [(used, weight / largest) for used, weight, _ in values]
        total = math.fsum(weight for _, weight in weighted)
        used = math.fsum(value * weight for value, weight in weighted) / total
        windows.append({"id": period, "label": label, "minutes": minutes,
                        "remaining": round(100 * (1 - used), 1),
                        "reset_at": min(resets) if resets else None, "reset_text": ""})
    return windows


def parse_teamclaude_codex(payload: object, scope: dict, observed: float) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("accounts"), list):
        raise SourceError("Limits unavailable")
    contributions = {"session": [], "week": []}
    for account in payload["accounts"]:
        if not isinstance(account, dict) or account.get("type") != "oauth" or account.get("provider") != "codex" or account.get("disabled") is True:
            continue
        quota = account.get("quota") if isinstance(account.get("quota"), dict) else {}
        for key, period in (("unified5h", "session"), ("unified7d", "week")):
            raw = quota.get(key)
            used = number(raw) if isinstance(raw, (int, float)) else None
            if used is not None and used >= 0:
                contributions[period].append((min(1, used), 1, quota.get(key + "Reset")))
    return {"account": scope["key"], "provider": "teamclaude_codex", "windows": teamclaude_windows(contributions),
            "credits": [], "observed_at": observed, "source": "TeamClaude /teamclaude/status"}


def parse_teamclaude(payload: object, scope: dict, observed: float) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("accounts"), list):
        raise SourceError("Limits unavailable")
    contributions = {"session": [], "week": []}
    for account in payload["accounts"]:
        if not isinstance(account, dict) or account.get("type") != "oauth" or account.get("disabled") is True:
            continue
        tier = account.get("tier") if isinstance(account.get("tier"), dict) else {}
        weight = number(tier.get("weight"))
        buckets = account.get("buckets") if isinstance(account.get("buckets"), dict) else {}
        if weight is None or weight <= 0:
            continue
        for key, period in (("fiveHour", "session"), ("weeklyShared", "week")):
            bucket = buckets.get(key)
            if not isinstance(bucket, dict) or str(bucket.get("source", "")).startswith("backend"):
                continue
            used = number(bucket.get("utilization"))
            if used is not None and used >= 0:
                contributions[period].append((min(1, used), weight, bucket.get("resetAt")))
    return {"account": scope["key"], "provider": "teamclaude", "windows": teamclaude_windows(contributions),
            "credits": [], "observed_at": observed, "source": "TeamClaude /teamclaude/quota"}


def native_claude(executable: str) -> bool:
    """Claude's native installer runs claude/versions/<version> through a claude symlink."""
    path = Path(executable)
    return (path.parent.name == "versions" and path.parent.parent.name == "claude"
            and re.fullmatch(r"\d+\.\d+\.\d+", path.name) is not None)


def current_native_claude(home: str, deleted: str) -> str:
    """The version Claude's launcher starts now, for a tab whose version was deleted.

    Claude's updater removes old versions while tabs still run them. Lantern
    runs the tab's Claude to read usage, so it uses the version the launcher
    link in the tab's home points to, and only from the same versions folder.
    """
    try:
        current = (Path(home) / ".local" / "bin" / "claude").resolve(strict=True)
        folder = Path(deleted).parent.resolve(strict=True)
    except (OSError, RuntimeError):
        raise SourceError("Account unknown") from None
    if current.parent != folder or not native_claude(str(current)):
        raise SourceError("Account unknown")
    return str(current)


def codex_options(argv: list, for_pool: bool = False) -> tuple[list[str], str | None]:
    profile, effective_provider = [], None
    for index, value in enumerate(argv):
        if for_pool and value == "--":
            break
        if for_pool and isinstance(value, str):
            if value == "--remote" or value.startswith("--remote="):
                raise SourceError("Account unknown")
            if value.startswith(("-c", "-p")) and value not in ("-c", "-p"):
                raise SourceError("Account unknown")
        if value in ("-p", "--profile"):
            if index + 1 >= len(argv):
                raise SourceError("Account unknown")
            profile = [str(argv[index + 1])]
        elif str(value).startswith("--profile="):
            profile = [str(value).split("=", 1)[1]]
        if value in ("-c", "--config"):
            setting = str(argv[index + 1]) if index + 1 < len(argv) else ""
        elif str(value).startswith("--config="):
            if not for_pool:
                raise SourceError("Account unknown")
            setting = str(value).split("=", 1)[1]
        else:
            continue
        match = re.fullmatch(r"""model_provider\s*=\s*(?:"([\w-]+)"|'([\w-]+)'|([\w-]+))\s*""", setting) if for_pool else None
        if match:
            effective_provider = next(group for group in match.groups() if group is not None)
        elif not re.match(r'^(model|model_reasoning_effort|approval_policy|sandbox_mode|service_tier)\s*=', setting):
            raise SourceError("Account unknown")
    return profile, effective_provider


def codex_config_stamps(path: Path, started_ns: int, links: int = 0) -> list:
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return [[]]
        is_link = stat.S_ISLNK(info.st_mode)
        if not is_link and part != path:
            continue
        if max(info.st_mtime_ns, info.st_ctime_ns) > started_ns:
            raise SourceError("Account unknown")
        entry = stat_stamp(info)
        if not is_link:
            if not stat.S_ISREG(info.st_mode):
                raise SourceError("Account unknown")
            return [entry]
        if links >= 40:
            raise SourceError("Account unknown")
        target = part.parent / os.readlink(part) / path.relative_to(part)
        return [entry, *codex_config_stamps(target, started_ns, links + 1)]


def codex_route_stamp(files: list[str], started_ns: int) -> str:
    return runtime.digest([codex_config_stamps(Path(file), started_ns) for file in files])


def codex_pool_scope(root: Path, argv: list, pool: dict, started_ns: int | None) -> dict | None:
    if started_ns is None:
        return None
    try:
        # A saved thread or app server can keep a provider chosen elsewhere.
        if any(str(arg) in ("resume", "fork", "agents", "app-server", "exec-server", "remote-control",
                            "--ignore-user-config")
               for arg in argv[1:]):
            return None
        profile, effective_provider = codex_options(argv, for_pool=True)
        files = [str(root / "config.toml")]
        if profile:
            files.append(str(codex_profile_path(root, profile[0])))
        seat_route = {"files": files, "started_ns": started_ns, "stamp": codex_route_stamp(files, started_ns)}
        _, selected, providers, _ = codex_settings(root, profile, for_pool=True)
        provider = providers.get(effective_provider or selected.get("model_provider", "openai"))
        base_url = provider.get("base_url") if isinstance(provider, dict) else None
        if isinstance(base_url, str) and teamclaude_origin(base_url, ("/backend-api/codex", "/backend-api/codex/")) == pool["origin"]:
            return dict(configured_teamclaude_codex_scope(pool), seat_route=seat_route)
    except Exception:
        return None
    return None


def _scope_for(provider: str, process: dict, env: dict[str, str], pool: dict | None = None) -> dict:
    home = env.get("HOME", "")
    argv = process.get("argv")
    if not home or not Path(home).is_absolute() or not isinstance(argv, list) or not argv:
        raise SourceError("Account unknown")
    if provider == "codex" and any(str(value).startswith(("--oss", "--local-provider")) for value in argv):
        raise SourceError("Limits unavailable")
    if provider != "codex" and any(env.get(key) for key in OVERRIDES[provider]):
        raise SourceError("Account unknown")
    # Keep only absolute executable search paths. Never use a shell alias.
    path = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if Path(p).is_absolute() and p)
    executable = process.get("executable")
    if (provider == "claude" and executable and Path(executable).is_absolute()
            and native_claude(executable) and not os.path.exists(executable)):
        executable = current_native_claude(home, executable)
    if (not executable or not Path(executable).is_absolute()
            or (provider != "grok" and not os.access(executable, os.X_OK))):
        raise SourceError("Account unknown")
    basename = Path(executable).name.lower()
    # npm puts a claude.cmd launcher on a Windows PATH, where a Mac gets a claude link.
    expected = {"codex": r"codex(?:\.exe)?", "claude": r"claude(?:\.exe|\.cmd)?" if os.name == "nt" else r"claude(?:\.exe)?",
                "grok": r"grok(?:[-.].*)?",
                "agy": r"agy(?:\.exe)?"}
    if not re.fullmatch(expected[provider], basename) and not (provider == "claude" and native_claude(executable)):
        raise SourceError("Account unknown")
    # npm's claude.cmd stores its own folder with an unquoted SET dp0=%~dp0, so cmd cuts a path such as C:\R&D\npm
    # short there and the shim can't find Claude. No quoting from outside reaches that line.
    if basename == "claude.cmd" and any(ch in executable for ch in "&^|<>%!"):
        raise SourceError(NPM_CMD_PATH)
    native = {"HOME": home, "PATH": path}
    for key in ("USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "TMP", "TEMP", "SYSTEMROOT", "WINDIR", "PATHEXT", "PROGRAMDATA",
                "CLAUDE_CODE_GIT_BASH_PATH", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        if env.get(key):
            native[key] = env[key]
    for key in SELECTORS[provider]:
        if key in env:
            if not env[key] or not Path(env[key]).is_absolute():
                raise SourceError("Account unknown")
            native[key] = env[key]
    root = Path(home)
    profile = []
    if provider == "codex":
        root = Path(native.get("CODEX_HOME", str(root / ".codex")))
        if pool:
            pooled = codex_pool_scope(root, argv, pool, process.get("started_ns"))
            if pooled:
                return pooled
        profile, _ = codex_options(argv)
        try:
            data, selected, providers, files = codex_settings(root, profile)
        except (ImportError, ValueError, RecursionError):
            raise SourceError("Account unknown") from None
        provider_config = providers.get(selected.get("model_provider", "openai")) or {}
        if not isinstance(provider_config, dict):
            raise SourceError("Account unknown")
        base_url = provider_config.get("base_url")
        if isinstance(base_url, str) and base_url.rstrip("/") == "https://api.sakana.ai/v1":
            return fugu_scope(native, env, root, files, provider_config)
        if (data.get("model_provider", "openai") != "openai"
                or data.get("chatgpt_base_url")
                or providers.get("openai")):
            raise SourceError("Limits unavailable")
        if profile or any("codex-fugu" in str(value).lower() for value in argv):
            raise SourceError("Limits unavailable" if profile == ["fugu"] else "Account unknown")
        if any(env.get(key) for key in OVERRIDES[provider]):
            raise SourceError("Account unknown")
        native["CODEX_HOME"] = str(root)
    elif provider == "claude":
        root = Path(native.get("CLAUDE_CONFIG_DIR", str(root / ".claude")))
        if any(str(value).startswith(("--settings", "--setting-sources")) for value in argv):
            raise SourceError("Account unknown")
        files = [root / ".credentials.json", root / "settings.json", Path(home) / ".claude.json"]
        # Settings can inject API credentials into the CLI without a process env override.
        for config in (root / "settings.json", Path(process.get("cwd") or home) / ".claude" / "settings.json",
                       Path(process.get("cwd") or home) / ".claude" / "settings.local.json"):
            if config.exists():
                data = json.loads(config.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or not isinstance(data.get("env", {}), dict):
                    raise SourceError("Account unknown")
                if data.get("apiKeyHelper") or any(data.get("env", {}).get(k) for k in OVERRIDES[provider]):
                    raise SourceError("Account unknown")
                files.append(config)
        # An explicit default path changes Claude's macOS keychain namespace.
        # Preserve an absent selector as absent.
    elif provider == "agy":
        root = root / ".gemini" / "antigravity-cli"
        files = [root / "antigravity-oauth-token", root / "settings.json", Path(home) / ".gemini" / "settings.json"]
        keychain = agy_uses_os_home(home)
        if not files[0].is_file() or not files[0].stat().st_size:
            agy_keychain_stamp(home)
    else:
        root = Path(native.get("GROK_HOME", str(root / ".grok")))
        if any(str(value).startswith(("--home", "--profile")) for value in argv):
            raise SourceError("Account unknown")
        files = [root / "auth.json", root / "settings.json"]
        native["GROK_HOME"] = str(root)
    scope = {"provider": provider, "env": native, "executable": str(Path(executable).absolute()),
             "files": [str(path) for path in files]}
    if provider == "agy" and keychain:
        scope["agy_keychain"] = True
    scope["stamp"] = current_stamp(scope)
    # Grok OAuth reads scoped credentials. It never invokes the agent binary.
    # A running old binary can remain valid after its updater removes the file.
    scope["key"] = runtime.digest([provider, str(root.resolve()), profile, scope["stamp"],
                                  native["HOME"], [(key, native.get(key)) for key in SELECTORS[provider]],
                                  executable if provider != "grok" else "oauth"])
    return scope


def fugu_scope(native: dict, env: dict, root: Path, files: list[Path], provider_config: dict) -> dict:
    key_name = provider_config.get("env_key")
    if not isinstance(key_name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key_name):
        raise SourceError("Account unknown", provider="fugu")
    credential = env.get(key_name)
    if not credential:
        raise SourceError(FUGU_KEY_MISSING, provider="fugu")
    scope = {"provider": "fugu", "env": native, "api_key": credential,
             "files": [str(path) for path in files]}
    scope["stamp"] = current_stamp(scope)
    scope["key"] = runtime.digest(["fugu", str(root.resolve()), scope["stamp"], credential])
    return scope


def parse_fugu(payload: object, credential: str, observed: float) -> dict:
    if not isinstance(payload, dict):
        raise SourceError("Limits unavailable")
    windows = []
    for key, label, minutes in (("window_usage", "Session", number(payload.get("window_seconds"))),
                               ("weekly_usage", "Weekly", 10080 * 60)):
        raw = payload.get(key)
        if not isinstance(raw, dict):
            continue
        parsed = window({"usedPercent": raw.get("usage_percent"),
                         "windowMinutes": minutes / 60 if minutes else None,
                         "resetsAt": raw.get("reset_at")}, label, key)
        if parsed:
            parsed["remaining"] = round(parsed["remaining"], 1)
            windows.append(parsed)
    if not windows:
        raise SourceError("Limits unavailable")
    return {"account": runtime.digest(["fugu", credential]), "provider": "fugu", "windows": windows,
            "credits": [], "observed_at": observed, "source": "Sakana /v1/usage"}


# Absolute cap for one Fugu read. urllib's timeout is inactivity, so a trickle
# would otherwise run until the body ended. A stopped read is aborted sooner.
# Setup waits this long for the old watcher to exit.
FUGU_READ_TIMEOUT = 10
# A blocked release read uses this unless the usage read's deadline is sooner.
RELEASE_SOCKET_TIMEOUT = 30
# How often a handshake or name lookup checks the deadline and a stop.
# The connecting socket stays open across checks.
_CONNECT_SLICE = 0.2
# Non-blocking connect reports these until the handshake finishes.
_IN_PROGRESS = {errno.EINPROGRESS, errno.EALREADY, errno.EWOULDBLOCK, errno.EAGAIN}


class _SocketDeadline:
    """Abort a download when its deadline passes or the watcher stops.

    urllib's timeout resets on every received byte, and one response read can
    receive several times. Closing urllib's own socket does not cancel the
    duplicate the response body reads. Shutting down a duplicate we keep
    aborts every read on that connection.
    """

    def __init__(self, deadline: float | None, cancel: threading.Event | None):
        self.deadline = deadline
        self.cancel = cancel
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._socks: list[socket.socket] = []
        self._thread: threading.Thread | None = None

    def arm(self, sock: socket.socket) -> None:
        if self.deadline is None and self.cancel is None:
            return
        try:
            held = sock.dup()
        except OSError:
            return
        with self._lock:
            if self._stop.is_set():
                held.close()
                return
            self._socks.append(held)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="usage-socket-deadline", daemon=True)
                self._thread.start()
        if self._due():
            self._shutdown()

    def _due(self) -> bool:
        if self._stop.is_set():
            return False
        if self.cancel is not None and self.cancel.is_set():
            return True
        return self.deadline is not None and time.monotonic() >= self.deadline

    def _shutdown(self) -> None:
        with self._lock:
            socks = list(self._socks)
        for held in socks:
            try:
                held.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._due():
                self._shutdown()
                return
            wait = 0.05
            if self.deadline is not None:
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    if not self._stop.is_set():
                        self._shutdown()
                    return
                wait = min(wait, remaining)
            if self.cancel is not None:
                if self.cancel.wait(wait) and not self._stop.is_set():
                    self._shutdown()
                    return
            elif self._stop.wait(wait):
                return

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(0.2)
        with self._lock:
            socks, self._socks = self._socks, []
        for held in socks:
            try:
                held.close()
            except OSError:
                pass


def _socket_timeout(deadline: float | None) -> float:
    if deadline is None:
        return RELEASE_SOCKET_TIMEOUT
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return min(RELEASE_SOCKET_TIMEOUT, max(0.001, remaining))


def _poll_seconds(guard: _SocketDeadline) -> float:
    """How long the next poll may block. Raises when the read must stop."""
    if guard.cancel is not None and guard.cancel.is_set():
        raise TimeoutError
    if guard.deadline is None:
        return _CONNECT_SLICE
    remaining = guard.deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return min(_CONNECT_SLICE, remaining)


def _lookup(host, port, guard: _SocketDeadline):
    # getaddrinfo blocks before a socket exists, so the socket timeout cannot
    # bound it. Abandon the daemon thread at the deadline; the lookup itself
    # cannot be cancelled, and a stalled lookup keeps its thread until it returns.
    _poll_seconds(guard)
    outcome = []
    done = threading.Event()

    def resolve() -> None:
        try:
            outcome.append(socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM))
        except Exception as exc:
            outcome.append(exc)
        finally:
            done.set()

    threading.Thread(target=resolve, name="usage-dns", daemon=True).start()
    while not done.is_set():
        if done.wait(_poll_seconds(guard)):
            break
    if not done.is_set():
        raise TimeoutError
    found = outcome[0]
    if isinstance(found, Exception):
        raise found
    return found


def _connect_pending(sock: socket.socket, guard: _SocketDeadline) -> None:
    """Wait until this handshake finishes. Leave the socket open across polls."""
    while True:
        try:
            # A failed connect is writable on POSIX and only on the exception set
            # on Windows. A write-only wait spends the deadline and skips the next address.
            writable, exceptional = select.select([], [sock], [sock], _poll_seconds(guard))[1:]
        except InterruptedError:
            continue
        if sock not in writable and sock not in exceptional:
            continue
        err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        if not err:
            return
        if err not in _IN_PROGRESS:
            raise OSError(err, os.strerror(err))


def _finish_connected(sock: socket.socket, guard: _SocketDeadline) -> socket.socket:
    sock.settimeout(_socket_timeout(guard.deadline))
    guard.arm(sock)
    return sock


def _connect_one(af, socktype, proto, sa, source_address, guard: _SocketDeadline):
    sock = socket.socket(af, socktype, proto)
    try:
        sock.setblocking(False)
        if source_address:
            sock.bind(source_address)
        in_progress = False
        try:
            sock.connect(sa)
        except InterruptedError:
            in_progress = True
        except OSError as exc:
            if exc.errno == errno.EISCONN:
                in_progress = False
            elif exc.errno in _IN_PROGRESS:
                in_progress = True
            else:
                raise
        if in_progress:
            _connect_pending(sock, guard)
        return _finish_connected(sock, guard)
    except BaseException:
        sock.close()
        raise


def _connect_bounded(address, timeout, source_address, guard: _SocketDeadline):
    if guard.deadline is None and guard.cancel is None:
        return socket.create_connection(address, timeout, source_address)
    host, port = address
    infos = _lookup(host, port, guard)
    last = None
    for af, socktype, proto, _canon, sa in infos:
        _poll_seconds(guard)
        try:
            return _connect_one(af, socktype, proto, sa, source_address, guard)
        except TimeoutError:
            raise
        except OSError as exc:
            last = exc
    if last is not None:
        raise last
    raise OSError("getaddrinfo returns an empty list")


def _prepare_connect(conn, guard: _SocketDeadline) -> None:
    if guard.deadline is None and guard.cancel is None:
        return

    def create(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
        return _connect_bounded(address, timeout, source_address, guard)

    conn._create_connection = create


class _GuardedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, guard: _SocketDeadline | None = None, **kwargs):
        self._guard = guard
        super().__init__(*args, **kwargs)

    def connect(self):
        if self._guard is not None:
            _prepare_connect(self, self._guard)
        super().connect()


class _GuardedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, guard: _SocketDeadline | None = None, **kwargs):
        self._guard = guard
        super().__init__(*args, **kwargs)

    def connect(self):
        if self._guard is not None:
            _prepare_connect(self, self._guard)
        super().connect()


class _GuardedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, guard: _SocketDeadline):
        super().__init__()
        self._guard = guard

    def http_open(self, req):
        return self.do_open(_GuardedHTTPConnection, req, guard=self._guard)


class _GuardedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, guard: _SocketDeadline, context):
        super().__init__(context=context)
        self._guard = guard

    def https_open(self, req):
        return self.do_open(_GuardedHTTPSConnection, req, context=self._context, guard=self._guard)


def _bounded_opener(guard: _SocketDeadline, extra=()):
    return urllib.request.build_opener(*extra, _GuardedHTTPHandler(guard),
                                       _GuardedHTTPSHandler(guard, runtime.tls_context()))


def _raise_download(deadline: float | None, cancel: threading.Event | None, exc: BaseException) -> None:
    if cancel is not None and cancel.is_set():
        raise RuntimeError("CodexBar install was stopped") from None
    reason = getattr(exc, "reason", exc)
    timed_out = isinstance(reason, (TimeoutError, socket.timeout))
    if deadline is not None and (time.monotonic() >= deadline or timed_out):
        raise RuntimeError("CodexBar install timed out") from None
    raise exc


_DOWNLOAD_ERRORS = (OSError, urllib.error.URLError, http.client.HTTPException, TimeoutError)


def fugu_read(scope: dict, deadline: float, cancel: threading.Event) -> dict:
    payload = quota_read("https://api.sakana.ai/v1/usage",
                         {"Authorization": "Bearer " + scope["api_key"]}, deadline, cancel)
    return parse_fugu(payload, scope["api_key"], time.time())


def teamclaude_read(scope: dict, deadline: float, cancel: threading.Event) -> dict:
    payload = quota_read(scope["url"], {"x-api-key": scope["api_key"]}, deadline, cancel)
    return (parse_teamclaude_codex if scope.get("kind") == "codex" else parse_teamclaude)(payload, scope, time.time())


def quota_read(url: str, headers: dict, deadline: float, cancel: threading.Event) -> object:
    if cancel.is_set() or time.monotonic() >= deadline:
        raise SourceError("Last update failed")
    bound = min(deadline, time.monotonic() + FUGU_READ_TIMEOUT)
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    guard = _SocketDeadline(bound, cancel)
    opener = _bounded_opener(guard, (urllib.request.ProxyHandler({}), NoRedirect()))
    request = urllib.request.Request(url, headers=dict(headers, Accept="application/json"))
    try:
        try:
            response = opener.open(request, timeout=_socket_timeout(bound))
        except urllib.error.HTTPError as exc:
            exc.close()
            raise SourceError("Sign in required" if exc.code in (401, 403) else "Last update failed") from None
        except _DOWNLOAD_ERRORS:
            raise SourceError("Last update failed") from None
        try:
            with response:
                raw = response.read(1024 * 1024 + 1)
        except _DOWNLOAD_ERRORS:
            raise SourceError("Last update failed") from None
        if len(raw) > 1024 * 1024 or cancel.is_set():
            raise SourceError("Last update failed")
        return json.loads(raw)
    finally:
        guard.stop()


def parse_agy(payload: object, scope: dict, observed: float) -> dict:
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        raise SourceError("Last update failed")
    command = payload.get("command") or {}
    if (type(payload.get("num_turns")) is not int or payload["num_turns"] != 0
            or not isinstance(command, dict) or command.get("name") != "usage"):
        raise SourceError("Limits unavailable")
    data = command.get("data") or {}
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        raise SourceError("Limits unavailable")
    windows = []
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            raise SourceError("Limits unavailable")
        if group.get("name") and group["name"] != "Gemini Models":
            continue
        for bucket in group["buckets"]:
            if not isinstance(bucket, dict):
                raise SourceError("Limits unavailable")
            if bucket.get("disabled"):
                continue
            remaining = number(bucket.get("remaining_fraction"))
            minutes = {"weekly": 10080, "5h": 300}.get(bucket.get("window"))
            if remaining is None or not 0 <= remaining <= 1 or minutes is None:
                continue
            windows.append({"id": field.clean(bucket.get("id") or "quota"),
                            "label": "Weekly" if minutes == 10080 else "Session",
                            "remaining": round(remaining * 100, 1), "minutes": minutes,
                            "reset_at": epoch(bucket.get("reset_time"))})
    if not windows:
        raise SourceError("Limits unavailable")
    return {"account": runtime.digest(["agy", "login-profile", scope["env"]["HOME"]]),
            "provider": "agy", "windows": windows, "credits": [], "observed_at": observed,
            "source": "agy /usage"}


def number(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def epoch(value: object) -> float | None:
    result = number(value)
    if result is not None:
        return result if 0 < result < 253402300800 else None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.timestamp() if parsed.tzinfo else None
        except ValueError:
            pass
    return None


def vibepulse_document(kind: str, data: dict) -> dict:
    def require(condition):
        if not condition:
            raise ValueError("Invalid VibePulse export")

    def text(value):
        return isinstance(value, str) and value.isprintable() and value.strip()

    def timestamp(value):
        return type(value) is int and epoch(value) is not None

    def amount(value):
        return type(value) in (int, float) and number(value) is not None and value >= 0

    require(isinstance(data, dict) and type(data["schemaVersion"]) is int and data["schemaVersion"] == 1)
    require(type(data["refreshSeconds"]) is int and data["refreshSeconds"] > 0)
    # Only contract fields may reach the shared snapshot.
    common = {"schemaVersion", "refreshSeconds"}
    if kind == "spend":
        require(data.keys() <= common | {"day", "timeZone", "dayEnd", "currency", "scope",
                                         "includeAutomated", "observedAt", "agents"})
        require(data["currency"] == "USD" and data["scope"] in ("local", "server"))
        require(type(data["includeAutomated"]) is bool and text(data["timeZone"]))
        require(date.fromisoformat(data["day"]).isoformat() == data["day"] and timestamp(data["dayEnd"]))
        require(isinstance(data["agents"], list))
        seen = set()
        newest = None
        for agent in data["agents"]:
            require(isinstance(agent, dict) and text(agent["id"]) and text(agent["label"]) and agent["id"] not in seen)
            require(agent.keys() <= {"id", "label", "cost", "observedAt"})
            seen.add(agent["id"])
            observed, cost = agent["observedAt"], agent["cost"]
            if observed is not None:
                require(timestamp(observed) and observed < data["dayEnd"])
                newest = max(newest or 0, observed)
            require(cost is None or (observed is not None and amount(cost)))
        require(timestamp(data.get("observedAt")) and data["observedAt"] < data["dayEnd"])
        require(newest is None or data["observedAt"] == newest)
        return data

    require(data.keys() <= common | {"readings"} and isinstance(data["readings"], list))
    latest = {}
    for reading in data["readings"]:
        require(isinstance(reading, dict) and text(reading["provider"]) and text(reading["accountKey"]))
        require(reading.keys() <= {"provider", "accountKey", "observedAt", "stale", "windows"})
        require(timestamp(reading["observedAt"]) and type(reading["stale"]) is bool)
        require(isinstance(reading["windows"], list) and reading["windows"])
        for item in reading["windows"]:
            require(isinstance(item, dict) and text(item["name"]))
            require(item.keys() <= {"name", "usedPercent", "windowMinutes", "resetsAt"})
            require(amount(item["usedPercent"]) and item["usedPercent"] <= 100)
            minutes, reset = item["windowMinutes"], item["resetsAt"]
            require(minutes is None or (type(minutes) is int and minutes > 0))
            require(reset is None or timestamp(reset))
        key = reading["provider"], reading["accountKey"]
        if key not in latest or latest[key]["observedAt"] < reading["observedAt"]:
            latest[key] = reading
    return dict(data, readings=list(latest.values()))


VIBEPULSE_INVALID_HELPER = "Helper missing or invalid."


def vibepulse_read(path: str, kind: str, cancel: threading.Event, owner_fd: int | None) -> dict | None:
    try:
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ValueError
        helper = Path(path).resolve(strict=True)
        if helper.name != "vibepulse-export" or not helper.is_file() or not os.access(helper, os.X_OK):
            raise ValueError
    except (OSError, RuntimeError, ValueError, TypeError, OverflowError):
        raise SourceError(VIBEPULSE_INVALID_HELPER) from None

    try:
        env = {key: os.environ[key] for key in ("HOME", "PATH") if key in os.environ}
        if owner_fd is not None:
            env["LANTERN_USAGE_LOCK_FD"] = str(owner_fd)
        code, output = runtime.capture([str(helper), kind, "--json"], env, time.monotonic() + 3, cancel)
        if code == 3 and not output:
            return None
        if code:
            raise ValueError
        return vibepulse_document(kind, json.loads(output))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, OverflowError):
        raise SourceError(f"{kind.capitalize()} unavailable") from None


def window(data: object, label: str, key: str) -> dict | None:
    if not isinstance(data, dict):
        return None
    used = number(data.get("usedPercent"))
    if used is None or not 0 <= used <= 100:
        return None
    minutes = number(data.get("windowMinutes", data.get("windowDurationMins")))
    return {"id": field.clean(key), "label": field.clean(label), "remaining": 100 - used,
            "minutes": minutes, "reset_at": epoch(data.get("resetsAt")),
            "reset_text": field.clean(data.get("resetDescription"), 180)}


def cadence(minutes: object, fallback: str) -> str:
    return {300: "5 hours", 10080: "Weekly", 43200: "Monthly"}.get(number(minutes), fallback)


def parse_reset_credits(summary: object) -> dict | None:
    """Codex's saved usage resets: how many, and when the oldest expires.

    The credit list can be left out or capped, so the oldest expiry is known
    only when every available credit is listed. Never spends a reset.
    """
    if not isinstance(summary, dict):
        return None
    count = summary.get("availableCount")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        return None
    listed = summary.get("credits")
    available = ([credit for credit in listed if isinstance(credit, dict) and credit.get("status") == "available"]
                 if isinstance(listed, list) else [])
    known = len(available) >= count
    raw = [credit.get("expiresAt") for credit in available] if known else []
    dated = [epoch(value) for value in raw if value is not None]
    if None in dated:
        known, dated = False, []
    return {"count": count, "expiry_known": known, "expires_at": min(dated) if dated else None}


def parse_codex(account: dict, limits: dict, observed: float) -> dict:
    identity = limits.get("accountId")
    if account.get("type") != "chatgpt" or not isinstance(identity, str) or not identity.strip():
        raise SourceError("Account unknown")
    pools = dict(limits.get("rateLimitsByLimitId") or {})
    default = limits.get("rateLimits")
    if isinstance(default, dict) and default not in pools.values():
        pools.setdefault(default.get("limitId") or "default", default)
    windows, credits, plan = [], [], account.get("planType")
    for pool_id, pool in pools.items():
        if not isinstance(pool, dict):
            continue
        plan = pool.get("planType") or plan
        for position in ("primary", "secondary"):
            value = pool.get(position)
            if isinstance(value, dict):
                label = f"{pool.get('limitName') or pool_id} {cadence(value.get('windowDurationMins'), position)}"
                parsed = window(value, label, f"{pool_id}:{position}")
                if parsed:
                    windows.append(parsed)
        value = pool.get("credits") or {}
        balance = number(value.get("balance"))
        if value.get("unlimited"):
            credits.append({"label": f"{pool_id} credits", "unlimited": True})
        elif value.get("hasCredits") and balance is not None and balance >= 0:
            credits.append({"label": f"{pool_id} credits", "balance": balance, "unit": "credits"})
    if not windows:
        raise SourceError("Limits unavailable")
    result = {"account": runtime.digest(["codex", identity]), "provider": "codex", "plan": field.clean(plan or "Plan unknown"),
              "windows": windows, "credits": credits, "observed_at": observed, "source": "account/rateLimits/read"}
    resets = parse_reset_credits(limits.get("rateLimitResetCredits"))
    if resets is not None:
        result["resets"] = resets
    return result


def parse_codexbar(payload: object, provider: str, observed: float, auth: dict | None = None) -> dict:
    rows = payload if isinstance(payload, list) else [payload]
    candidates = [row for row in rows if isinstance(row, dict) and row.get("provider") == provider]
    if len(candidates) != 1:
        raise SourceError("Limits unavailable")
    row = candidates[0]
    if row.get("error"):
        error = row["error"] if isinstance(row["error"], dict) else {}
        message = str(error.get("message", "")).lower()
        retry = number(error.get("retryAfterSeconds")) or 0
        raise SourceError("Sign in required" if any(x in message for x in ("credentials not found", "sign in", "not authenticated", "expired", "not logged in")) else "Last update failed", max(0, retry))
    allowed = {"claude": {"claude"}, "grok": {"grok-web", "grok-cli-proxy"},
               "antigravity": {"cli"}}
    if row.get("source") not in allowed.get(provider, set()):
        raise SourceError("Limits unavailable")
    usage = row.get("usage") or {}
    if not isinstance(usage, dict):
        raise SourceError("Limits unavailable")
    identity = usage.get("identity") or {}
    if not isinstance(identity, dict):
        raise SourceError("Account unknown")
    email = identity.get("accountEmail") or usage.get("accountEmail")
    if not isinstance(email, str) or not email.strip():
        raise SourceError("Account unknown")
    organization = identity.get("accountOrganization") or usage.get("accountOrganization") or ""
    plan = identity.get("loginMethod") or usage.get("loginMethod") or "Plan unknown"
    if provider == "claude":
        if not auth or not auth.get("loggedIn") or auth.get("email", "").lower() != email.lower():
            raise SourceError("Account unknown")
        organization, plan = auth.get("orgId") or "", auth.get("subscriptionType") or plan
    labels = row.get("rateWindowLabels") or {}
    if not isinstance(labels, dict):
        raise SourceError("Limits unavailable")
    windows = []
    extras = usage.get("extraRateWindows") or []
    if not isinstance(extras, list) or any(not isinstance(extra, dict) for extra in extras):
        raise SourceError("Limits unavailable")
    # Antigravity's primary fields duplicate its complete grouped windows.
    if provider != "antigravity" or not extras:
        for position in ("primary", "secondary", "tertiary"):
            value = usage.get(position)
            if isinstance(value, dict):
                label = labels.get(position) or cadence(value.get("windowMinutes"), position)
                parsed = window(value, label, position)
                if parsed:
                    if provider == "claude":
                        parsed["scope"] = "model" if position == "tertiary" else "service"
                    windows.append(parsed)
    for extra in extras:
        parsed = window(extra.get("window"), extra.get("title") or "Allowance", extra.get("id") or "extra")
        if parsed:
            if provider == "claude":
                parsed["scope"] = "model"
            windows.append(parsed)
    if not windows:
        raise SourceError("Limits unavailable")
    credits = []
    cost = usage.get("providerCost") or {}
    balance = number(cost.get("balance"))
    if balance is not None and balance >= 0:
        credits.append({"label": "Purchased balance", "balance": balance, "unit": field.clean(cost.get("currencyCode") or "credits")})
    return {"account": runtime.digest([provider, email.lower(), organization]), "provider": provider,
            "plan": field.clean(plan), "windows": windows, "credits": credits,
            "observed_at": epoch(usage.get("updatedAt")) or observed, "source": row["source"]}


def parse_claude(payload: object, observed: float, auth: dict) -> dict:
    if (not isinstance(payload, dict) or payload.get("is_error") is not False
            or type(payload.get("num_turns")) is not int or payload["num_turns"] != 0
            or payload.get("subtype") != "success" or not isinstance(payload.get("result"), str)):
        raise SourceError("Last update failed")
    if not auth.get("loggedIn") or not isinstance(auth.get("email"), str) or not auth["email"].strip():
        raise SourceError("Account unknown")
    windows = []
    for match in model_catalog.claude_usage_matches(payload["result"]):
        used = float(match[3])
        if not 0 <= used <= 100:
            raise SourceError("Limits unavailable")
        session = match[1].lower() == "current session"
        model = None if session or match[2].lower() == "all models" else match[2]
        reset_text = (match[4] or "").strip()
        reset_at = None
        zone = None
        needs_tzdata = False
        dated = re.fullmatch(r"([A-Za-z]{3}) (\d{1,2}) at (\d{1,2})(?::(\d{2}))?(am|pm) \(([^)]+)\)", reset_text)
        if dated and 1 <= int(dated[3]) <= 12:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
            try:
                zone = ZoneInfo(dated[6])
            except ZoneInfoNotFoundError:
                # An unknown zone name raises the same error as a missing database.
                try:
                    ZoneInfo("America/New_York")
                except ZoneInfoNotFoundError:
                    zone, needs_tzdata = timezone.utc, True  # Validate the date without assuming its time zone.
            except ValueError:
                pass
        if zone is not None:
            try:
                current = datetime.fromtimestamp(observed, zone)
                hour = int(dated[3]) % 12 + (12 if dated[5] == "pm" else 0)
                for year in (current.year, current.year - 1, current.year + 1):
                    try:
                        reset = datetime.strptime(f"{year} {dated[1]} {dated[2]}", "%Y %b %d").replace(
                            hour=hour, minute=int(dated[4] or 0), tzinfo=zone)
                    except ValueError:
                        continue
                    # At most one year fits this range. A distant leap day is not a weekly reset.
                    candidate = reset.timestamp()
                    if abs(candidate - observed) <= 180 * 86400:
                        reset_at = candidate
                        break
            except (ValueError, KeyError):
                pass
        key = "primary" if session else "secondary" if model is None else "claude-weekly-scoped-" + model.lower()
        windows.append({"id": key, "label": "Session" if session else model + " only" if model else "Weekly",
                        "minutes": 300 if session else 10080, "remaining": round(100 - used, 6),
                        "reset_at": None if needs_tzdata else reset_at, "reset_text": reset_text,
                        "scope": "model" if model else "service"})
        if needs_tzdata and reset_at is not None and not session:
            windows[-1]["reset_needs_tzdata"] = True
    if not windows:
        raise SourceError("Limits unavailable")
    return {"account": runtime.digest(["claude", auth["email"].lower(), auth.get("orgId") or ""]),
            "provider": "claude", "plan": field.clean(auth.get("subscriptionType") or "Plan unknown"),
            "windows": windows, "credits": [], "observed_at": observed, "source": "claude"}


@contextmanager
def codex_session(scope: dict, deadline: float, cancel: threading.Event):
    proc = runtime.spawn([scope["executable"], "app-server"], scope["env"])
    messages = queue.Queue(maxsize=256)
    failed = threading.Event()

    def drain() -> None:
        try:
            total = 0
            while True:
                line = proc.stdout.readline(1024 * 1024 + 1)
                if not line:
                    break
                total += len(line)
                if total > 1024 * 1024:
                    failed.set()
                    break
                messages.put_nowait(json.loads(line))
        except (ValueError, queue.Full, OSError):
            failed.set()

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()

    def send(message: dict) -> None:
        proc.stdin.write(json.dumps(message).encode() + b"\n")
        proc.stdin.flush()

    identifier = 0

    def request(method: str, params: dict) -> dict:
        nonlocal identifier
        if failed.is_set() or cancel.is_set() or time.monotonic() >= deadline:
            raise SourceError("Last update failed")
        identifier += 1
        send({"id": identifier, "method": method, "params": params})
        while time.monotonic() < deadline and not cancel.is_set():
            if failed.is_set():
                raise SourceError("Last update failed")
            try:
                data = messages.get(timeout=0.1)
            except queue.Empty:
                if proc.poll() is not None:
                    raise SourceError("Last update failed")
                continue
            if not isinstance(data, dict) or data.get("id") != identifier:
                continue
            if data.get("error") or not isinstance(data.get("result"), dict):
                raise SourceError("Sign in required" if method == "account/read" else "Last update failed")
            return data["result"]
        raise SourceError("Last update failed")

    try:
        request("initialize", {"clientInfo": {"name": "lantern_usage", "version": "1.0"},
                               "capabilities": {"experimentalApi": True}})
        send({"method": "initialized"})
        yield request
    finally:
        runtime.stop_process(proc)
        reader.join(timeout=2)
        proc.stdin.close()
        proc.stdout.close()


def codex_limits(request) -> tuple[dict, dict]:
    account = request("account/read", {"refreshToken": False}).get("account")
    if not isinstance(account, dict):
        raise SourceError("Sign in required")
    limits = request("account/rateLimits/read", {})
    return parse_codex(account, limits, time.time()), limits


def codex_read(scope: dict, deadline: float, cancel: threading.Event) -> dict:
    with codex_session(scope, deadline, cancel) as request:
        return codex_limits(request)[0]


def tools_dir(state: Path) -> Path:
    configured = os.environ.get("HERDR_PLUGIN_STATE_DIR")
    return (Path(configured) if configured else state.parent) / "tools" / "codexbar" / VERSION


def resolve_codexbar(state: Path, deadline: float, cancel: threading.Event) -> str:
    if os.name == "nt":
        raise SourceError(CODEXBAR_WINDOWS)
    explicit = os.environ.get("LANTERN_CODEXBAR_BIN")
    candidates = [explicit] if explicit is not None else [str(tools_dir(state) / "CodexBarCLI"), shutil.which("codexbar")]
    for candidate in candidates:
        if usable_codexbar(candidate, deadline, cancel):
            return candidate
    if explicit is not None:
        raise SourceError(CODEXBAR_SETTING)
    codexbar_asset()
    return auto_install(state, deadline, cancel)


def usable_codexbar(candidate: str | None, deadline: float, cancel: threading.Event) -> bool:
    if not candidate or not Path(candidate).is_absolute() or not os.access(candidate, os.X_OK):
        return False
    code, output = runtime.capture([candidate, "--version"], {"PATH": os.environ.get("PATH", "")},
                                   min(deadline, time.monotonic() + 3), cancel)
    return code == 0 and re.search(rb'\bCodexBar 0\.74\.0\b', output) is not None


def auto_install(state: Path, deadline: float, cancel: threading.Event) -> str:
    """Install the pinned CodexBar once per run, the way `plan-usage install` does.

    A new machine has no CodexBar yet. One read installs it while the others
    wait and then use it. After a failed try the note asks for the explicit
    install, which shows the error.
    """
    tool = str(tools_dir(state) / "CodexBarCLI")
    # Lock.acquire cannot observe a stop. Wake so this read honors its deadline
    # and a stop, and so it notices when the install holding the lock finishes.
    while not AUTO_INSTALL_LOCK.acquire(blocking=False):
        if cancel.is_set():
            raise SourceError(CODEXBAR_MISSING)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SourceError("Last update failed")
        if cancel.wait(min(0.1, remaining)):
            raise SourceError(CODEXBAR_MISSING)
    try:
        # A read that waited while the watcher stopped starts no download.
        if cancel.is_set():
            raise SourceError(CODEXBAR_MISSING)
        if time.monotonic() >= deadline:
            raise SourceError("Last update failed")
        if usable_codexbar(tool, deadline, cancel):
            return tool
        if tool in AUTO_INSTALL_TRIED:
            raise SourceError(CODEXBAR_MISSING)
        AUTO_INSTALL_TRIED.add(tool)
        try:
            return str(install(state, cancel, deadline))
        except Exception:
            # Any failure leaves CodexBar missing. A stopped watcher's try doesn't count.
            if cancel.is_set():
                AUTO_INSTALL_TRIED.discard(tool)
            raise SourceError(CODEXBAR_MISSING) from None
    finally:
        AUTO_INSTALL_LOCK.release()


ASSETS = {
    "macos-arm64": "9aab1b9229f5d1d77de21b99aa887a60a47921bfd9b66e4b941a0e8a9d6e38e8",
    "macos-x86_64": "4d239b7412683f1eb529d55b851fe922bb462527850b767d6c9b89ba14be3fdb",
    "linux-aarch64": "46dc3b259b1df48b3fd6f337c754dd60dbece6772d7840cdc9514ab4977a0007",
    "linux-x86_64": "fac8b2c474e4e37a2b067224437cb182693411ebf639441cd0facbb57bf086b1",
    "linux-musl-aarch64": "9dab39f1197d9ccc501d1f678234cf15f94e8b84aa7349ba87103a5866dd793b",
    "linux-musl-x86_64": "e7b0bdc6d6931a4e6fd5ce4037e1125a073ec6cf38cd72f1b3bd8aeecfde51f5",
}


def codexbar_asset() -> str:
    """The CodexBar release asset for this system."""
    system, machine = platform.system(), platform.machine().lower()
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "amd64": "x86_64", "x86_64": "x86_64"}.get(machine)
    if system == "Darwin" and arch:
        return "macos-" + ("arm64" if arch == "aarch64" else arch)
    if system == "Linux" and arch:
        musl = bool(list(Path("/lib").glob("ld-musl-*.so.1"))) or platform.libc_ver()[0] == "musl"
        return ("linux-musl-" if musl else "linux-") + arch
    raise SourceError(CODEXBAR_PLATFORM)


def release_url(asset: str) -> str:
    return (f"https://github.com/steipete/CodexBar/releases/download/v{VERSION}/"
            f"CodexBarCLI-v{VERSION}-{asset}.tar.gz")


def install(state: Path, cancel: threading.Event | None = None, deadline: float | None = None) -> Path:
    """Install the pinned CodexBar CLI into private Lantern state and return its path."""
    asset = codexbar_asset()
    target = tools_dir(state)
    runtime.private_dir(target.parent)
    lock = runtime.FileLock(target.parent / "install.lock")
    try:
        if not lock.acquire():
            raise RuntimeError("CodexBar install is in progress")
        if target.exists():
            if target.is_symlink():
                raise RuntimeError("CodexBar install path is a symlink")
            tool = target / "CodexBarCLI"
            probe = time.monotonic() + 3 if deadline is None else min(deadline, time.monotonic() + 3)
            code, output = runtime.capture([str(tool), "--version"], {"PATH": os.environ.get("PATH", "")},
                                           probe, cancel)
            if code == 0 and b"CodexBar 0.74.0" in output:
                return tool
            raise RuntimeError("Private CodexBar install has the wrong version")
        with tempfile.TemporaryDirectory(prefix=".install-", dir=target.parent) as temporary:
            root = Path(temporary)
            archive = root / "release.tar.gz"
            url = release_url(asset)
            digest = hashlib.sha256()
            guard = None
            try:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("CodexBar install was stopped")
                if deadline is not None and time.monotonic() >= deadline:
                    raise RuntimeError("CodexBar install timed out")
                # No deadline and no stop: keep the plain urlopen path. Callers
                # such as `plan-usage install` have nothing to abort early.
                if deadline is None and cancel is None:
                    remote = urllib.request.urlopen(url, timeout=RELEASE_SOCKET_TIMEOUT,
                                                    context=runtime.tls_context())
                else:
                    guard = _SocketDeadline(deadline, cancel)
                    try:
                        remote = _bounded_opener(guard).open(url, timeout=_socket_timeout(deadline))
                    except _DOWNLOAD_ERRORS as exc:
                        _raise_download(deadline, cancel, exc)
                with remote, archive.open("wb") as stream:
                    total = 0
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise RuntimeError("CodexBar install was stopped")
                        if deadline is not None and time.monotonic() >= deadline:
                            raise RuntimeError("CodexBar install timed out")
                        try:
                            # read() fills its buffer, so a slow trickle would
                            # not return until the chunk was full.
                            chunk = remote.read1(65536)
                        except _DOWNLOAD_ERRORS as exc:
                            _raise_download(deadline, cancel, exc)
                        if not chunk:
                            if cancel is not None and cancel.is_set():
                                raise RuntimeError("CodexBar install was stopped")
                            if deadline is not None and time.monotonic() >= deadline:
                                raise RuntimeError("CodexBar install timed out")
                            break
                        total += len(chunk)
                        if total > 100 * 1024 * 1024:
                            raise RuntimeError("CodexBar release is too large")
                        digest.update(chunk)
                        stream.write(chunk)
            finally:
                if guard is not None:
                    guard.stop()
            if digest.hexdigest() != ASSETS[asset]:
                raise RuntimeError("CodexBar release digest mismatch")
            unpacked = runtime.private_dir(root / "files")
            with tarfile.open(archive) as tar:
                total = 0
                for member in tar.getmembers():
                    path = unpacked / member.name
                    if not path.resolve().is_relative_to(unpacked.resolve()):
                        raise RuntimeError("CodexBar archive path is invalid")
                    if member.isdir():
                        path.mkdir(parents=True, exist_ok=True)
                    elif member.isfile():
                        total += member.size
                        if total > 200 * 1024 * 1024:
                            raise RuntimeError("CodexBar archive is too large")
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with tar.extractfile(member) as source, path.open("wb") as output:
                            shutil.copyfileobj(source, output)
                        path.chmod(0o700 if member.mode & 0o111 else 0o600)
                    elif not member.issym() and not member.islnk():
                        raise RuntimeError("CodexBar archive entry is invalid")
            cli = unpacked / "CodexBarCLI"
            probe = time.monotonic() + 3 if deadline is None else min(deadline, time.monotonic() + 3)
            code, output = runtime.capture([str(cli), "--version"], {"PATH": os.environ.get("PATH", "")}, probe, cancel)
            if code or b"CodexBar 0.74.0" not in output:
                raise RuntimeError("CodexBar release version mismatch")
            os.replace(unpacked, target)
            return target / "CodexBarCLI"
    finally:
        lock.close()


def auth_status(scope: dict, deadline: float, cancel: threading.Event) -> dict:
    code, output = runtime.capture([scope["executable"], "auth", "status", "--json"], scope["env"],
                                   min(deadline, time.monotonic() + 10), cancel)
    data = json.loads(output)
    if code or not isinstance(data, dict) or not data.get("loggedIn"):
        raise SourceError("Sign in required")
    if not isinstance(data.get("email"), str) or not data["email"].strip():
        raise SourceError("Account unknown")
    return {key: data.get(key) for key in ("loggedIn", "email", "orgId", "subscriptionType")}


def fetch(scope: dict, state: Path, cancel: threading.Event) -> dict:
    if scope.get("owner_fd") is not None:
        scope = dict(scope, env=dict(scope["env"], LANTERN_USAGE_LOCK_FD=str(scope["owner_fd"])))
    provider = scope["provider"]
    if provider not in SUPPORTED:
        raise SourceError("Limits unavailable")
    deadline = time.monotonic() + 100
    try:
        if current_stamp(scope) != scope["stamp"]:
            raise SourceError("Account unknown")
        if provider == "codex":
            result = codex_read(scope, deadline, cancel)
        elif provider == "fugu":
            result = fugu_read(scope, deadline, cancel)
        elif provider == "teamclaude":
            result = teamclaude_read(scope, deadline, cancel)
        elif provider == "claude":
            before = auth_status(scope, deadline, cancel)
            code, output = runtime.capture([scope["executable"], "/usage", "-p", "--output-format", "json"],
                                           scope["env"], deadline, cancel, cwd=scope["env"]["HOME"])
            after = auth_status(scope, deadline, cancel)
            if before != after:
                raise SourceError("Account unknown")
            if code:
                raise SourceError("Last update failed")
            result = parse_claude(json.loads(output), time.time(), before)
        elif provider == "agy":
            code, output = runtime.capture([scope["executable"], "-p", "/usage", "--output-format", "json"],
                                           scope["env"], min(deadline, time.monotonic() + 20), cancel,
                                           cwd=scope["env"]["HOME"])
            if code:
                raise SourceError("Last update failed")
            result = parse_agy(json.loads(output), scope, time.time())
        else:
            tool = resolve_codexbar(state, deadline, cancel)
            config = state / "usage-provider-config.json"
            # Config is generated by the collector, never copied from user config.
            env = dict(scope["env"], CODEXBAR_CONFIG=str(config))
            if provider == "claude":
                env["CLAUDE_CLI_PATH"] = scope["executable"]
            before = auth_status(scope, deadline, cancel) if provider == "claude" else None
            code, output = runtime.capture([tool, "usage", "--provider", provider, "--source",
                                            "cli" if provider == "claude" else "oauth", "--format", "json"],
                                           env, deadline, cancel)
            after = auth_status(scope, deadline, cancel) if provider == "claude" else None
            if before != after:
                raise SourceError("Account unknown")
            result = parse_codexbar(json.loads(output), provider, time.time(), before)
            if code:
                raise SourceError("Last update failed")
        if current_stamp(scope) != scope["stamp"]:
            raise SourceError("Account unknown")
        return result
    except SourceError:
        raise
    # Stopping a probe can time out on a busy machine. That is a failed read,
    # not a reason for the watcher to exit.
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        raise SourceError("Last update failed") from None
