"""Read-only probes. A healthy endpoint says nothing about a specific assignment."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
import json
import math
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from kenn_doctor import ROW_STATES, make_row


SERVICE_IDS = ("forge", "benchdb", "docbank", "agentsview")
PROBE_TIMEOUT = 2.0
MAX_RESPONSE_BYTES = 4096
MAX_ARTIFACT_BYTES = 256 * 1024
PATHS = {"forge": "/healthz", "benchdb": "/api/ping", "docbank": "/health"}
HEALTH = {
    "forge": "Served `/healthz` only. Verify the target revision before dispatch.",
    "benchdb": "Served `/api/ping` only. Benchmark results are unverified.",
    "docbank": "Served `/health` only. Authenticated document access and retained evidence are unverified.",
    "agentsview": "Capabilities available. No history retrieved.",
}
GUIDANCE = {
    "missing": "Check the local installation.",
    "unconfigured": "Set a trusted service URL in helper.conf if needed.",
    "unauthorized": "Check access to the health endpoint.",
    "incompatible": "Verify the service origin, route and version.",
    "unreachable": "Check the service and network from this host.",
    "stale": "Verify the analyzed report for this repository, commit and run IDs.",
    "unknown": "Verify the service contract before relying on this check.",
    "ready": "",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def endpoint_state(endpoint, *, mcp=False):
    if not isinstance(endpoint, str) or not endpoint.strip():
        return "unconfigured"
    try:
        parsed = urlsplit(endpoint)
        if (not parsed.hostname or parsed.username is not None or parsed.password is not None
                or parsed.port == 0 or parsed.query or parsed.fragment or "\\" in endpoint
                or not endpoint.isprintable() or any(char.isspace() for char in endpoint)
                or parsed.path not in (("/mcp",) if mcp else ("", "/"))):
            return "incompatible"
        if parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}):
            return ""
    except ValueError:
        pass
    return "incompatible"


def http_state(code):
    if code in (401, 403):
        return "unauthorized"
    if 300 <= code < 400 or code == 404:
        return "incompatible"
    return "unreachable" if code >= 500 else "unknown"


def probe_health(endpoint, path, opener, timeout):
    invalid = endpoint_state(endpoint)
    if invalid:
        return invalid
    request = Request(endpoint.rstrip("/") + path, headers={
        "Accept": "application/json", "User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0"})
    # Never forward a request to another origin or use the caller's proxy settings.
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                return http_state(response.status)
            mime = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if mime != "application/json":
                return "unknown"
            data = response.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                return "unknown"
            payload = json.loads(data.decode("utf-8"))
    except HTTPError as exc:
        exc.close()
        return http_state(exc.code)
    except OSError:
        return "unreachable"
    except (TypeError, ValueError, RecursionError):
        return "unknown"
    if (not isinstance(payload, dict) or not ("status" in payload or "ok" in payload)
            or payload.get("ok", True) is not True or payload.get("status", "ok") != "ok"):
        return "unknown"
    return "ready"


def facts(name, state, required=False):
    detail = "Health check unavailable."
    if state == "ready":
        detail = HEALTH[name]
        if name == "benchdb" and required:
            detail = "Served `/api/ping` and verified a current analyzed report for the requested revision and runs."
    elif state == "stale" and name == "benchdb":
        detail = "No matching current benchmark report."
    elif state == "unconfigured":
        detail = "No endpoint configured."
    elif name == "agentsview" and state == "unknown":
        detail = "No anonymous capability check available."
    return dict(state=state, detail=detail, next_action=GUIDANCE[state])


def check_umbrel_forge(endpoint, *, opener=None, now=None, timeout=PROBE_TIMEOUT):
    return facts("forge", probe_health(endpoint, PATHS["forge"], opener, timeout))


def check_docbank_health(endpoint, *, opener=None, now=None, timeout=PROBE_TIMEOUT):
    return facts("docbank", probe_health(endpoint, PATHS["docbank"], opener, timeout))


def check_agentsview_health(endpoint, *, opener=None, now=None, timeout=PROBE_TIMEOUT):
    # The MCP address has no documented anonymous capability check. Never query transcripts.
    return facts("agentsview", endpoint_state(endpoint, mcp=True) or "unknown")


def valid_ids(ids):
    return isinstance(ids, list) and bool(ids) and all(isinstance(item, str) and item.strip() for item in ids)


def current_report(policy, now):
    # Only a policy-supplied report can attest the current attempt. Never scan a checkout.
    try:
        path = Path(policy["benchmark_artifact_path"])
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as stream:
            raw = stream.read(MAX_ARTIFACT_BYTES + 1)
        if len(raw) > MAX_ARTIFACT_BYTES:
            return False
        report = json.loads(raw.decode("utf-8"))
        if not isinstance(report, dict):
            return False
        for key in ("repository", "commit"):
            value = policy["benchmark_" + key]
            if not isinstance(value, str) or not value.strip() or report.get(key) != value:
                return False
        expected, actual = policy["benchmark_run_ids"], report["run_ids"]
        if not valid_ids(expected) or not valid_ids(actual) or sorted(actual) != sorted(expected):
            return False
        if ("analysis_status" not in report and "analyzed" not in report
                or report.get("analysis_status", "analyzed") != "analyzed" or report.get("analyzed", True) is not True):
            return False
        if "benchmark_max_age_seconds" in policy:
            limit = policy["benchmark_max_age_seconds"]
            if type(limit) not in (int, float) or not math.isfinite(limit):
                return False
            stamp = datetime.fromisoformat(report["completed_at"].replace("Z", "+00:00"))
            return 0 <= (now - stamp).total_seconds() <= limit
        return True
    except (OSError, TypeError, ValueError, KeyError, AttributeError, OverflowError, RecursionError):
        return False


def check_benchdb(config, *, project_policy, now, opener=None, timeout=PROBE_TIMEOUT):
    endpoint = config.get("HELPER_KENN_SERVICE_BENCHDB_URL")
    state = probe_health(endpoint, PATHS["benchdb"], opener, timeout)
    required = project_policy.get("benchmark_required") is True
    if state == "ready" and required and not current_report(project_policy, now):
        state = "stale"
    return facts("benchdb", state, required)


def version(value):
    if isinstance(value, str) and re.fullmatch(r"v?[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}(?:-[0-9]{1,6})?", value):
        return value
    return ""


def check_optional(config, *, project_policy, now, adapters=None):
    rows = []
    probes = {"forge": check_umbrel_forge, "docbank": check_docbank_health, "agentsview": check_agentsview_health}
    for name in SERVICE_IDS:
        endpoint = config.get("HELPER_KENN_SERVICE_" + name.upper() + "_URL")
        required = name == "benchdb" and project_policy.get("benchmark_required") is True
        probe = (adapters or {}).get(name)
        result = {}
        state = endpoint_state(endpoint, mcp=name == "agentsview")
        if not state:
            try:
                if probe:
                    result = probe(config, PROBE_TIMEOUT)
                elif name == "benchdb":
                    result = check_benchdb(config, project_policy=project_policy, now=now)
                else:
                    result = probes[name](endpoint, now=now)
                state = result["state"]
                if state not in ROW_STATES or result.get("ok", True) is not True:
                    state = "unknown"
                if required and probe and state == "ready" and not current_report(project_policy, now):
                    state = "stale"
            except HTTPError as exc:
                exc.close()
                state = http_state(exc.code)
            except OSError:
                state = "unreachable"
            except Exception:
                # Keep a malformed optional adapter isolated from the other checks.
                state = "unknown"
        # Never print arbitrary text supplied by an adapter.
        summary = facts(name, state, required)
        if name == "forge" and isinstance(result, Mapping):
            installed, served = version(result.get("installed_version")), version(result.get("served_version"))
            if installed or served:
                if installed and served and installed != served:
                    summary = facts(name, "incompatible")
                summary["detail"] += f" Versions installed {installed or 'unverified'}, served {served or 'unverified'}."
            elif state == "ready":
                summary["detail"] += " Versions unverified."
        rows.append(make_row(name, required, **summary, checked_at=now))
    return rows
