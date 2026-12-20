"""Synthetic tests for the bounded Kenn optional-service probes."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
import kenn_services as services


NOW = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)  # noqa: UP017 - Python 3.9 support
URLS = {
    "HELPER_KENN_SERVICE_FORGE_URL": "https://fixture.invalid/",
    "HELPER_KENN_SERVICE_BENCHDB_URL": "https://fixture.invalid/",
    "HELPER_KENN_SERVICE_DOCBANK_URL": "https://fixture.invalid/",
    "HELPER_KENN_SERVICE_AGENTSVIEW_URL": "https://fixture.invalid/mcp",
}


class Response:
    def __init__(self, status=200, body=b'{"ok": true}', headers=None):
        self.status = status
        self._body = body
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self, limit=None):
        if limit is None:
            return self._body
        return self._body[:limit]

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def close(self):
        return None


class Opener:
    def __init__(self, response=None):
        self.response = response or Response()
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        return self.response


class KennServicesTests(unittest.TestCase):
    def test_empty_config_emits_ordered_shared_rows(self):
        rows = services.check_optional({}, project_policy={}, now=NOW)

        self.assertEqual([row["id"] for row in rows], list(services.SERVICE_IDS))
        self.assertEqual(
            set(rows[0]),
            {"id", "required", "state", "checked_at", "detail", "next_action"},
        )
        self.assertEqual([row["state"] for row in rows], ["unconfigured"] * 4)
        self.assertEqual([row["required"] for row in rows], [False] * 4)
        self.assertEqual(
            [row["checked_at"] for row in rows], ["2026-12-20T18:00:00Z"] * 4
        )

    def test_configured_adapters_receive_original_config_and_bounded_timeout(self):
        calls = []

        def adapter(name):
            def probe(config, timeout):
                calls.append((name, config, timeout))
                return {"state": "ready", "detail": f"{name} fixture"}

            return probe

        adapters = {name: adapter(name) for name in services.SERVICE_IDS}
        config = dict(URLS)
        rows = services.check_optional(
            config, project_policy={}, now=NOW, adapters=adapters
        )

        self.assertEqual(
            [(name, timeout) for name, _config, timeout in calls],
            [(name, 2.0) for name in services.SERVICE_IDS],
        )
        self.assertTrue(all(received is config for _name, received, _timeout in calls))
        self.assertEqual([row["state"] for row in rows], ["ready"] * 4)

    def test_optional_adapter_facts_are_safe_and_do_not_leak_secret_text(self):
        def forge(_config, _timeout):
            return {
                "state": "ready",
                "detail": "secret-token https://user:pass@example.invalid /Users/vlad/private",
                "next_action": "token=secret-token",
            }

        adapters = {
            name: forge
            if name == "forge"
            else (lambda _config, _timeout: {"state": "ready"})
            for name in services.SERVICE_IDS
        }
        rows = services.check_optional(
            dict(URLS), project_policy={}, now=NOW, adapters=adapters
        )
        rendered = json.dumps(rows)

        self.assertNotIn("secret-token", rendered)
        self.assertNotIn("user:pass", rendered)
        self.assertNotIn("/Users/vlad", rendered)
        self.assertNotIn("https://", rendered)

    def test_forge_installed_and_served_version_mismatch_is_incompatible(self):
        adapters = {
            "forge": lambda _config, _timeout: {
                "state": "ready",
                "installed_version": "0.12.0-8",
                "served_version": "0.11.0",
            }
        }
        rows = services.check_optional(
            {"HELPER_KENN_SERVICE_FORGE_URL": URLS["HELPER_KENN_SERVICE_FORGE_URL"]},
            project_policy={}, now=NOW, adapters=adapters
        )

        forge = rows[0]
        self.assertEqual(forge["state"], "incompatible")
        self.assertIn("installed 0.12.0-8", forge["detail"])
        self.assertIn("served 0.11.0", forge["detail"])

    def test_forge_probe_is_health_only_no_auth_no_redirect_and_bounded(self):
        opener = Opener()
        result = services.check_umbrel_forge(
            "http://127.0.0.1:61532/", opener=opener, now=NOW, timeout=2.0
        )

        self.assertEqual(result["state"], "ready")
        request, timeout = opener.calls[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:61532/healthz")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(timeout, 2.0)
        self.assertIsNone(request.get_header("Authorization"))
        self.assertIn("`/healthz` only", result["detail"])

    def test_docbank_probe_uses_only_health_path(self):
        opener = Opener()
        result = services.check_docbank_health(
            "http://127.0.0.1:7777/", opener=opener, now=NOW, timeout=2.0
        )

        self.assertEqual(result["state"], "ready")
        request, _timeout = opener.calls[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:7777/health")
        self.assertIsNone(request.get_header("Authorization"))
        self.assertIn("health", result["detail"])
        self.assertIn("document access", result["detail"])

    def test_agentsview_probe_is_unknown_without_documented_anonymous_metadata(self):
        opener = Opener()
        result = services.check_agentsview_health(
            "https://fixture.invalid/mcp", opener=opener, now=NOW, timeout=2.0
        )

        self.assertEqual(result["state"], "unknown")
        self.assertEqual(opener.calls, [])
        self.assertNotIn("session", result["detail"].lower())

    def test_negative_adapter_result_cannot_pass_as_ready(self):
        adapters = {
            name: lambda _config, _timeout: {"state": "ready", "ok": False}
            for name in services.SERVICE_IDS
        }
        rows = services.check_optional(
            dict(URLS), project_policy={}, now=NOW, adapters=adapters
        )

        self.assertEqual([row["state"] for row in rows], ["unknown"] * 4)

    def test_required_benchmark_needs_current_matching_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            report.write_text(
                json.dumps(
                    {
                        "repository": "github.com/example/project",
                        "commit": "head-123",
                        "run_ids": ["run-1"],
                        "analysis_status": "skipped",
                    }
                )
            )
            adapters = {
                "benchdb": lambda _config, _timeout: services.check_benchdb(
                    _config,
                    project_policy={
                        "benchmark_required": True,
                        "benchmark_repository": "github.com/example/project",
                        "benchmark_commit": "head-123",
                        "benchmark_run_ids": ["run-1"],
                        "benchmark_artifact_path": str(report),
                    },
                    opener=Opener(),
                    now=NOW,
                    timeout=2.0,
                ),
            }
            rows = services.check_optional(
                {"HELPER_KENN_SERVICE_BENCHDB_URL": URLS["HELPER_KENN_SERVICE_BENCHDB_URL"]},
                project_policy={"benchmark_required": True},
                now=NOW,
                adapters=adapters,
            )

        benchdb = rows[1]
        self.assertTrue(benchdb["required"])
        self.assertEqual(benchdb["state"], "stale")
        self.assertIn("current benchmark", benchdb["detail"])

    def test_health_requires_an_explicit_bounded_positive_response(self):
        for response, state in (
            (Response(302), "incompatible"),
            (Response(401), "unauthorized"),
            (Response(503), "unreachable"),
            (Response(body=b"{}"), "unknown"),
            (Response(body=b'{"ok": true, "status": "failed"}'), "unknown"),
            (Response(body=b'{"ok": true}' + b' ' * 4096), "unknown"),
            (Response(body=b'{"status": "ok"}'), "ready"),
        ):
            with self.subTest(status=response.status, expected=state):
                result = services.check_umbrel_forge("https://example.invalid", opener=Opener(response))
                self.assertEqual(result["state"], state)

    def test_benchmark_report_needs_exact_identity_and_a_real_freshness_window(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            policy = dict(benchmark_required=True, benchmark_repository="acme/project",
                          benchmark_commit="123", benchmark_run_ids=["run1"], benchmark_max_age_seconds=1,
                          benchmark_artifact_path=str(report))
            good = dict(repository="acme/project", commit="123", run_ids=["run1"],
                        analysis_status="analyzed", completed_at="2026-12-20T17:59:59Z")

            def check(change, **settings):
                report.write_text(json.dumps(dict(good, **change)))
                return services.check_benchdb(URLS, project_policy=dict(policy, **settings),
                                              opener=Opener(), now=NOW)["state"]

            self.assertEqual(check({}), "ready")
            for change in (dict(commit="old"), dict(repository="other"), dict(run_ids=[]),
                           dict(run_ids=["run1", None]), dict(analyzed=False),
                           dict(completed_at="2026-12-20T18:00:01Z"), dict(completed_at="2026-12-20T17:00:00Z")):
                with self.subTest(change=change):
                    self.assertEqual(check(change), "stale")
            self.assertEqual(check({}, benchmark_max_age_seconds=float("nan")), "stale")


if __name__ == "__main__":
    unittest.main()
