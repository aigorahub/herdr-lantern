"""Focused tests for Kenn wake authority and private dispatch proof."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))


import kata_runtime


class FakeKata:
    project_uid = "project-uid"
    native_jobs: ClassVar[set[str]] = set()

    def __init__(self, run):
        self.run = run

    def __call__(self, *args, **kwargs):
        if args[:2] == ("run", "list"):
            return {"kata_api_version": 1, "runs": [self.run]}
        if args[:2] == ("run", "show"):
            return {"kata_api_version": 1, "run": self.run}
        if args[:2] == ("job", "show"):
            return {"kata_api_version": 1, "job": {
                "uid": self.run["job_uid"],
                "definition_event_uid": self.run["definition_event_uid"],
                "definition": {"version": 1, "enabled": True, "action": {"kind": "execute", "prompt": "Check"},
                                "options": {"adapter": "lantern", "executor": self.run["executor_label"]}},
            }}
        raise AssertionError(args)


class WakeTests(unittest.TestCase):
    project = "sample"

    def setUp(self):
        native = patch.object(kata_runtime, "windows_tool", lambda name: name)
        native.start()
        self.addCleanup(native.stop)

    def authority(self, **overrides):
        health = {
            "kata_api_version": 1,
            "ok": True,
            "selected": {"kind": "local", "state": "ready"},
        }
        project = {
            "kata_api_version": 1,
            "project": {"name": self.project, "uid": "project-uid", "active": True},
        }
        capabilities = {
            "kata_api_version": 1,
            "project_uid": "project-uid",
            "project_pause": None,
            "event_features": ["cron_v1"],
            "execution": {"replica": False, "mode": "all", "source": "local"},
            "access": {"define": True, "observe": True},
        }
        health.update(overrides.pop("health", {}))
        project["project"].update(overrides.pop("project", {}))
        capabilities.update(overrides)
        replies = {
            "health": health,
            "projects": project,
            "capabilities": capabilities,
        }

        def run(argv, **kwargs):
            if argv[0] != "kata":
                raise AssertionError(argv)
            if argv == ["kata", "health", "--json"]:
                data = replies["health"]
            elif argv == ["kata", "projects", "show", "--json", "--", self.project]:
                data = replies["projects"]
            elif argv == ["kata", "--project=" + self.project, "cron", "capabilities", "--json"]:
                data = replies["capabilities"]
            else:
                raise AssertionError(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps(data), "")

        return run

    def test_preflight_returns_only_a_ready_local_cron_authority(self):
        with patch.object(subprocess, "run", side_effect=self.authority()):
            result = kata_runtime.preflight_wake(self.project)
        self.assertEqual(result["project_uid"], "project-uid")
        self.assertFalse(result["paused"])
        self.assertEqual(result["daemon_kind"], "local")
        self.assertEqual(result["daemon_state"], "ready")
        self.assertTrue(result["define"])
        self.assertTrue(result["observe"])
        self.assertEqual(
            set(result),
            {"project", "project_uid", "paused", "replica", "mode", "source", "define", "observe",
             "daemon_kind", "daemon_state", "eligible"},
        )

    def test_preflight_rejects_uid_drift_replica_remote_pause_or_missing_grant(self):
        cases = (
            ({"project": {"uid": "new-uid"}}, "project changed"),
            ({"execution": {"replica": True, "mode": "all", "source": "local"}}, "replica"),
            ({"execution": {"replica": False, "mode": "none", "source": "local"}}, "mode"),
            ({"execution": {"replica": False, "mode": "all", "source": "remote"}}, "source"),
            ({"project_pause": {}}, "paused"),
            ({"event_features": [], "access": {"define": True, "observe": True}}, "cron_v1"),
            ({"access": {"define": False, "observe": True}}, "define"),
            ({"access": {"define": True, "observe": False}}, "observe"),
            ({"health": {"selected": {"kind": "remote", "state": "ready"}},
              "event_features": ["cron_v1"]}, "daemon"),
        )
        for overrides, expected in cases:
            with (self.subTest(expected=expected),
                  patch.object(subprocess, "run", side_effect=self.authority(**overrides)),
                  self.assertRaisesRegex((ValueError, RuntimeError), expected)):
                kata_runtime.preflight_wake(self.project, expected_uid="project-uid")

    def test_preflight_does_not_emit_or_accept_unsanitized_capability_fields(self):
        run = self.authority(endpoint="https://secret.example", token="TOKEN", owner="Vladimir")
        with patch.object(subprocess, "run", side_effect=run):
            result = kata_runtime.preflight_wake(self.project)
        encoded = json.dumps(result)
        self.assertNotIn("secret.example", encoded)
        self.assertNotIn("TOKEN", encoded)
        self.assertNotIn("Vladimir", encoded)

    def test_wake_proof_is_private_sanitized_and_proves_a_settled_current_chat(self):
        run = {
            "uid": "01J00000000000000000000001",
            "job_uid": "01J00000000000000000000002",
            "definition_event_uid": "01J00000000000000000000003",
            "occurrence_key": "minute:29954091",
            "actor": "lantern",
            "executor_label": "lantern-target",
            "teammate": None,
            "status": "succeeded",
            "revision": 2,
            "started_at": "2026-12-20T17:00:00Z",
            "created_at": "2026-12-20T17:00:00Z",
        }
        run["uid"] = kata_runtime.run_uid("project-uid", "lantern-target", run["occurrence_key"], run["job_uid"])
        terminal = {"address": "t1", "created_ms": 1234, "secret": "do-not-store"}
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with self.assertRaises(ValueError):
                kata_runtime.write_wake_proof(state, run, terminal, {"accepted": True})
            path = kata_runtime.write_wake_proof(state, run, terminal, {"turn": 4,
                                                                          "transcript": "do-not-store"})
            self.assertEqual(path.parent, state / "wake-proofs")
            proof = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(set(proof), {"run_uid", "job_uid", "definition_event_uid", "occurrence_key", "target",
                                          "terminal_address", "terminal_created_ms", "dispatched_at", "accepted",
                                          "result"})
            self.assertTrue(proof["accepted"])
            self.assertEqual(proof["result"], "accepted")
            self.assertNotIn("do-not-store", path.read_text(encoding="utf-8"))
            self.assertTrue(kata_runtime.has_proven_wake(state, {
                "terminal": "t1", "created_ms": 1234, "target": "lantern-target", "project_uid": "project-uid",
            }, FakeKata(run)))

    def test_hc_ack_requires_the_real_integer_turn_and_rejects_contradictions(self):
        self.assertEqual(kata_runtime._send_acceptance({"turn": 0}), (True, "accepted"))
        for payload in ({}, {"turn": True}, {"turn": "1"}, {"turn": -1},
                        {"turn": 1, "accepted": False}, {"turn": 1, "success": False}):
            with self.subTest(payload=payload):
                self.assertIsNone(kata_runtime._send_acceptance(payload))

    def test_report_success_requires_a_matching_accepted_proof(self):
        run = {
            "uid": "01J00000000000000000000001", "job_uid": "01J00000000000000000000002",
            "definition_event_uid": "01J00000000000000000000003", "occurrence_key": "minute:29954091",
            "actor": "lantern", "executor_label": "lantern-target", "teammate": None,
            "status": "running", "revision": 1, "started_at": "2026-12-20T17:00:00Z",
            "created_at": "2026-12-20T17:00:00Z",
        }
        run["uid"] = kata_runtime.run_uid("project-uid", "lantern-target", run["occurrence_key"], run["job_uid"])
        class ReportKata(FakeKata):
            project = "sample"

            def finish(self, current, status, message):
                current.update(status=status, revision=2, summary={"version": 1, "message": message})
                return current

        fake = ReportKata(run)
        start = {"terminal": "t1", "created_ms": 1234, "target": "lantern-target", "project_uid": "project-uid",
                 "project": "sample", "kata": {"project": "sample", "runtime": "lantern", "kenn": "1"}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(kata_runtime, "chat", return_value=(start, fake, "project-uid")):
            state = Path(tmp)
            with self.assertRaisesRegex(RuntimeError, "proof"):
                kata_runtime.report(state, [run["uid"], "succeeded", "Checked outstanding work"])
            kata_runtime.write_wake_proof(state, run, {"address": "t1", "created_ms": 1234}, {"turn": 1})
            kata_runtime.report(state, [run["uid"], "succeeded", "Checked outstanding work"])
            self.assertEqual(run["status"], "succeeded")

    def test_plain_chat_report_does_not_need_a_kenn_dispatch_receipt(self):
        run = {
            "uid": "01J00000000000000000000001", "job_uid": "01J00000000000000000000002",
            "definition_event_uid": "01J00000000000000000000003", "occurrence_key": "minute:29954091",
            "actor": "lantern", "executor_label": "lantern-target", "teammate": None,
            "status": "running", "revision": 1, "started_at": "2026-12-20T17:00:00Z",
            "created_at": "2026-12-20T17:00:00Z",
        }
        run["uid"] = kata_runtime.run_uid("project-uid", "lantern-target", run["occurrence_key"], run["job_uid"])

        class ReportKata(FakeKata):
            def finish(self, current, status, message):
                current.update(status=status, revision=2, summary={"version": 1, "message": message})
                return current

        fake = ReportKata(run)
        start = {"terminal": "t1", "created_ms": 1234, "target": "lantern-target", "project_uid": "project-uid",
                 "project": "sample", "kata": {"project": "sample", "runtime": "lantern"}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(kata_runtime, "chat", return_value=(start, fake, "project-uid")):
            kata_runtime.report(Path(tmp), [run["uid"], "succeeded", "Checked outstanding work"])
            self.assertEqual(run["status"], "succeeded")

    def test_stale_kenn_settings_stop_task_chat_and_delivery_writes(self):
        class GuardKata:
            project = "sample"
            project_uid = "project-uid"

            def remaining(self):
                return 5

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            config = state / "config"
            config.mkdir()
            (config / "helper.conf").write_text(
                'HELPER_KATA_PROJECT="sample"\nHELPER_KATA_RUNTIME="lantern"\nHELPER_KATA_KENN="1"\n',
                encoding="utf-8",
            )
            kata_home = state / "home.json"
            kata_runtime.field.write_json(kata_home, {"config": str(config)})
            kata_runtime.field.write_json(state / "chat-start.json", {
                "terminal": "t1", "project": "sample", "project_uid": "project-uid",
            })
            with self.assertRaisesRegex(ValueError, "Kata project"):
                kata_runtime.task_project(state, "not-a-reader", {"project": "sample"})

            with patch.dict(os.environ, {"LANTERN_CONFIG_DIR": str(config), "HC_TERMINAL_ID": "t1"}), \
                    patch.object(kata_runtime.Kata, "local", return_value=GuardKata()):
                with self.assertRaisesRegex(RuntimeError, "settings changed"):
                    kata_runtime.chat(state)
                with self.assertRaisesRegex(ValueError, "settings changed"), kata_runtime.delivery_guard(state, GuardKata()):
                    pass


if __name__ == "__main__":
    unittest.main()
