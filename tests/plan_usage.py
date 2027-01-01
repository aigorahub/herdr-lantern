"""Plan Usage protocol, identity, collection, locks, and startup tests."""
from __future__ import annotations

import base64
import contextlib
import io
import http.server
import json
import os
import runpy
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import codex_resets as resets
import desktop
import field_status as field
import lantern_views as views
import plan_usage as usage
import usage_runtime as runtime
import usage_sources as sources
from terminal_readout import Readout, page, fit


def limits(account="account-one"):
    pool = {"limitId": "codex", "planType": "pro", "primary": {"usedPercent": 21, "windowDurationMins": 300, "resetsAt": 1800000000},
            "secondary": {"usedPercent": 90, "windowDurationMins": 10080}, "credits": {"hasCredits": True, "balance": "12"}}
    return {"accountId": account, "rateLimits": pool, "rateLimitsByLimitId": {"codex": pool,
        "review": {"primary": {"usedPercent": 5, "windowDurationMins": 10080}}}}


def measured(account="account-one"):
    return sources.parse_codex({"type": "chatgpt", "planType": "pro"}, limits(account), 1800000000)


try:
    import tomllib
except ImportError:
    tomllib = None
# Codex and Fugu settings are TOML, which Python reads from 3.11 on.
# OldPythonTests covers what older Python shows instead.
needs_tomllib = unittest.skipIf(tomllib is None, "Codex settings need Python 3.11")


@unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "Native reset process checks")
class SavedResetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = self.root / "config"
        self.state = self.root / "desktop"
        self.rpc = self.root / "rpc.jsonl"
        self.mode = self.root / "mode.json"
        self.mode.write_text("{}")
        for p in (self.config / "teams", self.state):
            p.mkdir(parents=True)
        self.settings = self.config / "teams/team.json"
        self.grant(1)
        self.env = dict(os.environ, XDG_STATE_HOME=str(self.root / "xdg"),
                        LANTERN_CONFIG_DIR=str(self.config), LANTERN_DESKTOP_STATE_DIR=str(self.state),
                        CODEX_HOME=str(self.root))
        self.apply(patch.dict(os.environ, self.env))
        self.db = resets.state_root()
        self.server = self.root / "fake-app-server"
        self.server.write_text(f"#!{sys.executable}\n" + '''import json,sys,os
from pathlib import Path
root = Path(os.environ["CODEX_HOME"])
mode = json.loads((root / "mode.json").read_text())
reads = 0
sent = False
for line in sys.stdin:
    req = json.loads(line)
    method = req["method"]
    if method == "initialized":
        continue
    if method == "initialize":
        result = {}
    elif method == "account/read":
        assert req["params"] == {"refreshToken": False}
        result = {"account": {"type": "chatgpt"}}
    elif method == "account/rateLimits/read":
        reads += 1
        result = json.loads((root / "limits.json").read_text())
        if mode.get("switch") and reads >= 2:
            result["accountId"] = "different"
        if mode.get("post_null") and sent:
            result["ordinaryUsageAllowed"] = None
    elif method == "account/rateLimitResetCredit/consume":
        sent = True
        with (root / "rpc.jsonl").open("a") as log:
            log.write(json.dumps(req["params"]) + "\\n")
        with (root / "scopes.log").open("a") as log:
            log.write(os.environ.get("RESET_TEST_SEAT", "") + "\\n")
        if "after_reset" in mode:
            path = root / "limits.json"
            updated = json.loads(path.read_text())
            updated["ordinaryUsageAllowed"] = True
            updated["rateLimitsByLimitId"]["active"]["primary"]["usedPercent"] = mode["after_reset"]
            path.write_text(json.dumps(updated))
        if mode.get("turn_change"):
            path = root / "rollout-fixture.jsonl"
            path.write_text(path.read_text().replace('"turn"', '"next-turn"'))
        if mode.get("block_pool"):
            path = root / "limits.json"
            updated = json.loads(path.read_text())
            updated["rateLimitsByLimitId"]["active"]["rateLimitReachedType"] = "rate_limit_reached"
            path.write_text(json.dumps(updated))
        if mode.get("drop"):
            sys.exit(1)
        result = {"outcome": mode.get("outcome", "reset")}
    else:
        raise AssertionError(method)
    print(json.dumps({"id": req["id"], "result": result}), flush=True)
''')
        self.server.chmod(0o700)
        pid = os.getpid()
        self.checked = {"scope": {"provider": "codex", "executable": str(self.server), "env": self.env,
                                  "files": [], "stamp": runtime.digest([])}, "hint": "codex",
                        "process": {"pid": pid, "executable": runtime.process_executable(pid), "argv": ["codex"]},
                        "start": runtime.process_start(pid)}
        self.world = desktop.World({"key": "server", "lifetime": "instance"}, {"panes": []}, {})
        self.seat("home", "lantern", "claude", os.getppid())
        self.world.terminals["home"]["labels"] = {"lantern.desktop": "home"}
        field.write_json(self.state / "home.json", {"terminal": "home", "instance": desktop.instance_id(self.state)})
        for number in ("1", "2"):
            self.seat("lead" + number, "space" + number, "claude", os.getppid())
            self.seat("seat" + number, "space" + number, "codex", pid)
        self.apply(patch.object(desktop, "read_world", return_value=self.world))
        self.apply(patch.object(usage, "inspect_process", return_value=self.checked))
        self.log = self.root / "rollout-fixture.jsonl"
        self.apply(patch.object(resets, "rollout_path", return_value=self.log))
        self.refill = int(time.time()) + 3600
        self.write_limits()
        self.turn(spent=True)

    def apply(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def grant(self, cap):
        # These cases exercise early resets between 1% and 10% left, so they pin
        # the threshold rather than use the default.
        self.settings.write_text(json.dumps({"switch_below": 10, "usage_resets": {"max_per_run": cap}}))

    def seat(self, name, space, app, pid):
        self.world.view["panes"].append({"terminal_id": name, "workspace_id": space, "pane_id": name, "agent": app})
        self.world.terminals[name] = {"state": "live", "created_ms": 12, "pid": pid, "cwd": str(self.root),
                                      "status": {"app": app, "state": "done"},
                                      "foreground": {"pid": pid, "argv": [app], "cwd": str(self.root)}}

    def write_limits(self, used=100, ordinary=False, refill=None, duration=10080, reached=None, controlled=False,
                     account="fixture", credits=None):
        active = {"normalModelSlug": "model", "primary": {"usedPercent": used, "windowDurationMins": duration,
                                                           "resetsAt": refill or self.refill},
                  "rateLimitReachedType": reached, "spendControlReached": controlled}
        other = {"normalModelSlug": "other", "primary": {"usedPercent": 100, "windowDurationMins": 10080,
                                                          "resetsAt": self.refill}}
        value = {"accountId": account, "ordinaryUsageAllowed": ordinary,
                 "rateLimitsByLimitId": {"active": active, "codex": other},
                 "rateLimitResetCredits": {"availableCount": 2, "credits": credits}}
        (self.root / "limits.json").write_text(json.dumps(value))

    def turn(self, spent, complete=True, next_model=None, turn_id="turn"):
        def row(kind, **data):
            return {"type": "event_msg", "payload": {"type": kind, "turn_id": turn_id, **data}}
        rows = [row("task_started"), {"type": "turn_context", "payload": {
            "turn_id": turn_id, "model": "model", "cwd": str(self.root)}}]
        if complete:
            error = {"codex_error_info": "usage_limit_exceeded"} if spent else None
            rows.append(row("task_complete", error=error))
        if next_model:
            rows.append(row("thread_settings_applied", thread_settings={
                "model": next_model, "model_provider_id": "openai", "cwd": str(self.root)}))
        self.log.write_text("".join(json.dumps(entry) + "\n" for entry in rows))

    def run_cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = resets.main(args)
        if code:
            return {"outcome": "refused", "error": err.getvalue()}
        return json.loads(out.getvalue())

    def register(self, number="1"):
        self.assertEqual(self.run_cli("register", "--team", "team", "--space", "space" + number,
                                      "--lead", "lead" + number, "--seat", "seat" + number)["outcome"], "registered")

    def attempt(self, stage="spent", *extra):
        return self.run_cli("consume", "--seat", "seat1", "--stage", stage, *extra)

    def calls(self):
        return [json.loads(line) for line in self.rpc.read_text().splitlines()] if self.rpc.exists() else []

    def clean_pushed_boundary(self):
        self.worktree = self.root / "assigned"
        self.worktree.mkdir()
        git = ["git", "-C", str(self.worktree)]
        for args in (["init", "-q"], ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                                      "commit", "-q", "--allow-empty", "-m", "Handoff"],
                     ["update-ref", "refs/remotes/origin/fixture", "HEAD"],
                     ["config", "remote.origin.url", str(self.worktree)],
                     ["config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"]):
            subprocess.run(git + args, check=True, capture_output=True)
        branch = subprocess.check_output(git + ["branch", "--show-current"], text=True).strip()
        subprocess.run(git + ["config", f"branch.{branch}.remote", "origin"], check=True)
        subprocess.run(git + ["config", f"branch.{branch}.merge", "refs/heads/fixture"], check=True)

    def early_attempt(self, seat="seat1"):
        return self.run_cli("consume", "--seat", seat, "--stage", "low", "--worktree", str(self.worktree),
                            "--reason", "Next packet uses 12%")

    def test_fractional_remaining_at_switch_threshold_is_not_low(self):
        pool = {"primary": {"usedPercent": 99.9, "windowMinutes": 300, "resetsAt": self.refill}}
        self.assertIsNone(resets.limiting_window(pool, "low", 0.1, time.time()))
        pool["primary"]["usedPercent"] = 99.91
        self.assertIsNotNone(resets.limiting_window(pool, "low", 0.1, time.time()))

        pool["primary"]["usedPercent"] = 99.8999996
        self.assertIsNone(resets.limiting_window(pool, "low", 0.1000002, time.time()))
        pool["primary"]["usedPercent"] = 99.9000004
        self.assertIsNotNone(resets.limiting_window(pool, "low", 0.0999998, time.time()))

    def test_unchanged_fractional_usage_does_not_recover_a_saved_low_reset(self):
        intent = {"stage": "low", "status": "pending", "window": "primary", "remaining": 100 - 99.9}
        pool = {"primary": {"usedPercent": 99.9}}
        self.assertFalse(resets.recovered(intent, {"ordinaryUsageAllowed": True}, pool))

    def successor(self, team="beta"):
        if team == "beta":
            self.settings.with_name("beta.json").write_text("{}")
        self.seat("nextlead", "space1", "claude", os.getppid())
        self.seat("nextseat", "space1", "codex", os.getpid())
        return ("register", "--team", team, "--space", "space1", "--lead", "nextlead", "--seat", "nextseat")

    def retire(self, address, *, closed):
        self.world.view["panes"] = [row for row in self.world.view["panes"] if row["terminal_id"] != address]
        if closed:
            del self.world.terminals[address]
        else:
            self.world.terminals[address]["state"] = "finished"

    def test_new_team_can_register_only_after_last_live_terminal_finishes(self):
        self.register()
        args = self.successor()
        for address in ("lead1", "seat1"):
            self.assertEqual(self.run_cli(*args)["outcome"], "refused")
            self.retire(address, closed=False)
        result = self.run_cli(*args)
        self.assertEqual(result["outcome"], "registered", result)

    def test_restarting_same_team_gets_a_new_cap_only_after_all_seats_are_replaced(self):
        self.register()
        self.assertEqual(self.attempt()["outcome"], "reset")
        self.write_limits(refill=self.refill + 10080 * 60)
        self.world.terminals["lead1"]["created_ms"] += 1
        self.register()
        self.assertEqual(self.attempt()["outcome"], "cap_reached")
        for address in ("lead1", "seat1"):
            self.world.terminals[address]["created_ms"] += 1
        self.register()
        self.assertEqual(self.attempt()["outcome"], "reset")
        self.assertEqual(len(self.calls()), 2)

    def test_returning_live_roster_keeps_its_cap_after_failed_handoff(self):
        self.register()
        self.assertEqual(self.attempt()["outcome"], "reset")
        self.assertEqual(self.run_cli(*self.successor("team"))["outcome"], "registered")
        self.write_limits(refill=self.refill + 10080 * 60)
        self.assertEqual(self.attempt()["outcome"], "refused")
        for address in ("nextlead", "nextseat"):
            self.retire(address, closed=True)
        self.register()
        self.assertEqual(self.attempt()["outcome"], "cap_reached")
        self.assertEqual(len(self.calls()), 1)

    def test_revised_roster_can_observe_recovery_but_not_replay_or_resume_a_lost_reply(self):
        self.register()
        self.mode.write_text('{"drop":true}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        self.assertEqual(self.run_cli(*self.successor("team"))["outcome"], "registered")
        consume = ("consume", "--seat", "nextseat", "--stage", "spent")
        self.assertEqual(self.run_cli(*consume)["outcome"], "pending")
        self.write_limits(used=10, ordinary=True)
        result = self.run_cli(*consume)
        self.assertEqual(result["outcome"], "restored")
        self.assertFalse(result["resume"])
        self.assertEqual(len(self.calls()), 1)

    def test_closed_teams_lost_reply_blocks_successor_until_window_rolls(self):
        self.register()
        self.mode.write_text('{"drop":true}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        args = self.successor()
        for address in ("lead1", "seat1"):
            self.assertEqual(self.run_cli(*args)["outcome"], "refused")
            self.retire(address, closed=True)
        self.register("2")
        peer = self.run_cli("consume", "--seat", "seat2", "--stage", "spent")
        self.assertEqual(peer["outcome"], "pending")
        self.assertEqual(self.run_cli(*args)["outcome"], "registered")
        self.mode.write_text("{}")
        self.turn(spent=True, turn_id="next-turn")
        consume = ("consume", "--seat", "nextseat", "--stage", "spent")
        for _ in range(2):
            result = self.run_cli(*consume)
            self.assertEqual(result["outcome"], "pending")
            self.assertTrue(result["reservation_kept"])
            self.assertFalse(result["resume"])
        self.write_limits(refill=self.refill + 10080 * 60)
        self.assertEqual(self.run_cli(*consume)["outcome"], "expired")
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.run_cli(*consume)["outcome"], "reset")
        self.assertEqual(len(self.calls()), 2)
        self.assertNotEqual(*self.calls())

    def test_team_without_reset_settings_grants_one_reset_below_one_percent(self):
        self.settings.write_text("{}")
        grant = resets.team_grant(self.settings)
        self.assertEqual((grant["cap"], grant["threshold"]), (1, 1))
        self.grant(0)
        self.assertEqual(resets.team_grant(self.settings)["cap"], 0)
        self.grant(1)
        self.register()
        self.settings.unlink()
        self.assertNotEqual(self.attempt()["outcome"], "reset")
        self.assertEqual(self.calls(), [])

    def test_live_report_and_premature_or_unverified_attempts_never_send(self):
        self.assertEqual(self.attempt()["outcome"], "refused")
        self.register()
        self.world.terminals["seat1"]["status"]["state"] = "working"
        self.assertEqual(self.attempt()["outcome"], "refused")
        self.world.terminals["seat1"]["status"]["state"] = "done"
        self.turn(spent=False)
        self.assertEqual(self.attempt()["outcome"], "refused")
        self.turn(spent=True, next_model="other")
        self.assertEqual(self.attempt()["outcome"], "refused")
        self.turn(spent=False)
        self.clean_pushed_boundary()
        self.write_limits(used=90, ordinary=True)
        self.assertEqual(self.early_attempt()["outcome"], "window_not_limiting")
        self.turn(spent=True)
        self.write_limits(refill=int(time.time()) + 900)
        self.assertEqual(self.attempt()["outcome"], "wait")
        for options in ({"controlled": True}, {"reached": "workspace_owner_credits_depleted"}):
            self.write_limits(**options)
            self.assertEqual(self.attempt()["outcome"], "non_resettable")
        self.write_limits(duration=300)
        self.assertEqual(self.attempt()["outcome"], "fallback_first")
        result = self.run_cli("status", "--seat", "seat1")
        self.assertEqual(result["saved_resets"], {"count": 2, "expires_at": None, "expiry_known": False})
        self.assertEqual(self.calls(), [])

    def test_account_swap_and_foreign_lead_are_refused(self):
        self.register()
        self.mode.write_text('{"switch":true}')
        self.assertIn("account changed", self.attempt()["error"])
        self.mode.write_text("{}")
        self.write_limits(refill=int(time.time()) + 900)
        self.assertEqual(self.attempt()["outcome"], "wait")
        self.write_limits(account="different")
        self.assertIn("different Codex account", self.attempt()["error"])
        self.world.terminals["lead1"]["foreground"]["pid"] = os.getpid()
        self.assertEqual(self.attempt()["outcome"], "refused")
        self.assertEqual(self.calls(), [])

    def test_two_runs_share_window_and_one_claim(self):
        self.register("1")
        self.register("2")
        def attempt(number):
            args = resets.argparse.Namespace(seat="seat" + number, stage="spent")
            path = resets.run_path(self.db, self.world, "space" + number)
            with sources.codex_session(self.checked["scope"], time.monotonic() + 15, threading.Event()) as request:
                reading, _ = sources.codex_limits(request)
                return resets.consume(request, self.world, self.checked, args, self.db, path, reading, {})
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = {result["outcome"] for result in executor.map(attempt, ("1", "2"))}
        self.assertEqual(outcomes, {"reset", "already_attempted"})
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(set(self.calls()[0]), {"idempotencyKey"})

    def test_lost_reply_retries_same_key_and_null_permission_cannot_resume(self):
        self.register()
        self.mode.write_text('{"drop":true}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        self.mode.write_text('{"outcome":"alreadyRedeemed","post_null":true}')
        result = self.attempt()
        self.assertEqual(result["outcome"], "alreadyRedeemed")
        self.assertFalse(result["resume"])
        self.assertIsNone(result["ordinary_usage_allowed"])
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.calls()[0], self.calls()[1])

    def test_lost_reply_recovery_does_not_resume_new_turn(self):
        self.register()
        self.mode.write_text('{"after_reset":10,"drop":true}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        self.turn(spent=True, turn_id="new-turn")
        result = self.attempt()
        self.assertEqual(result["outcome"], "restored")
        self.assertFalse(result["resume"])
        self.assertEqual(len(self.calls()), 1)

    def test_turn_changed_during_reset_keeps_debit_without_resume(self):
        self.register()
        self.mode.write_text('{"after_reset":10,"turn_change":true}')
        result = self.attempt()
        self.assertTrue(result["reset_used"])
        self.assertFalse(result["resume"])
        self.assertEqual(len(self.calls()), 1)

    def test_low_permission_cannot_override_blocked_pool(self):
        self.register()
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=95, ordinary=True, reached="rate_limit_reached")
        self.assertFalse(self.early_attempt()["resume"])
        self.assertFalse(self.calls())
        self.write_limits(used=95, ordinary=True)
        self.mode.write_text('{"after_reset":10,"block_pool":true,"outcome":"nothingToReset"}')
        self.assertFalse(self.early_attempt()["resume"])
        self.assertEqual(len(self.calls()), 1)

    def test_pending_recovery_cannot_authorize_another_worktree(self):
        self.register()
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=95, ordinary=True)
        self.mode.write_text('{"drop":true,"after_reset":5}')
        self.assertEqual(self.early_attempt()["outcome"], "pending")
        self.worktree = self.root
        result = self.early_attempt()
        self.assertEqual(result["outcome"], "restored")
        self.assertFalse(result["resume"])
        self.assertEqual(len(self.calls()), 1)

    def test_replacement_lead_cannot_resume_an_old_debit(self):
        self.register()
        self.mode.write_text('{"drop":true,"after_reset":5}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        self.world.terminals["lead1"]["created_ms"] += 1
        self.register()
        self.assertFalse(self.attempt()["resume"])
        self.assertFalse(self.attempt()["resume"])
        self.assertEqual(len(self.calls()), 1)

    def test_pool_block_retains_pending_debit(self):
        self.grant(2)
        self.register()
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=95, ordinary=True)
        self.mode.write_text('{"drop":true,"block_pool":true,"after_reset":94}')
        self.assertEqual(self.early_attempt()["outcome"], "pending")
        self.assertFalse(self.early_attempt()["resume"])
        self.write_limits(used=94, ordinary=True)
        self.assertEqual(self.early_attempt()["outcome"], "restored")
        self.assertEqual(len(self.calls()), 1)

    def test_rolled_window_closes_lost_reply_without_freeing_its_reservation(self):
        self.register()
        self.mode.write_text('{"drop":true}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        self.mode.write_text("{}")
        self.write_limits(refill=self.refill + 10080 * 60)
        self.assertEqual(self.attempt()["outcome"], "expired")
        self.assertEqual(self.attempt()["outcome"], "cap_reached")
        self.assertEqual(len(self.calls()), 1)

    def test_recovery_starts_a_new_episode_under_the_same_weekly_refill(self):
        self.grant(2)
        self.register()
        self.mode.write_text('{"after_reset":20,"post_null":true}')
        self.assertFalse(self.attempt()["resume"])
        result = self.attempt()
        self.assertEqual(result["outcome"], "cleared")
        self.assertTrue(result["resume"])
        self.mode.write_text('{"after_reset":20}')
        self.write_limits(used=99, reached="rate_limit_reached")
        self.turn(spent=True, turn_id="second-turn")
        self.assertEqual(self.attempt()["outcome"], "reset")
        self.assertEqual(len(self.calls()), 2)
        self.assertNotEqual(*self.calls())

    def test_cross_run_retry_uses_the_original_seat_and_key(self):
        self.register("1")
        self.register("2")
        for seat in ("seat1", "seat2"):
            self.world.terminals[seat]["foreground"]["argv"].append(seat)

        def inspect(_, data):
            argv = data["foreground_processes"][0]["argv"]
            scope = dict(self.checked["scope"], env=dict(self.env, RESET_TEST_SEAT=argv[1]))
            return dict(self.checked, process=dict(self.checked["process"], argv=argv), scope=scope)

        with patch.object(usage, "inspect_process", side_effect=inspect):
            self.mode.write_text('{"drop":true}')
            self.assertEqual(self.attempt()["outcome"], "pending")
            self.mode.write_text('{"outcome":"alreadyRedeemed","after_reset":30}')
            result = self.run_cli("consume", "--seat", "seat2", "--stage", "spent")
        self.assertEqual(result["outcome"], "alreadyRedeemed")
        self.assertEqual(result["settled_seat"], "seat1")
        self.assertFalse(result["resume"])
        self.assertEqual(self.calls()[0], self.calls()[1])
        self.assertEqual((self.root / "scopes.log").read_text().splitlines(), ["seat1", "seat1"])

    def test_peer_server_leaves_the_original_key_pending(self):
        self.register("1")
        self.mode.write_text('{"drop":true}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        original = self.world.server.copy()
        self.world.server.update(key="peer", lifetime="peer-instance")
        self.register("2")
        result = self.run_cli("consume", "--seat", "seat2", "--stage", "spent")
        self.assertEqual(result["outcome"], "pending")
        self.assertNotIn("settled_seat", result)
        self.assertEqual(len(self.calls()), 1)
        self.world.server.update(original)
        self.mode.write_text('{"outcome":"alreadyRedeemed","after_reset":30}')
        self.assertEqual(self.attempt()["outcome"], "alreadyRedeemed")
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(*self.calls())

    def test_peer_server_can_expire_a_pending_key_after_refill(self):
        self.register("1")
        self.mode.write_text('{"drop":true}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        self.world.server.update(key="peer", lifetime="peer-instance")
        self.register("2")
        with patch.object(resets.time, "time", return_value=self.refill + 1):
            result = self.run_cli("consume", "--seat", "seat2", "--stage", "spent")
        self.assertEqual(result["outcome"], "expired")
        self.assertEqual(len(self.calls()), 1)

    def test_lower_cap_closes_pending_without_blocking_a_later_attempt(self):
        self.register()
        self.mode.write_text('{"drop":true}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        self.grant(0)
        self.assertEqual(self.attempt()["outcome"], "void")
        self.assertEqual(len(self.calls()), 1)
        self.grant(2)
        self.mode.write_text("{}")
        self.assertEqual(self.attempt()["outcome"], "reset")
        self.assertEqual(len(self.calls()), 2)
        self.assertNotEqual(*self.calls())

    def test_near_refill_closes_pending_and_then_waits(self):
        self.register()
        self.mode.write_text('{"drop":true}')
        self.assertEqual(self.attempt()["outcome"], "pending")
        self.settings.write_text('{"switch_below":10,"usage_resets":{"max_per_run":1,"wait_horizon":90}}')
        self.assertEqual(self.attempt()["outcome"], "void")
        self.assertEqual(self.attempt()["outcome"], "wait")
        self.assertEqual(len(self.calls()), 1)

    def test_early_reset_requires_the_assigned_clean_worktree(self):
        self.register()
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=95, ordinary=True)
        with self.assertRaises(SystemExit) as refused:
            self.attempt("low", "--reason", "Next packet uses 12%")
        self.assertEqual(refused.exception.code, 2)
        (self.worktree / "untracked").touch()
        self.assertEqual(self.early_attempt()["outcome"], "refused")
        self.assertEqual(self.calls(), [])

    def test_early_reset_without_quota_improvement_cannot_resume(self):
        self.register()
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=95, ordinary=True)
        self.mode.write_text('{"after_reset":95}')
        result = self.early_attempt()
        self.assertEqual(result["outcome"], "reset")
        self.assertTrue(result["ordinary_usage_allowed"])
        self.assertFalse(result["resume"])

    def test_early_reset_with_quota_improvement_resumes(self):
        self.register()
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=95, ordinary=True)
        self.mode.write_text('{"after_reset":94}')
        result = self.early_attempt()
        self.assertEqual(result["outcome"], "reset")
        self.assertTrue(result["resume"])
        self.assertEqual(self.early_attempt()["outcome"], "already_attempted")
        self.assertEqual(len(self.calls()), 1)

    def test_low_recovery_below_threshold_blocks_another_seat(self):
        self.register("1")
        self.register("2")
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=95, ordinary=True)
        self.mode.write_text('{"after_reset":94}')
        self.assertTrue(self.early_attempt()["resume"])
        self.turn(spent=False, turn_id="peer-turn")
        self.assertEqual(self.early_attempt("seat2")["outcome"], "already_attempted")
        self.assertEqual(len(self.calls()), 1)

    def test_spent_reset_without_confirmed_recovery_blocks_a_low_attempt(self):
        self.register("1")
        self.register("2")
        self.clean_pushed_boundary()
        self.write_limits(reached="rate_limit_reached")
        self.mode.write_text('{"after_reset":94}')
        spent = self.attempt()
        self.assertEqual(spent["outcome"], "reset")
        self.assertFalse(spent["resume"])
        self.assertEqual(len(self.calls()), 1)
        self.turn(spent=False, turn_id="peer-turn")
        self.write_limits(used=94, ordinary=True)
        self.assertEqual(self.early_attempt("seat2")["outcome"], "already_attempted")
        self.assertEqual(len(self.calls()), 1)

    def test_low_recovery_above_threshold_allows_another_low_episode(self):
        self.grant(2)
        self.register()
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=95, ordinary=True)
        self.mode.write_text('{"after_reset":85}')
        self.assertTrue(self.early_attempt()["resume"])
        self.write_limits(used=95, ordinary=True)
        result = self.early_attempt()
        self.assertEqual(result["outcome"], "reset")
        self.assertTrue(result["resume"])
        self.assertEqual(len(self.calls()), 2)
        self.assertNotEqual(*self.calls())

    def test_fractional_recovery_to_threshold_allows_a_new_drop(self):
        self.settings.write_text('{"switch_below":0.1,"usage_resets":{"max_per_run":2}}')
        self.register()
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=99.91, ordinary=True)
        self.mode.write_text('{"after_reset":99.9}')
        self.assertTrue(self.early_attempt()["resume"])
        self.write_limits(used=99.9000004, ordinary=True)
        self.assertEqual(self.early_attempt()["outcome"], "reset")
        self.assertEqual(len(self.calls()), 2)

    def test_spent_reset_cannot_resume_while_backend_still_reports_limit(self):
        self.register()
        self.write_limits(reached="rate_limit_reached")
        self.mode.write_text('{"after_reset":85}')
        result = self.attempt()
        self.assertEqual(result["outcome"], "reset")
        self.assertTrue(result["ordinary_usage_allowed"])
        self.assertFalse(result["resume"])

    def test_spent_uses_per_pool_codex_reading_over_top_level_mirror(self):
        self.register()
        path = self.root / "limits.json"
        value = json.loads(path.read_text())
        pool = value["rateLimitsByLimitId"].pop("active")
        pool.pop("normalModelSlug")
        value["rateLimitsByLimitId"]["codex"] = pool
        value["rateLimits"] = {"limitId": "codex", "spendControlReached": True, "primary": pool["primary"]}
        path.write_text(json.dumps(value))
        self.assertEqual(self.attempt()["outcome"], "reset")
        self.assertEqual(len(self.calls()), 1)

    def test_early_nothing_to_reset_counts_and_spent_needs_a_free_slot(self):
        self.register()
        self.clean_pushed_boundary()
        self.turn(spent=False)
        self.write_limits(used=95, ordinary=True, credits=[{"status": "available", "expiresAt": self.refill}])
        self.mode.write_text('{"outcome":"nothingToReset"}')
        result = self.early_attempt()
        self.assertTrue(result["reservation_kept"])
        self.assertTrue(result["resume"])
        self.assertFalse(result["saved_resets"]["expiry_known"])
        self.turn(spent=True)
        self.write_limits()
        self.assertEqual(self.attempt()["outcome"], "cap_reached")
        self.assertEqual(len(self.calls()), 1)
        self.grant(2)
        self.mode.write_text('{"outcome":"noCredit"}')
        self.assertFalse(self.attempt()["reservation_kept"])
        self.assertEqual(len(self.calls()), 2)
        self.assertNotEqual(self.calls()[0], self.calls()[1])


class TeamClaudeTests(unittest.TestCase):
    def test_pool_rows_and_footer_for_failed_and_empty_reads(self):
        scope = self.scope()
        codex = sources.configured_teamclaude_codex_scope(scope)
        empty = sources.parse_teamclaude_codex({"accounts": []}, codex, time.time())
        for state, token in (("Last update failed", "failed"), ("Sign in required", "denied"),
                             ("Measured", "Source"), ("Reading usage", "Source")):
            with self.subTest(state=state):
                row = dict(empty, state=state) if state == "Measured" else {"provider": "teamclaude_codex", "state": state}
                snapshot = {"rows": [{"provider": "teamclaude", "state": "Measured", "windows": []}, row]}
                output = usage.render(snapshot, width=45)
                table, footer = output.strip().split("\n\n")
                self.assertEqual([line.split()[:2] for line in table.splitlines()[2:]], [["TC", "pool"], ["TC", "Codex"]])
                self.assertEqual(len(footer.splitlines()), 1)
                self.assertIn(token, footer)
                self.assertIn("TeamClaude", footer)
        rows = [{"provider": "teamclaude", "state": "Reading usage"},
                {"provider": "teamclaude_codex", "state": "Reading usage"}]
        self.assertNotIn("Widen pane", usage.render({"rows": rows}, width=30))
        self.assertIn("Widen pane", usage.render({"rows": rows + [{"provider": "grok", "state": "Reading usage"}]}, width=30))

    def test_restart_keeps_prior_pool_rows_then_reports_failed_read(self):
        env = {"LANTERN_TEAMCLAUDE_URL": "https://proxy.example.com", "LANTERN_TEAMCLAUDE_API_KEY": "key"}
        for legacy in (False, True):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True):
                root = Path(tmp); server = {"key": "server", "lifetime": "one"}
                pool = sources.configured_teamclaude_scope(env)
                codex = sources.configured_teamclaude_codex_scope(pool)
                original = usage.Collector(root / "state", root / "shared", "herdr", server)
                original.validated = True
                original.bindings = {scope["key"]: {"scope": scope, "tabs": set()} for scope in (pool, codex)}
                original.write(); original.close()
                if legacy:
                    path = root / "shared" / "snapshot.json"
                    snapshot = json.loads(path.read_text()); snapshot.pop("membership")
                    snapshot["rows"] = [row for row in snapshot["rows"] if row["provider"] == "teamclaude"]
                    path.write_text(json.dumps(snapshot))
                collector = usage.Collector(root / "state", root / "shared", "herdr", server)
                self.addCleanup(collector.close)
                output = usage.render(collector.write())
                self.assertIn("Source", output)
                self.assertNotIn("failed", output)
                with patch.object(runtime, "server_identity", return_value=server), \
                     patch.object(field, "snapshot", return_value=([], [], [])), \
                     patch.object(sources, "configured_fugu_scope", return_value=None):
                    collector.scan()
                failed = Future(); failed.set_exception(sources.SourceError("Sign in required"))
                collector.pending[codex["key"]] = (failed, collector.generation(collector.bindings[codex["key"]]))
                collector.drain()
                row = next(row for row in collector.write()["rows"] if row["provider"] == "teamclaude_codex")
                self.assertEqual(row["state"], "Sign in required")

    def test_opted_in_pool_keeps_native_and_pinned_rows(self):
        env = {"LANTERN_TEAMCLAUDE_URL": "https://proxy.example.com", "LANTERN_TEAMCLAUDE_API_KEY": "key"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True):
            root = Path(tmp); server = {"key": "fixture", "lifetime": "one"}
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            self.addCleanup(collector.close)
            tabs = [{"tab_id": name} for name in ("a", "b", "c", "d")]
            agents = [{"agent": agent, "tab_id": tab, "pane_id": tab, "agent_status": "done"}
                      for agent, tab in (("claude", "a"), ("codex", "b"), ("codex", "c"), ("codex", "d"))]
            scopes = {"a": {"key": "native-claude", "provider": "claude"},
                      "b": {"key": "native-codex", "provider": "codex"},
                      "c": {"key": "fugu", "provider": "fugu"}}
            def verify(_binary, _provider, agent, *_):
                if agent["pane_id"] == "d":
                    raise sources.SourceError("Account unknown")
                return scopes[agent["pane_id"]]

            pinned = {"key": "pinned-claude", "provider": "claude"}
            field.write_json(collector.shared / "usage-preferences.json", {"pinned_providers": ["claude"]})
            with patch.object(runtime, "server_identity", return_value=server), \
                    patch.object(field, "snapshot", return_value=(tabs, agents, [])), \
                    patch.object(usage, "verified_scope", side_effect=verify), \
                    patch.object(usage.shutil, "which", return_value="/usr/bin/claude"), \
                    patch.object(sources, "scope_for", return_value=pinned), \
                    patch.object(sources, "configured_fugu_scope", return_value=scopes["c"]):
                collector.scan()
                rows = collector.write()["rows"]
                self.assertEqual({row["provider"] for row in rows}, {"claude", "codex", "teamclaude", "teamclaude_codex", "fugu"})
                self.assertIn("native-codex", collector.bindings)
                self.assertIn("fugu", collector.bindings)
                self.assertEqual(collector.notices[("codex", "Account unknown")], {"d"})
                now = 1800000000
                collector.cache["native-codex"] = {"state": "Measured", "result": dict(
                    measured(), resets={"count": 2, "expiry_known": True, "expires_at": None})}
                self.assertNotIn(("claude", sources.CODEXBAR_WINDOWS), collector.notices)
                self.assertIn("native-claude", collector.bindings)
                self.assertIn("pinned-claude", collector.bindings)
                collector.cache["native-claude"] = {"state": "Measured", "result": {
                    "provider": "claude", "account": "native-claude", "observed_at": now,
                    "windows": [{"scope": "model", "label": "Sonnet", "minutes": 10080, "remaining": 27}]}}
                output = usage.render(collector.write(), now=now, width=88)
                for name in ("Claude", "OpenAI", "TC pool", "TC Codex"):
                    self.assertRegex(output, rf"(?m)^{name} +[^:]+$")
                self.assertRegex(output, r"(?m)^OpenAI .*\s2  --$")
                self.assertIn("Claude Sonnet: 27%", output)

    def test_pool_configuration_error_does_not_create_an_excluded_claude_row(self):
        env = {"LANTERN_TEAMCLAUDE_URL": "https://proxy.example.com"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True):
            root = Path(tmp); server = {"key": "fixture", "lifetime": "one"}
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            self.addCleanup(collector.close)
            with patch.object(runtime, "server_identity", return_value=server), \
                    patch.object(field, "snapshot", return_value=([], [], [])):
                field.write_json(collector.shared / "usage-preferences.json", {"excluded_providers": ["claude"]})
                collector.scan()
                snapshot = collector.write()
                self.assertEqual({row["provider"] for row in snapshot["rows"]}, {"teamclaude_codex"})
                self.assertIn("TeamClaude API key missing", usage.render(snapshot))
                field.write_json(collector.shared / "usage-preferences.json", {"excluded_providers": ["teamclaude"]})
                collector.scan()
                self.assertEqual(collector.write()["rows"], [])

    def test_pool_stale_footer_for_age_failed_read_and_expired_reset(self):
        now = 1800000000
        pool = self.scope()
        codex = sources.configured_teamclaude_codex_scope(pool)
        claude = sources.parse_teamclaude({"accounts": [{"type": "oauth", "tier": {"weight": 1},
                "buckets": {"fiveHour": {"utilization": .101}}}]}, pool, now - 121)
        codex_row = sources.parse_teamclaude_codex({"accounts": [
            {"type": "oauth", "provider": "codex", "quota": {"unified7d": .8, "unified7dReset": (now + 3600) * 1000}},
            {"type": "oauth", "provider": "codex", "quota": {"unified7d": .1, "unified7dReset": (now - 1) * 1000}}]}, codex, now - 30)
        failed_row = sources.parse_teamclaude_codex({"accounts": [
            {"type": "oauth", "provider": "codex", "quota": {"unified7d": .6}}]}, codex, now)
        cases = [([dict(claude, state="Measured"), {"provider": "teamclaude_codex", "state": state}], (token,), "89.9%*")
                 for state, token in (("Last update failed", "failed"), ("Sign in required", "denied"))]
        cases += [([dict(failed_row, state="Last update failed")], ("failed",), "40%*"),
                  ([dict(failed_row, state="Last update failed"),
                    {"provider": "teamclaude", "state": "Sign in required"}], ("failed", "denied"), "40%*"),
                  ([dict(claude, state="Measured")], (), "89.9%*"),
                  ([claude], (), "89.9%*"),
                  ([dict(codex_row, state="Measured")], (), "55%*")]
        for rows, tokens, value in cases:
            with self.subTest(tokens=tokens, value=value):
                output = usage.render({"rows": rows}, now=now, width=45)
                table, footer = output.strip().split("\n\n")
                self.assertIn(value, table)
                self.assertEqual(len(footer.splitlines()), 1)
                self.assertIn("stale", footer)
                self.assertIn("*", footer)
                if tokens:
                    for token in tokens:
                        self.assertIn(token, footer)
                else:
                    self.assertNotRegex(footer, r"failed|denied")
                self.assertNotIn("Waiting for fresh limits", output)

    def test_two_fractional_percentages_keep_stale_asterisks_at_21_columns(self):
        now = 1800000000
        row = {"provider": "teamclaude_codex", "state": "Measured", "observed_at": now - 121,
               "windows": [{"minutes": minutes, "remaining": 89.9} for minutes in (300, 10080)]}
        output = usage.render({"rows": [row]}, now=now, width=21)
        self.assertTrue(any(line.count("89.9%*") == 2 for line in output.splitlines()), output)
        self.assertTrue(all(len(line) <= 21 for line in output.splitlines()), output)

    def test_routed_codex_tabs_can_join_and_leave_during_a_pool_read(self):
        env = {"LANTERN_TEAMCLAUDE_URL": "https://proxy.example.com", "LANTERN_TEAMCLAUDE_API_KEY": "key"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True):
            root = Path(tmp); server = {"key": "server", "lifetime": "one"}
            scope = sources.configured_teamclaude_codex_scope(sources.configured_teamclaude_scope(env))
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            self.addCleanup(collector.close)
            tabs = []
            agent = {"agent": "codex", "tab_id": "a", "pane_id": "p", "agent_status": "done"}
            with patch.object(runtime, "server_identity", return_value=server), \
                    patch.object(field, "snapshot", return_value=(tabs, [agent], [])), \
                    patch.object(usage, "verified_scope", return_value=scope), \
                    patch.object(sources, "configured_fugu_scope", return_value=None):
                collector.scan()
                for tab_ids, used, remaining in ((["a"], .6, 40), ([], .4, 60)):
                    with self.subTest(tabs=tab_ids):
                        future = Future()
                        collector.pending[scope["key"]] = future, collector.generation(collector.bindings[scope["key"]])
                        tabs[:] = [{"tab_id": tab} for tab in tab_ids]
                        collector.scan()
                        payload = {"accounts": [{"type": "oauth", "provider": "codex", "quota": {"unified7d": used}}]}
                        future.set_result(sources.parse_teamclaude_codex(payload, scope, time.time()))
                        collector.drain()
                        snapshot = collector.write()
                        row = next(row for row in snapshot["rows"] if row["provider"] == "teamclaude_codex")
                        self.assertEqual(row["tabs"], len(tab_ids))
                        self.assertEqual(row["windows"][0]["remaining"], remaining)
                        self.assertIn({"provider": "teamclaude_codex", "tabs": tab_ids}, snapshot["membership"])
                        self.assertNotIn("codex", {item["provider"] for item in snapshot["rows"]})

    def test_pool_rows_preserve_native_layout_and_stale_reset_credits(self):
        now = 1800000000
        native_claude = {"provider": "claude", "state": "Measured", "observed_at": now,
                         "windows": [{"id": "secondary", "minutes": 10080, "remaining": 54.3,
                                      "scope": "service", "reset_at": now + 3600}]}
        native_codex = dict(measured(), observed_at=now,
                            resets={"count": 2, "expiry_known": True, "expires_at": now + 3600})
        pools = [{"provider": provider, "state": "Last update failed", "observed_at": now,
                  "windows": [{"id": "week", "minutes": 10080, "remaining": 89.9}]}
                 for provider in ("teamclaude", "teamclaude_codex")]
        for width in (30, 32, 39, 45, 50, 68, 69, 80, 100):
            for state in ("Measured", "Last update failed"):
                with self.subTest(width=width, state=state):
                    rows = [native_claude, dict(native_codex, state=state)]
                    native = usage.render({"rows": rows}, now=now, width=width, zone=timezone.utc)
                    mixed = usage.render({"rows": rows + pools}, now=now, width=width, zone=timezone.utc)
                    table = native.rstrip().split("\n\n", 1)[0]
                    self.assertTrue(mixed.startswith(table + "\n"), mixed)
                    self.assertTrue(all(len(line) <= width for line in mixed.splitlines()), mixed)
                    if width >= 69:
                        self.assertIn("Resets", table.splitlines()[0])
                        openai = next(line for line in table.splitlines() if line.startswith("OpenAI"))
                        self.assertIn("--*" if state == "Last update failed" else "2  Jan 15", openai)

    def test_status_only_enabled_codex_subscriptions_and_known_windows(self):
        scope = sources.configured_teamclaude_codex_scope(sources.configured_teamclaude_scope({"LANTERN_TEAMCLAUDE_URL": "https://proxy.example.com", "LANTERN_TEAMCLAUDE_API_KEY": "key"}))
        payload = {"accounts": [
            {"name": "private-one", "type": "oauth", "provider": "codex", "quota": {"unified5h": 1, "unified7d": .6, "unified7dReset": 1800000000000}},
            {"name": "private-two", "type": "oauth", "provider": "codex", "quota": {"unified5h": .05, "unified7d": .2}},
            {"type": "apikey", "provider": "codex", "quota": {"unified7d": 1}},
            {"type": "oauth", "provider": "codex", "disabled": True, "quota": {"unified7d": 1}},
            {"type": "oauth", "provider": "anthropic", "quota": {"unified7d": 1}}]}
        result = sources.parse_teamclaude_codex(payload, scope, 1700000000)
        self.assertEqual([w["remaining"] for w in result["windows"]], [47.5, 60])
        self.assertEqual(result["windows"][1]["reset_at"], 1800000000)
        self.assertNotIn("private-", json.dumps(result))
        self.assertEqual(sources.parse_teamclaude_codex({"accounts": []}, scope, 0)["windows"], [])
        with self.assertRaises(sources.SourceError):
            sources.parse_teamclaude_codex({}, scope, 0)
        for quota in ({"unified5h": True, "unified7d": -1}, {"unified7d": "0.5"}, {"unified7d": 10**400}):
            with self.subTest(quota=quota):
                result = sources.parse_teamclaude_codex({"accounts": [{"type": "oauth", "provider": "codex", "quota": quota}]}, scope, 0)
                self.assertEqual(result["windows"], [])
        spent = sources.parse_teamclaude_codex({"accounts": [{"type": "oauth", "provider": "codex", "quota": {"unified7d": 1.1}}]}, scope, 0)
        self.assertEqual(spent["windows"][0]["remaining"], 0)

    @needs_tomllib
    def test_verified_seats_require_matching_origin_and_stable_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); pool = self.scope()
            codex = root / "codex"; codex.touch(); codex.chmod(0o755)
            config = root / "config.toml"
            config.write_text('model_provider = "custom"\n[model_providers.custom]\nbase_url = "https://proxy.example.com/backend-api/codex"\n')
            env = {"HOME": tmp, "CODEX_HOME": tmp}
            process = {"argv": ["codex"], "executable": str(codex), "started_ns": 2**63 - 1}
            scope = sources.scope_for("codex", process, env, pool)
            self.assertEqual(scope["provider"], "teamclaude")
            for options in (["-c", "model_provider=custom"], ["--config", "model_provider=custom"],
                            ["--config=model_provider=custom"]):
                with self.subTest(options=options):
                    routed = dict(process, argv=["codex", *options])
                    self.assertEqual(sources.scope_for("codex", routed, env, pool)["key"], scope["key"])
            process["argv"] += ["-c", 'model_provider="custom"']
            for suffix in ("/backend-api/codex/",):
                config.write_text(f'model_provider = "custom"\n[model_providers.custom]\nbase_url = "https://proxy.example.com{suffix}"\n')
                self.assertEqual(sources.scope_for("codex", process, env, pool)["key"], scope["key"])
            for url in ("https://proxy.example.com/v1", "https://other.example/backend-api/codex",
                        "https://proxy.example.com/backend-api/codex?x=1", "https://proxy.example.com/backend-api/codex#x",
                        "https://proxy.example.com/backend-api/codex?", "https://proxy.example.com/backend-api/codex#"):
                with self.subTest(url=url), self.assertRaises(sources.SourceError):
                    config.write_text(f'model_provider = "custom"\n[model_providers.custom]\nbase_url = "{url}"\n')
                    sources.scope_for("codex", process, env, pool)
            config.write_text('model_provider = "custom"\n[model_providers.custom]\nbase_url = "https://proxy.example.com/backend-api/codex"\n')
            for option in ('-cmodel_provider="other"', '-pother'):
                with self.subTest(option=option), self.assertRaises(sources.SourceError):
                    sources.scope_for("codex", dict(process, argv=["codex", option]), env, pool)
            for options in (["--remote", "ws://remote.example"], ["--remote=ws://remote.example"]):
                with self.subTest(options=options), self.assertRaises(sources.SourceError):
                    sources.scope_for("codex", dict(process, argv=["codex", *options]), env, pool)
            with self.assertRaises(sources.SourceError):
                sources.scope_for("codex", dict(process, argv=["codex", "-c", 'model_provider="custom\' ']), env, pool)
            config.write_text('model_provider = "custom"\n[model_providers.custom]\nbase_url = "https://other.example/v1"\n')
            with self.assertRaises(sources.SourceError):
                sources.scope_for("codex", process, env, pool)

    @needs_tomllib
    def test_codex_profiles_inherit_pool_url_through_deep_provider_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex = root / "codex"; codex.touch(); codex.chmod(0o755)
            config = root / "config.toml"
            nested = ".".join(["nested"] * 1100)
            config.write_text(
                'model_provider = "custom"\n[model_providers.custom]\n'
                'base_url = "https://proxy.example.com/backend-api/codex"\n'
                f'[model_providers.custom.{nested}]\nold = true\n'
                '[profiles.legacy.model_providers.custom]\nrequest_max_retries = 2\n'
                f'[profiles.legacy.model_providers.custom.{nested}]\nnew = true\n')
            (root / "modern.config.toml").write_text('[model_providers.custom]\nrequest_max_retries = 3\n'
                                                     f'[model_providers.custom.{nested}]\nnew = true\n')
            for profile in ("legacy", "modern"):
                with self.subTest(profile=profile):
                    process = {"argv": ["codex", "-p", profile], "executable": str(codex),
                               "started_ns": 2**63 - 1}
                    scope = sources.scope_for("codex", process, {"HOME": tmp, "CODEX_HOME": tmp}, self.scope())
                    self.assertEqual(scope["row"], "teamclaude_codex")

    @needs_tomllib
    def test_saved_codex_thread_commands_keep_native_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex = root / "codex"; codex.touch(); codex.chmod(0o755)
            (root / "config.toml").write_text('model_provider = "custom"\n[model_providers.custom]\n'
                                             'base_url = "https://proxy.example.com/backend-api/codex"\n')
            env = {"HOME": tmp, "CODEX_HOME": tmp}
            pool = self.scope()
            for command in (["resume", "--last"], ["fork", "thread"], ["exec", "resume", "thread"],
                            ["e", "fork", "thread"], ["agents"], ["exec", "--ignore-user-config"]):
                with self.subTest(command=command):
                    process = {"argv": ["codex", *command], "executable": str(codex), "started_ns": 2**63 - 1}
                    with self.assertRaises(sources.SourceError) as native:
                        sources.scope_for("codex", process, env)
                    with self.assertRaisesRegex(sources.SourceError, native.exception.state):
                        sources.scope_for("codex", process, env, pool)

    @needs_tomllib
    def test_pool_config_resolution_error_keeps_a_valid_native_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex = root / "codex"; codex.touch(); codex.chmod(0o755)
            (root / "config.toml").write_text('model_provider = "openai"\n')
            process = {"argv": ["codex"], "executable": str(codex), "started_ns": 2**63 - 1}
            env = {"HOME": tmp, "CODEX_HOME": tmp}
            native = sources.scope_for("codex", process, env)
            with patch.object(sources, "merge_toml_tables", side_effect=RuntimeError("pool merge failed")):
                self.assertEqual(sources.scope_for("codex", process, env, self.scope()), native)

    @needs_tomllib
    def test_unrelated_codex_home_changes_leave_legacy_pool_seat_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            root = parent / "codex-home"
            root.mkdir()
            codex = parent / "codex"; codex.touch(); codex.chmod(0o755)
            config = root / "config.toml"
            config.write_text('[model_providers.custom]\nbase_url = "https://proxy.example.com/backend-api/codex"\n'
                              '[profiles.pool]\nmodel_provider = "custom"\n')
            # Windows can report creation before the last write. Start the
            # simulated process after setup and before unrelated changes.
            started_ns = max(max(info.st_ctime_ns, info.st_mtime_ns)
                             for info in (parent.stat(), root.stat(), config.stat()))
            process = {"argv": ["codex", "--profile=pool"], "executable": str(codex), "started_ns": started_ns}
            env = {"HOME": tmp, "CODEX_HOME": str(root)}
            pool = self.scope()
            original = sources.scope_for("codex", process, env, pool)
            time.sleep(.02)
            (root / "history.jsonl").touch()
            (parent / "other-file").touch()
            current = sources.scope_for("codex", process, env, pool)
            self.assertEqual(current["row"], "teamclaude_codex")
            self.assertEqual(current["key"], original["key"])

    def test_windows_filetime_start_preserves_100_nanosecond_ticks(self):
        with patch.object(runtime.sys, "platform", "win32"):
            self.assertEqual(runtime.process_start_ns("116444736000000011"), 1100)
            self.assertIsNone(runtime.process_start_ns(""))

    @needs_tomllib
    def test_codex_route_rejects_config_replaced_just_after_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex = root / "codex"; codex.touch(); codex.chmod(0o755)
            config = root / "config.toml"
            config.write_text('model_provider = "custom"\n[model_providers.custom]\n'
                              'base_url = "https://proxy.example.com/backend-api/codex"\n')
            original = sources.codex_settings

            def change_config(*args, **kwargs):
                settings = original(*args, **kwargs)
                config.write_text('model_provider = "openai"\n')
                return settings

            process = {"pid": 101, "argv": ["codex"]}
            pane = {"foreground_processes": [process]}
            with patch.object(sources, "codex_settings", side_effect=change_config), \
                    patch.object(runtime, "process_environment", return_value={"HOME": tmp, "CODEX_HOME": tmp}), \
                    patch.object(runtime, "process_start", return_value="started"), \
                    patch.object(runtime, "process_start_ns", return_value=2**63 - 1), \
                    patch.object(runtime, "process_executable", return_value=str(codex)), \
                    patch.object(field, "control", return_value={"process_info": pane}):
                with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    usage.verified_scope("herdr", "codex", {"pane_id": "p"}, self.scope())

    @needs_tomllib
    def test_codex_route_written_after_launch_keeps_native_behavior(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex = root / "codex"; codex.touch(); codex.chmod(0o755)
            config = root / "config.toml"
            config.write_text('model_provider = "custom"\n[model_providers.custom]\n'
                              'base_url = "https://proxy.example.com/backend-api/codex"\n')
            changed_ns = config.stat().st_mtime_ns
            process = {"pid": 101, "argv": ["codex"]}
            pane = {"foreground_processes": [process]}
            with patch.object(runtime, "process_environment", return_value={"HOME": tmp, "CODEX_HOME": tmp}), \
                    patch.object(runtime, "process_start", return_value="started"), \
                    patch.object(runtime, "process_executable", return_value=str(codex)), \
                    patch.object(field, "control", return_value={"process_info": pane}):
                for start_ns in (changed_ns - 1, None):
                    with self.subTest(start_ns=start_ns), \
                            patch.object(runtime, "process_start_ns", return_value=start_ns), \
                            self.assertRaisesRegex(sources.SourceError, "Limits unavailable"):
                        usage.verified_scope("herdr", "codex", {"pane_id": "p"}, self.scope())
                with patch.object(runtime, "process_start_ns", return_value=2**63 - 1):
                    scope = usage.verified_scope("herdr", "codex", {"pane_id": "p"}, self.scope())
                    self.assertEqual(scope["row"], "teamclaude_codex")

    @needs_tomllib
    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "Native Codex path metadata")
    def test_retargeting_codex_home_symlink_after_launch_cannot_expose_an_old_pool_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex = root / "codex"; codex.touch(); codex.chmod(0o755)
            home, original, replacement = (root / name for name in ("seat", "openai", "pool"))
            original.mkdir()
            replacement.mkdir()
            home.symlink_to(original, target_is_directory=True)
            (original / "config.toml").write_text('model_provider = "openai"\n')
            (replacement / "config.toml").write_text('model_provider = "custom"\n[model_providers.custom]\n'
                                                     'base_url = "https://proxy.example.com/backend-api/codex"\n')
            started_ns = max(path.stat().st_ctime_ns for path in (root, original, replacement / "config.toml"))
            process = {"argv": ["codex"], "executable": str(codex), "started_ns": started_ns}
            env = {"HOME": tmp, "CODEX_HOME": str(home)}
            pool = self.scope()
            self.assertEqual(sources.scope_for("codex", process, env, pool)["provider"], "codex")
            time.sleep(.02)
            home.unlink()
            home.symlink_to(replacement, target_is_directory=True)
            with self.assertRaisesRegex(sources.SourceError, "Limits unavailable"):
                sources.scope_for("codex", process, env, pool)

    @needs_tomllib
    def test_swapped_codex_home_invalidates_the_config_read_during_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex = root / "codex"; codex.touch(); codex.chmod(0o755)
            home, replacement = root / "seat", root / "replacement"
            home.mkdir()
            replacement.mkdir()
            (home / "config.toml").write_text('model_provider = "custom"\n[model_providers.custom]\n'
                                              'base_url = "https://proxy.example.com/backend-api/codex"\n')
            (replacement / "config.toml").write_text('model_provider = "openai"\n')
            process = {"pid": 101, "argv": ["codex"]}
            pane = {"foreground_processes": [process]}
            with patch.object(runtime, "process_environment", return_value={"HOME": tmp, "CODEX_HOME": str(home)}), \
                    patch.object(runtime, "process_start", return_value="started"), \
                    patch.object(runtime, "process_start_ns", return_value=2**63 - 1), \
                    patch.object(runtime, "process_executable", return_value=str(codex)):
                checked = usage.inspect_process("codex", pane, self.scope())
                self.assertEqual(checked["scope"]["row"], "teamclaude_codex")
                home.rename(root / "old")
                replacement.rename(home)
                with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    usage.confirm_process(checked, lambda: pane)

    def scope(self, **overrides):
        return sources.configured_teamclaude_scope(dict(
            LANTERN_TEAMCLAUDE_URL="https://proxy.example.com",
            LANTERN_TEAMCLAUDE_API_KEY="synthetic-secret", **overrides))

    def test_opt_in_and_invalid_destinations_never_create_a_scope(self):
        self.assertIsNone(sources.configured_teamclaude_scope({}))
        for url in ("http://proxy.example.com", "https://user:pass@proxy.example.com",
                    "https://proxy.example.com?key=secret", "https://proxy.example.com/#x",
                    "https://proxy.example.com/other", "https://proxy.example.com?",
                    "https://proxy.example.com#", "https://pröxy.example.com", "file:///tmp/key",
                    "https://proxy%2eexample.com", "https://proxy%40example.com",
                    "https://proxy.example.com%00.invalid", "https://proxy\x00.example.com",
                    "https://proxy\n.example.com", "https://proxy .example.com",
                    "https://proxy_example.com", "https://[fe80::1%25eth0]"):
            with self.subTest(url=url), self.assertRaises(sources.SourceError):
                sources.configured_teamclaude_scope({"LANTERN_TEAMCLAUDE_URL": url,
                                                     "LANTERN_TEAMCLAUDE_API_KEY": "key"})
        with self.assertRaisesRegex(sources.SourceError, "TeamClaude API key missing"):
            sources.configured_teamclaude_scope({"LANTERN_TEAMCLAUDE_URL": "https://proxy.example.com"})
        first = self.scope()
        second = sources.configured_teamclaude_scope({"LANTERN_TEAMCLAUDE_URL": "https://proxy.example.com",
                                                     "LANTERN_TEAMCLAUDE_API_KEY": "rotated"})
        self.assertNotEqual(first["key"], second["key"])
        self.assertNotIn("synthetic-secret", json.dumps(first["env"]))
        ipv6 = sources.configured_teamclaude_scope({"LANTERN_TEAMCLAUDE_URL": "http://[::1]:8080/",
                                                   "LANTERN_TEAMCLAUDE_API_KEY": "key"})
        self.assertEqual(ipv6["url"], "http://[::1]:8080/teamclaude/quota")

    def test_claude_mean_excludes_disabled_unknown_api_and_backend(self):
        def account(weight, used, **extra):
            return {"type": "oauth", "tier": {"weight": weight}, "buckets": {"fiveHour": {"utilization": used, "resetAt": 1800000000000}}, **extra}
        payload = {"accounts": [account(1, 0), account(2, .5), account(20, 1, disabled=True),
                                account(1, -1),
                                account(None, 1), account(20, 1, type="apikey"),
                                {"type": "oauth", "tier": {"weight": 20}, "buckets": {"fiveHour": {"utilization": 1, "source": "backendWeekly"}}}]}
        result = sources.parse_teamclaude(payload, self.scope(), 1700000000)
        self.assertEqual(result["windows"][0]["remaining"], 66.7)
        self.assertEqual(result["windows"][0]["reset_at"], 1800000000)
        heavy = sources.parse_teamclaude({"accounts": [account(1e308, .5), account(1e308, .5)]},
                                         self.scope(), 1700000000)
        self.assertEqual(heavy["windows"][0]["remaining"], 50)
        self.assertEqual(sources.parse_teamclaude({"accounts": []}, self.scope(), 0)["windows"], [])
        for bad in (None, {}, {"accounts": {}}):
            with self.assertRaises(sources.SourceError):
                sources.parse_teamclaude(bad, self.scope(), 0)

    def test_authenticated_read_redirect_refusal_and_cache_privacy(self):
        requests = []
        class Handler(http.server.BaseHTTPRequestHandler):
            mode = "ok"
            def log_message(self, *args):
                pass
            def do_GET(self):
                requests.append((self.path, self.headers.get("x-api-key")))
                if self.mode == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "/leak")
                    self.end_headers()
                    return
                if self.mode in (401, 403):
                    self.send_response(self.mode); self.end_headers(); return
                self.send_response(200); self.end_headers()
                payload = {"accounts": [{"type": "oauth", "provider": "codex", "quota": {"unified7d": .6}}]} if self.path.endswith("/status") else {"accounts": [{"type": "oauth", "tier": {"weight": 1}, "buckets": {"weeklyShared": {"utilization": .3}}}]}
                self.wfile.write(json.dumps(payload).encode())
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(lambda: (server.shutdown(), thread.join()))
        env = {"LANTERN_TEAMCLAUDE_URL": f"http://127.0.0.1:{server.server_port}",
               "LANTERN_TEAMCLAUDE_API_KEY": "synthetic-secret"}
        scope = sources.configured_teamclaude_scope(env)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); core = {"key": "core", "lifetime": "one"}
            collector = usage.Collector(root / "state", root / "shared", "herdr", core)
            self.addCleanup(collector.close)
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(sources, "configured_fugu_scope", return_value=None), \
                    patch.object(runtime, "server_identity", return_value=core), \
                    patch.object(field, "snapshot", return_value=([], [], [])):
                collector.scan()
                self.assertIn(scope["key"], collector.bindings)
                result = sources.fetch(scope, root, threading.Event())
                collector.cache[scope["key"]] = {"result": result, "state": "Measured"}
                codex = sources.configured_teamclaude_codex_scope(sources.configured_teamclaude_scope(env))
                collector.cache[codex["key"]] = {"result": sources.fetch(codex, root, threading.Event()), "state": "Measured"}
                snapshot = collector.write()
                self.assertTrue(all(row["tabs"] == 0 for row in snapshot["rows"]))
                self.assertIn("70%", usage.render(snapshot))
                self.assertIn("40%", usage.render(snapshot))
                self.assertNotIn("synthetic-secret", (root / "shared/snapshot.json").read_text())
                Handler.mode = "redirect"
                with self.assertRaisesRegex(sources.SourceError, "Last update failed"):
                    sources.fetch(scope, root, threading.Event())
                for mode in (401, 403):
                    with self.subTest(status=mode):
                        Handler.mode = mode
                        collector.cache[scope["key"]] = {"result": result, "state": "Measured"}
                        future = collector.pool.submit(sources.fetch, scope, root, collector.cancel)
                        collector.pending[scope["key"]] = (future, collector.generation(collector.bindings[scope["key"]]))
                        with self.assertRaisesRegex(sources.SourceError, "Sign in required"):
                            future.result(timeout=5)
                        collector.drain()
                        row = next(row for row in collector.write()["rows"] if row["provider"] == "teamclaude")
                        self.assertNotIn("windows", row)
                        self.assertIn("TeamClaude: denied", usage.render(collector.write()))
                with patch.dict(os.environ, {"LANTERN_TEAMCLAUDE_API_KEY": "rotated"}):
                    collector.scan()
                    self.assertFalse(collector.cache)
        self.assertEqual(requests, [("/teamclaude/quota", "synthetic-secret"), ("/teamclaude/status", "synthetic-secret")] + [("/teamclaude/quota", "synthetic-secret")] * 3)


class ConfiguredFuguTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.root = self.home / ".codex"
        self.root.mkdir()
        self.env = {"HOME": str(self.home), "SAKANA_API_KEY": "private-key"}
        self.provider = ('[model_providers.sakana]\nbase_url = "https://api.sakana.ai/v1"\n'
                         'env_key = "SAKANA_API_KEY"\n')
        (self.root / "config.toml").write_text(self.provider)
        (self.root / "fugu.config.toml").write_text('model_provider = "sakana"\n')

    def store(self, text):
        path = self.root / ".env"
        path.write_text(text)
        path.chmod(0o600)
        return path

    @needs_tomllib
    def test_configured_profile_needs_no_open_agent_or_executable(self):
        with patch.object(runtime, "capture") as command:
            scope = sources.configured_fugu_scope(self.env)
        command.assert_not_called()
        self.assertEqual(scope["provider"], "fugu")
        self.assertEqual(scope["api_key"], "private-key")
        self.assertNotIn("executable", scope)
        self.assertNotIn("private-key", json.dumps(scope["env"]))
        process = {"argv": ["codex", "-p", "fugu"], "executable": str(self.home / "codex")}
        Path(process["executable"]).touch(); Path(process["executable"]).chmod(0o700)
        opened = sources.scope_for("codex", process, self.env)
        self.assertEqual(scope["key"], opened["key"])

    @needs_tomllib
    def test_adding_an_override_invalidates_the_legacy_profile_stamp(self):
        modern = self.root / "fugu.config.toml"
        modern.unlink()
        (self.root / "config.toml").write_text(self.provider + '\n[profiles.fugu]\nmodel_provider = "sakana"\n')
        legacy = sources.configured_fugu_scope(self.env)
        modern.write_text('model_provider = "different"\n')
        self.assertNotEqual(sources.current_stamp(legacy), legacy["stamp"])

    @needs_tomllib
    def test_deep_table_can_extend_a_provider_with_existing_settings(self):
        prefix = "[model_providers.other.nested]\nsetting = 1\n"
        deep = "[model_providers.other." + ".".join(["nested"] * 1100) + "]\nflag = true\n"
        config = self.root / "config.toml"
        config.write_text(self.provider + prefix + deep)
        settings = sources.codex_settings(self.root, [])
        nested = settings[2]["other"]["nested"]
        self.assertEqual(nested["setting"], 1)
        for _ in range(1099):
            nested = nested["nested"]
        self.assertTrue(nested["flag"])
        config.write_text(self.provider + prefix + "nested = false\n" + deep)
        with self.assertRaises(ValueError):
            sources.codex_settings(self.root, [])

    @needs_tomllib
    def test_deep_unrelated_codex_provider_tables_keep_the_configured_fugu_row(self):
        table = "[model_providers.other." + ".".join(["nested"] * 1100) + "]\n"
        (self.root / "config.toml").write_text(self.provider + table + "old = true\n")
        (self.root / "fugu.config.toml").write_text('model_provider = "sakana"\n' + table + "new = true\n")
        shared = self.home / "shared"
        server = {"key": "server", "lifetime": "one"}
        collector = usage.Collector(self.home / "state", shared, "herdr", server)
        self.addCleanup(collector.close)
        field.write_json(shared / "usage-preferences.json", {"excluded_providers": ["teamclaude"]})
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(runtime, "server_identity", return_value=server), \
                patch.object(field, "snapshot", return_value=([], [], [])):
            collector.scan()
            rows = collector.write()["rows"]
            self.assertEqual([(row["provider"], row["state"]) for row in rows], [("fugu", "Reading usage")])
            (self.root / "config.toml").write_text("value = " + "[" * 1100 + "0" + "]" * 1100)
            collector.scan()
            rows = collector.write()["rows"]
            self.assertEqual([(row["provider"], row["state"]) for row in rows], [("fugu", "Account unknown")])
            self.assertFalse(collector.scan_error)

    @needs_tomllib
    def test_standalone_modern_and_legacy_profiles_use_the_same_settings(self):
        modern = self.root / "fugu.config.toml"
        modern.write_text('model_provider = "sakana"\n' + self.provider)
        (self.root / "config.toml").unlink()
        self.assertEqual(sources.configured_fugu_scope(self.env)["provider"], "fugu")
        modern.unlink()
        (self.root / "config.toml").write_text(self.provider + '\n[profiles.fugu]\nmodel_provider = "sakana"\n')
        self.assertEqual(sources.configured_fugu_scope(self.env)["provider"], "fugu")

    @needs_tomllib
    def test_home_selector_is_exact_and_invalid_selectors_do_not_read_default(self):
        self.assertIsNone(sources.configured_fugu_scope({}))
        self.assertIsNone(sources.configured_fugu_scope(dict(self.env, CODEX_HOME="relative")))
        self.assertIsNone(sources.configured_fugu_scope(dict(self.env, CODEX_HOME="")))
        self.assertIsNone(sources.configured_fugu_scope(dict(self.env, CODEX_HOME=str(self.home / "other"))))
        self.assertEqual(sources.configured_fugu_scope(dict(self.env, CODEX_HOME=str(self.root)))["provider"], "fugu")
        if os.name == "nt":
            self.assertEqual(sources.configured_fugu_scope({"USERPROFILE": str(self.home),
                "SAKANA_API_KEY": "private-key"})["provider"], "fugu")

    def test_no_installed_profile_does_not_add_a_service(self):
        (self.root / "fugu.config.toml").unlink()
        for text in (self.provider, "", "[broken", 'model_providers = "wrong"'):
            with self.subTest(text=text):
                (self.root / "config.toml").write_text(text)
                self.assertIsNone(sources.configured_fugu_scope(self.env))
        (self.root / "config.toml").unlink()
        self.assertIsNone(sources.configured_fugu_scope(self.env))

    @needs_tomllib
    def test_key_store_reads_only_selected_key_without_shell_execution(self):
        marker = self.home / "should-not-exist"
        store = self.store(f'OTHER_KEY=$(touch {marker})\nexport SAKANA_API_KEY="stored-key" # saved\n')
        scope = sources.configured_fugu_scope({"HOME": str(self.home)})
        self.assertEqual(scope["api_key"], "stored-key")
        self.assertIn(str(store), scope["files"])
        self.assertFalse(marker.exists())
        scope = sources.configured_fugu_scope(self.env)
        self.assertEqual(scope["api_key"], "private-key")
        self.assertNotIn(str(store), scope["files"])

    @needs_tomllib
    def test_key_rotation_changes_binding_and_missing_key_hides_old_values(self):
        env = {"HOME": str(self.home)}
        store = self.store('SAKANA_API_KEY=first-key\n')
        first = sources.configured_fugu_scope(env)
        store.write_text('SAKANA_API_KEY=second-key\n')
        second = sources.configured_fugu_scope(env)
        self.assertNotEqual(first["key"], second["key"])
        self.assertNotEqual(first["stamp"], sources.current_stamp(first))
        store.write_text('OTHER_KEY=hidden\n')
        with self.assertRaisesRegex(sources.SourceError, "^Sakana API key missing$"):
            sources.configured_fugu_scope(env)

    @needs_tomllib
    def test_changed_store_or_profile_during_read_is_not_bound(self):
        env = {"HOME": str(self.home)}
        store = self.store('SAKANA_API_KEY=first-key\n')
        def change_key(*args):
            store.write_text('SAKANA_API_KEY=second-key\n')
            return "first-key"
        with patch.object(sources, "stored_fugu_key", side_effect=change_key), \
                self.assertRaisesRegex(sources.SourceError, "Account unknown"):
            sources.configured_fugu_scope(env)
        original = sources.codex_settings
        def change_profile(*args, **kwargs):
            result = original(*args, **kwargs)
            (self.root / "fugu.config.toml").write_text('model_provider = "other"\n')
            return result
        with patch.object(sources, "codex_settings", side_effect=change_profile), \
                self.assertRaisesRegex(sources.SourceError, "Account unknown"):
            sources.configured_fugu_scope(self.env)

    @needs_tomllib
    def test_invalid_store_is_not_sourced_or_sent(self):
        env = {"HOME": str(self.home)}
        for text in ('SAKANA_API_KEY="unterminated\n', 'SAKANA_API_KEY=one two\n', 'x' * 65537):
            with self.subTest(text=text[:30]):
                self.store(text)
                with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    sources.configured_fugu_scope(env)
        store = self.store('SAKANA_API_KEY=stored-key\n')
        if os.name != "nt":
            store.chmod(0o644)
            with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                sources.configured_fugu_scope(env)
            store.chmod(0o600)
            store.rename(self.root / "actual.env")
            store.symlink_to(self.root / "actual.env")
            with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                sources.configured_fugu_scope(env)
            store.unlink()
            os.mkfifo(store)
            with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                sources.configured_fugu_scope(env)

    @needs_tomllib
    def test_configured_plan_rejects_other_endpoints_and_malformed_profiles(self):
        for provider in (self.provider.replace("api.sakana.ai", "other.invalid"),
                         self.provider.replace('"https://api.sakana.ai/v1"', '123'),
                         self.provider.replace('"SAKANA_API_KEY"', '"INVALID-KEY"'), "[broken"):
            with self.subTest(provider=provider):
                (self.root / "config.toml").write_text(provider)
                with self.assertRaises(sources.SourceError) as failure:
                    sources.configured_fugu_scope(self.env)
                self.assertEqual(failure.exception.provider, "fugu")


@unittest.skipIf(os.name == "nt", "VibePulse exports use a POSIX helper")
class VibePulseTests(unittest.TestCase):
    now = 1798300800

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        env = {"HOME": str(self.root), "CFFIXED_USER_HOME": str(self.root), "PATH": os.defpath}
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        self.server = {"key": "fixture", "lifetime": "one"}
        stack.enter_context(patch.object(runtime, "server_identity", return_value=self.server))
        self.tabs = stack.enter_context(patch.object(field, "snapshot", return_value=([], [], [])))
        self.shared = runtime.shared_dir(self.server)
        self.prefs = self.shared / "usage-preferences.json"
        self.helper = self.root / "vibepulse-export"
        self.helper.write_text(f"#!{sys.executable}\n" + """import sys, time
from pathlib import Path
root = Path(__file__).parent
(root / "called").touch()
kind, flag = sys.argv[1:]
assert flag == "--json"
path = root / kind
if not path.exists():
    sys.exit(3)
data = path.read_text()
if data == "timeout":
    time.sleep(60)
print(data)
""")
        self.helper.chmod(0o700)
        self.spend = dict(schemaVersion=1, refreshSeconds=300, day="2026-12-26", dayEnd=1798347600,
                          timeZone="America/New_York", scope="local", currency="USD", includeAutomated=True,
                          observedAt=self.now, agents=[
                              dict(id="codex", label="Codex", cost=3.1, observedAt=self.now),
                              dict(id="pi", label="Pi", cost=None, observedAt=None),
                              dict(id="zero", label="Zero", cost=0, observedAt=self.now - 601)])
        self.reading = dict(provider="example", accountKey="opaque:AB", observedAt=self.now, stale=False,
                            windows=[dict(name="5-hour", usedPercent=28, windowMinutes=300, resetsAt=self.now + 600)])
        self.limits = dict(schemaVersion=1, refreshSeconds=300, readings=[self.reading])
        field.write_json(self.prefs, {"vibepulse_export": str(self.helper)})
        # Renders name a zone so reset times don't depend on the machine's.
        self.zone = ZoneInfo(self.spend["timeZone"])
        self.localtime = stack.enter_context(patch.object(Path, "readlink",
            return_value=Path("/var/db/timezone/zoneinfo/America/New_York")))
        self.collector = usage.Collector(self.root / "state", self.shared, "herdr", self.server)
        self.addCleanup(self.collector.close)

    def collect(self):
        self.collector.scan()
        self.collector.schedule()
        for future in self.collector.in_flight():
            future.exception(timeout=8)
        self.collector.drain()
        return self.collector.write()

    def test_default_and_wrong_helper_never_launch(self):
        self.prefs.unlink()
        self.assertEqual(usage.render(self.collect()), "No open service plans.\n")
        field.write_json(self.prefs, {"vibepulse_export": os.path.relpath(self.helper)})
        self.assertIn("Helper missing or invalid", usage.render(self.collect()))
        gui = self.helper.rename(self.root / "VibePulse")
        self.helper.symlink_to(gui)
        for path in (gui, self.helper, self.root / "missing"):
            field.write_json(self.prefs, {"vibepulse_export": str(path)})
            self.assertIn("Helper missing or invalid", usage.render(self.collect()))
        self.assertFalse((self.root / "called").exists())

        gui.replace(self.helper)
        field.write_json(self.prefs, {"vibepulse_export": str(self.helper)})
        field.write_json(self.root / "limits", self.limits)
        removed, checked = threading.Event(), threading.Event()
        read = sources.vibepulse_read

        def remove_during_limits(path, kind, cancel, owner_fd):
            if kind == "limits":
                limits = read(path, kind, cancel, owner_fd)
                self.helper.unlink()
                removed.set()
                self.assertTrue(checked.wait(5))
                return limits
            self.assertTrue(removed.wait(5))
            try:
                return read(path, kind, cancel, owner_fd)
            finally:
                checked.set()

        with patch.object(sources, "vibepulse_read", remove_during_limits):
            snapshot = self.collect()
        self.assertEqual(snapshot["vibepulse_limits"], self.limits)
        self.assertEqual(snapshot["vibepulse_error"], "Helper missing or invalid.")

    def test_failed_herdr_scan_still_collects_exports(self):
        self.tabs.side_effect = RuntimeError("scan timed out")
        field.write_json(self.root / "limits", self.limits)
        snapshot = self.collect()
        self.assertTrue(snapshot["scan_failed"])
        self.assertEqual(snapshot["vibepulse_limits"], self.limits)

    def test_invalid_preferences_pause_due_exports_until_repaired(self):
        limits = dict(self.limits, readings=[self.reading, dict(self.reading, provider="hidden")])
        field.write_json(self.root / "limits", limits)
        field.write_json(self.prefs, {"vibepulse_export": str(self.helper), "excluded_providers": ["hidden"]})
        self.collect()
        called = self.root / "called"
        called.unlink()
        self.prefs.write_text("{", encoding="utf-8")
        with patch.object(usage.time, "time", return_value=time.time() + 61):
            paused = self.collect()
            self.assertIn("preferences_error", paused)
            self.assertEqual(paused["vibepulse_limits"], self.limits)
            with patch.object(runtime, "server_identity", return_value=dict(self.server, lifetime="two")):
                self.assertEqual(self.collect()["vibepulse_limits"], self.limits)
            self.assertFalse(called.exists())
            field.write_json(self.prefs, {"vibepulse_export": str(self.helper)})
            repaired = self.collect()
            self.assertNotIn("preferences_error", repaired)
            self.assertEqual(repaired["vibepulse_limits"], limits)
            self.assertTrue(called.exists())

    def test_cached_exports_follow_bom_preferences_and_survive_invalid_edits(self):
        field.write_json(self.root / "spend", self.spend)
        field.write_json(self.root / "limits", self.limits)
        self.collect()
        for content in (b"{", b"[]", b"\xff"):
            with self.subTest(content=content):
                self.prefs.write_bytes(content)
                cached = usage.cached_snapshot(self.shared, self.server)
                self.assertEqual(cached["vibepulse_spend"], self.spend)
                self.assertEqual(cached["vibepulse_limits"], self.limits)
        preferences = {"vibepulse_export": str(self.helper), "excluded_providers": ["example"]}
        self.prefs.write_text(json.dumps(preferences), encoding="utf-8-sig")
        cached = usage.cached_snapshot(self.shared, self.server)
        self.assertEqual(cached["vibepulse_spend"], self.spend)
        self.assertEqual(cached["vibepulse_limits"]["readings"], [])

    def test_restart_with_invalid_preferences_keeps_only_valid_cached_exports(self):
        field.write_json(self.root / "spend", self.spend)
        field.write_json(self.root / "limits", self.limits)
        snapshot = self.collect()
        self.collector.close()
        (self.root / "called").unlink()
        self.prefs.write_text("{", encoding="utf-8")
        field.write_json(self.shared / "snapshot.json", dict(snapshot, vibepulse_spend={"agents": [None]}))
        self.collector = usage.Collector(self.root / "state", self.shared, "herdr", self.server)
        self.addCleanup(self.collector.close)
        for cached in (usage.cached_snapshot(self.shared, self.server), self.collect()):
            self.assertEqual(cached["vibepulse_limits"], self.limits)
            self.assertNotIn("vibepulse_spend", cached)
        self.assertFalse((self.root / "called").exists())
        self.prefs.unlink()
        self.assertNotIn("vibepulse_limits", self.collect())

    def test_missing_nullable_fields_reject_the_export(self):
        for kind, document, row, keys in (
            ("spend", self.spend, self.spend["agents"][1], ("cost", "observedAt")),
            ("limits", self.limits, self.reading["windows"][0], ("windowMinutes", "resetsAt")),
        ):
            for key in keys:
                with self.subTest(kind=kind, key=key), patch.dict(row):
                    row[key] = None
                    sources.vibepulse_document(kind, document)
                    del row[key]
                    with self.assertRaises((KeyError, ValueError)):
                        sources.vibepulse_document(kind, document)

    def test_same_offset_zone_change_hides_live_and_cached_spend(self):
        field.write_json(self.root / "spend", self.spend)
        self.assertIn("vibepulse_spend", self.collect())
        self.localtime.return_value = Path("/var/db/timezone/zoneinfo/America/Lima")
        for snapshot in (usage.cached_snapshot(self.shared, self.server), self.collect()):
            self.assertNotIn("vibepulse_spend", snapshot)
            output = usage.render(snapshot, now=self.now)
            self.assertNotIn("Estimated spend", output)
            self.assertIn("No current spend saved. Refresh VibePulse.", output)

        self.localtime.return_value = Path("/var/db/timezone/zoneinfo/UTC")
        field.write_json(self.root / "spend", dict(self.spend, timeZone="GMT", dayEnd=1798329600))
        with patch.object(usage.time, "time", return_value=time.time() + 61):
            self.assertIn("vibepulse_spend", self.collect())

        moved = self.helper.rename(self.root / "moved")
        with patch.object(usage.time, "time", return_value=time.time() + 122):
            self.collect()
        self.localtime.return_value = Path("/var/db/timezone/zoneinfo/America/Lima")
        output = usage.render(usage.cached_snapshot(self.shared, self.server), now=self.now)
        self.assertIn("Helper missing or invalid.", output)
        self.assertNotIn("No current spend saved.", output)

        moved.rename(self.helper)
        with patch.object(usage.time, "time", return_value=time.time() + 183):
            self.assertNotIn("Helper missing or invalid.", usage.render(self.collect(), now=self.now))

    def test_spend_without_tabs_distinguishes_zero_unknown_and_midnight(self):
        self.spend["agents"].append(dict(id="tiny", label="Small amount", cost=.004, observedAt=self.now))
        field.write_json(self.root / "spend", self.spend)
        snapshot = self.collect()
        output = usage.render(snapshot, now=self.now, zone=self.zone)
        self.assertRegex(output, r"Zero +USD 0\.00\*")
        self.assertRegex(output, r"Pi +Unknown")
        self.assertIn("Stale", output)
        self.assertNotIn("VibePulse:", output)
        self.assertNotIn("No open", output)
        narrow = usage.render(snapshot, now=self.now, width=20, zone=self.zone)
        self.assertIn("< USD 0.01", narrow)
        self.assertLessEqual(max(map(len, narrow.splitlines())), 20)
        # Wide characters take two cells each, and the pane clips by cell, in rows and in the stale note.
        for label in ("助手", "助手" * 8):
            wide = dict(self.spend["agents"][0], label=label, cost=12.39, observedAt=self.now - 601)
            agents = [*self.spend["agents"], dict(wide, id="wide")]
            shown = usage.render(dict(snapshot, vibepulse_spend=dict(self.spend, agents=agents)),
                                 now=self.now, width=20, zone=self.zone).splitlines()
            with self.subTest(label=label):
                self.assertEqual([fit(line, 20) for line in shown], shown)
                self.assertIn("USD 12.39*", "\n".join(shown))
                self.assertEqual("".join(shown).count("助"), 2 * label.count("助"))
        midnight = usage.render(snapshot, now=self.spend["dayEnd"], zone=self.zone)
        self.assertIn("new day", midnight)
        self.assertNotIn("USD", midnight)
        # A clock set back to Dec 25 must not show Dec 26's total, though Tokyo already reads Dec 26.
        earlier = usage.render(snapshot, now=self.spend["dayEnd"] - 86401, zone=ZoneInfo("Asia/Tokyo"))
        self.assertNotIn("USD", earlier)
        self.prefs.unlink()
        self.assertNotIn("vibepulse_spend", usage.cached_snapshot(self.shared, self.server))
        self.assertNotIn("vibepulse_spend", self.collect())

    def test_additional_limits_only_keep_newest_per_account_and_expire(self):
        field.write_json(self.prefs, {"vibepulse_export": str(self.helper), "excluded_providers": ["other"]})
        self.limits["readings"] += [dict(self.reading, provider=p) for p in
            ("codex", "claude", "grok", "antigravity", "agy", "fugu", "teamclaude", "teamclaude_codex", "other", "gemini")]
        self.limits["readings"] += [dict(self.reading, observedAt=self.now - 1),
                                    dict(self.reading, accountKey="second", stale=True)]
        field.write_json(self.root / "limits", self.limits)
        snapshot = self.collect()
        self.assertEqual(snapshot["vibepulse_limits"]["readings"],
                         [self.reading, dict(self.reading, provider="gemini"), dict(self.reading, accountKey="second", stale=True)])
        output = usage.render(snapshot, now=self.now, zone=self.zone)
        self.assertIn("72% left*", output)
        self.assertIn("5-hour · resets 11:10 EST", output)
        narrow = [fit(line, 20) for line in usage.render(snapshot, now=self.now, width=20, zone=self.zone).splitlines()]
        self.assertIn("72% left*", "\n".join(narrow))
        self.assertIn("5-hour · resets 11:10 EST", " ".join(" ".join(narrow).replace("72% left*", "").split()))
        self.assertNotIn("opaque", output)
        self.assertNotIn("Estimated spend", output)
        expired = usage.render(snapshot, now=self.now + 600)
        self.assertIn("reset passed", expired)
        self.assertNotIn("resets", expired)
        self.assertNotIn("72%", expired)

    def test_bad_halves_keep_direct_rows_and_last_good_export(self):
        tabs = [{"tab_id": t} for t in ("a", "b")]
        self.tabs.return_value = tabs, [dict(t, agent="codex", pane_id=t["tab_id"]) for t in tabs], []
        scope = {"provider": "codex", "key": "direct"}
        self.collector.cache["direct"] = {"result": measured(), "state": "Measured", "next_at": time.time() + 3600}
        field.write_json(self.root / "spend", self.spend)
        (self.root / "limits").write_text("{")
        with patch.object(usage, "verified_scope", return_value=scope):
            first = self.collect()
            self.assertEqual(first["rows"][0]["tabs"], 2)
            output = usage.render(first, now=self.now, zone=self.zone)
            self.assertEqual(output.count("USD 3.10"), 1)
            self.assertIn("OpenAI", output)
            self.assertIn("VibePulse:", output)
            field.write_json(self.root / "limits", self.limits)
            field.write_json(self.root / "spend", dict(self.spend, schemaVersion=2))
            with patch.object(usage.time, "time", return_value=time.time() + 61):
                second = self.collect()
        self.assertEqual(first["rows"], second["rows"])
        self.assertEqual(second["vibepulse_spend"], self.spend)
        self.assertEqual(second["vibepulse_limits"], self.limits)
        self.assertIn("vibepulse_error", second)
        self.assertEqual(usage.cached_snapshot(self.shared, self.server)["vibepulse_error"], "Spend unavailable.")
        field.write_json(self.shared / "snapshot.json", dict(second, vibepulse_spend={"agents": [None]}))
        cached = usage.cached_snapshot(self.shared, self.server)
        self.assertEqual(cached["rows"], first["rows"])
        self.assertNotIn("vibepulse_spend", cached)
        self.assertIn("72% left", usage.render(cached, now=self.now))

    def test_no_agent_readings_replace_previous_prices_even_when_limits_fail(self):
        field.write_json(self.root / "spend", self.spend)
        self.assertIn("USD 3.10", usage.render(self.collect(), now=self.now, zone=self.zone))
        (self.root / "limits").write_text("{")
        for tick, agents in enumerate(([self.spend["agents"][1]], []), 1):
            with self.subTest(agents=agents), patch.object(usage.time, "time", return_value=time.time() + 61 * tick):
                field.write_json(self.root / "spend", dict(self.spend, agents=agents))
                snapshot = self.collect()
                self.assertEqual(snapshot["vibepulse_spend"]["agents"], agents)
                cached = usage.cached_snapshot(self.shared, self.server)
                self.assertEqual(cached["vibepulse_error"], "Limits unavailable.")
                self.assertEqual(cached["vibepulse_spend"]["agents"], agents)

    def test_spend_requires_valid_document_time_even_without_agent_readings(self):
        for observed in (None, True, self.spend["dayEnd"], self.spend["dayEnd"] + 1):
            with self.subTest(observed=observed), self.assertRaises(ValueError):
                sources.vibepulse_document("spend", dict(self.spend, agents=[], observedAt=observed))

    def test_unpublished_spend_replaces_prices_with_refresh_note_and_keeps_limits(self):
        field.write_json(self.root / "spend", self.spend)
        self.assertIn("vibepulse_spend", self.collect())
        (self.root / "spend").unlink()
        field.write_json(self.root / "limits", self.limits)
        with patch.object(usage.time, "time", return_value=time.time() + 61):
            snapshot = self.collect()
        for result in (snapshot, usage.cached_snapshot(self.shared, self.server)):
            self.assertNotIn("vibepulse_spend", result)
            self.assertNotIn("vibepulse_error", result)
            output = usage.render(result, now=self.now, zone=self.zone)
            self.assertIn("No current spend saved. Refresh VibePulse.", output)
            self.assertIn("72% left", output)
            self.assertNotIn("USD", output)

        field.write_json(self.root / "spend", dict(self.spend, agents=[dict(self.spend["agents"][0], cost=0)]))
        with patch.object(usage.time, "time", return_value=time.time() + 122):
            output = usage.render(self.collect(), now=self.now, zone=self.zone)
        self.assertIn("USD 0.00", output)
        self.assertNotIn("Refresh VibePulse", output)

    def test_zone_change_hides_last_good_spend_but_keeps_cached_error(self):
        field.write_json(self.root / "spend", self.spend)
        self.collect()
        (self.root / "spend").write_text("{")
        with patch.object(usage.time, "time", return_value=time.time() + 61):
            self.collect()
        cached = usage.cached_snapshot(self.shared, self.server)
        self.assertEqual(cached["vibepulse_spend"], self.spend)
        # The display zone is not the system zone, so it cannot hide figures.
        self.assertIn("USD 3.10", usage.render(cached, now=self.now, zone=ZoneInfo("America/Toronto")))
        # Tokyo is already on Dec 27; Chicago is still on Dec 26 but its day has other bounds.
        for name in ("Asia/Tokyo", "America/Chicago"):
            with self.subTest(zone=name):
                self.localtime.return_value = Path(f"/var/db/timezone/zoneinfo/{name}")
                changed = usage.cached_snapshot(self.shared, self.server)
                self.assertNotIn("vibepulse_spend", changed)
                output = usage.render(changed, now=self.now, zone=ZoneInfo(name))
                self.assertNotIn("USD", output)
                self.assertNotIn("Estimated spend", output)
                self.assertIn("Spend unavailable.", output)

    @unittest.skipUnless(hasattr(time, "tzset"), "A process cannot change its own time zone here")
    def test_shell_time_zone_override_keeps_todays_spend(self):
        field.write_json(self.root / "spend", self.spend)
        snapshot = self.collect()
        # Against New York's Dec 26, UTC differs only in offset and Japan is already on Dec 27.
        for override in ("UTC0", "JST-9"):
            with self.subTest(TZ=override):
                try:
                    with patch.dict(os.environ, {"TZ": override}):
                        time.tzset()
                        output = usage.render(snapshot, now=self.now)
                finally:
                    time.tzset()
                self.assertIn("USD 3.10", output)

    def test_spend_heading_names_every_account_and_machine_of_its_source(self):
        field.write_json(self.root / "spend", dict(self.spend, scope="server", includeAutomated=False))
        snapshot = self.collect()
        self.assertEqual(snapshot["vibepulse_spend"]["scope"], "server")
        for spend in (self.spend, snapshot["vibepulse_spend"]):
            scope = spend["scope"]
            for width in (88, 20):
                with self.subTest(scope=scope, width=width):
                    output = usage.render(dict(snapshot, vibepulse_spend=spend),
                                          now=self.now, width=width, zone=self.zone)
                    text = " ".join(output.split())
                    self.assertIn(f"{scope} source", text)
                    self.assertIn("all its accounts and machines", text)
                    self.assertIn("Automated sessions on." if scope == "local" else "Automated sessions off.", text)
                    self.assertLessEqual(max(map(len, output.splitlines())), width)

    def test_nearly_used_limit_is_not_shown_as_empty(self):
        self.reading["windows"].append(dict(self.reading["windows"][0], name="daily", windowMinutes=1440,
                                            usedPercent=99.96))
        field.write_json(self.root / "limits", self.limits)
        output = usage.render(self.collect(), now=self.now, zone=self.zone)
        self.assertIn("0.04% left", output)
        self.assertIn("72% left", output)

    def test_boolean_numbers_are_not_prices_or_percentages(self):
        self.spend["agents"][0]["cost"] = False
        self.reading["windows"][0]["usedPercent"] = True
        for kind, document in (("spend", self.spend), ("limits", self.limits)):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                sources.vibepulse_document(kind, document)
        field.write_json(self.root / "spend", self.spend)
        field.write_json(self.root / "limits", self.limits)
        output = usage.render(self.collect(), now=self.now)
        self.assertEqual(output.count("VibePulse:"), 1)
        self.assertNotIn("USD", output)
        self.assertNotIn("%", output)

    def test_hung_spend_does_not_hide_limits_in_collect_or_watch(self):
        (self.root / "spend").write_text("timeout")
        field.write_json(self.root / "limits", self.limits)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            usage.run(self.root / "state", "herdr", False, threading.Event(), 1)
        self.assertIn("VibePulse:", output.getvalue())
        self.assertIn("VibePulse limits", output.getvalue())
        (self.shared / "snapshot.json").unlink()
        stop = threading.Event()
        limits_drawn = threading.Event()
        read = sources.vibepulse_read

        def after_limits(path, kind, cancel, owner_fd):
            # Start the real spend timeout only once the watch has displayed limits.
            if kind == "spend" and not limits_drawn.wait(30):
                raise AssertionError("Watch never displayed limits")
            return read(path, kind, cancel, owner_fd)

        with patch.object(usage, "Readout") as screen, patch.object(sources, "vibepulse_read", after_limits):
            screen.return_value.wait.side_effect = lambda _: stop.wait(.1)

            def draw(text):
                self.assertLess(screen.return_value.draw.call_count, 600, "Watch never reported the timeout")
                if "Herdr scan failed" in text:
                    stop.set()
                elif "VibePulse:" in text:
                    self.prefs.unlink()
                    runtime.server_identity.side_effect = RuntimeError("Herdr server status timed out")
                elif "VibePulse limits" in text:
                    limits_drawn.set()

            screen.return_value.draw.side_effect = draw
            usage.run(self.root / "state", "herdr", True, stop, .1)
            frames = [call.args[0] for call in screen.return_value.draw.call_args_list]
        self.assertIn("VibePulse:", frames[-2])
        self.assertIn("VibePulse limits", frames[-2])
        self.assertIn("Herdr scan failed", frames[-1])
        self.assertNotIn("VibePulse", frames[-1])
        self.assertTrue(any("VibePulse limits" in frame and "VibePulse:" not in frame for frame in frames))


class OldPythonTests(unittest.TestCase):
    """Python 3.10 and older have no tomllib, so Codex settings can't be read."""

    def test_codex_and_fugu_say_they_need_python_3_11(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(sys.modules, {"tomllib": None}):
            home = Path(temporary)
            root = home / ".codex"
            root.mkdir()
            (root / "config.toml").write_text("")
            exe = home / "codex"
            exe.touch(); exe.chmod(0o700)
            with self.assertRaisesRegex(sources.SourceError, "^Needs Python 3.11 or newer$"):
                sources.scope_for("codex", {"argv": ["codex"], "executable": str(exe)}, {"HOME": str(home)})
            # Codex's own settings can't show a Fugu profile, so there is no Fugu row.
            self.assertIsNone(sources.configured_fugu_scope({"HOME": str(home)}))
            (root / "fugu.config.toml").write_text('model_provider = "sakana"\n')
            with self.assertRaisesRegex(sources.SourceError, "^Needs Python 3.11 or newer$") as caught:
                sources.configured_fugu_scope({"HOME": str(home)})
            self.assertEqual(caught.exception.provider, "fugu")


class UsageTests(unittest.TestCase):
    def test_claude_exhausted_session_without_reset_on_crlf(self):
        payload = {"is_error": False, "num_turns": 0, "subtype": "success", "result":
                   "Current session: 100% used\r\nCurrent week (all models): 20% used\r\n"
                   "Current week (Fable): 10% used"}
        auth = {"loggedIn": True, "email": "test@example.invalid"}
        windows = sources.parse_claude(payload, 1794869400, auth)["windows"]
        self.assertEqual([(w["id"], w["remaining"]) for w in windows],
                         [("primary", 0), ("secondary", 80), ("claude-weekly-scoped-fable", 90)])

    def test_claude_crlf_model_label_cannot_clear_the_usage_display(self):
        payload = {"is_error": False, "num_turns": 0, "subtype": "success",
                   "result": "Current week (Fable\x1b[2J): 10% used\r\n"}
        auth = {"loggedIn": True, "email": "test@example.invalid"}
        row = dict(sources.parse_claude(payload, 1794869400, auth), state="Measured")
        output = usage.render({"rows": [row]}, now=1794869400, width=80)
        self.assertNotIn("\x1b", output)
        self.assertIn("Claude Fable", output)
        self.assertIn("90% week left", output)

    def test_excluded_fugu_is_not_probed_and_pinned_services_need_no_agent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            server = {"key": "server", "lifetime": "one"}
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            field.write_json(root / "shared/usage-preferences.json", {
                "excluded_providers": ["fugu", "teamclaude"], "pinned_providers": ["grok", "claude", "agy"]})
            def scope_for(provider, process, env):
                return {"key": provider + "-login", "provider": provider, "stamp": "one"}
            try:
                with patch.object(runtime, "server_identity", return_value=server), \
                        patch.object(field, "snapshot", return_value=([], [], [])), \
                        patch.dict(os.environ, {"HOME": str(root)}, clear=True), \
                        patch.object(usage.shutil, "which", side_effect=lambda provider: "/usr/bin/" + provider), \
                        patch.object(sources, "scope_for", side_effect=scope_for), \
                        patch.object(sources, "configured_fugu_scope") as fugu, \
                        patch.object(sources, "configured_teamclaude_scope") as teamclaude:
                    collector.scan()
                fugu.assert_not_called()
                teamclaude.assert_not_called()
                # Claude reads its own /usage, so only Grok waits on CodexBar, which has no Windows build.
                expected = {"claude-login", "agy-login"} if os.name == "nt" else {"grok-login", "claude-login", "agy-login"}
                self.assertEqual(set(collector.bindings), expected)
                self.assertEqual(collector.configured_keys, expected)
                for binding in collector.bindings.values():
                    self.assertEqual(binding["tabs"], set())
                collector.cache["agy-login"] = {"result": {"provider": "agy", "account": "one",
                    "observed_at": 1800000000, "windows": [{"id": "weekly", "remaining": 0,
                    "minutes": 10080, "reset_at": 1800003600}]}, "state": "Measured"}
                output = usage.render(collector.write(), now=1800000001, width=80, zone=timezone.utc)
                self.assertIn("Grok", output)
                self.assertIn("Claude", output)
                self.assertIn("Google", output)
                self.assertIn("0%", output)
                self.assertIn("09:00", output)
                self.assertNotIn("Fugu", output)
                if os.name == "nt":
                    self.assertEqual(collector.notices, {("grok", sources.CODEXBAR_WINDOWS): set()})
                for invalid in ({"excluded_providers": None, "pinned_providers": [{}]},):
                    field.write_json(root / "shared/usage-preferences.json", invalid)
                    with patch.object(runtime, "server_identity", return_value=server), \
                            patch.object(field, "snapshot", return_value=([], [], [])), \
                            patch.object(sources, "configured_fugu_scope", return_value=None), \
                            patch.object(sources, "configured_teamclaude_scope", return_value=None):
                        collector.scan()
                    self.assertEqual(collector.bindings, {})
            finally:
                collector.close()

    def setUp(self):
        # Collector fixtures do not use the machine's installed Fugu account.
        configured = patch.object(sources, "configured_fugu_scope", return_value=None)
        configured.start()
        self.addCleanup(configured.stop)

    def test_configured_fugu_stays_visible_after_agent_exit_and_deduplicates_open_tab(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); server = {"key": "server", "lifetime": "one"}
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            scope = {"key": "fugu-key", "provider": "fugu", "stamp": "stamp"}
            result = sources.parse_fugu({"window_seconds": 18000,
                "window_usage": {"usage_percent": 20},
                "weekly_usage": {"usage_percent": 35, "reset_at": 1800000600}}, "private-key", 1800000000)
            try:
                with patch.object(runtime, "server_identity", return_value=server), \
                        patch.object(field, "snapshot", return_value=([{"tab_id": "a"}], [
                            {"agent": "codex", "tab_id": "a", "pane_id": "p", "agent_status": "done"}], [])), \
                        patch.object(usage, "verified_scope", return_value=scope), \
                        patch.object(sources, "configured_fugu_scope", return_value=scope):
                    collector.scan()
                    self.assertEqual(len(collector.bindings), 1)
                    collector.cache["fugu-key"] = {"result": result, "state": "Measured"}
                    with patch.object(field, "snapshot", return_value=([], [], [])):
                        collector.scan()
                    snapshot = collector.write()
                self.assertEqual(len(snapshot["rows"]), 1)
                self.assertEqual(snapshot["rows"][0]["tabs"], 0)
                output = usage.render(snapshot, now=1800000030, width=61, zone=timezone.utc)
                self.assertIn("Fugu", output)
                self.assertIn("80%", output)
                self.assertIn("65%", output)
                self.assertNotIn("--", output.splitlines()[2])
                self.assertNotIn("private-key", (root / "shared/snapshot.json").read_text())
                with patch.object(runtime, "server_identity", return_value=server), \
                        patch.object(field, "snapshot", return_value=([], [], [])):
                    collector.scan()
                self.assertEqual(collector.write()["rows"], [])
                self.assertEqual(collector.cache, {})
            finally:
                collector.close()

    def test_configured_fugu_failure_and_rotation_hide_prior_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); server = {"key": "server", "lifetime": "one"}
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            try:
                with patch.object(runtime, "server_identity", return_value=server), \
                        patch.object(field, "snapshot", return_value=([], [], [])), \
                        patch.object(sources, "configured_fugu_scope", return_value={"key": "first", "provider": "fugu"}):
                    collector.scan()
                    collector.cache["first"] = {"result": {"account": "old-account", "windows": []}, "state": "Measured"}
                    with patch.object(sources, "configured_fugu_scope", return_value={"key": "second", "provider": "fugu"}):
                        collector.scan()
                    self.assertEqual(collector.cache, {})
                    self.assertEqual(collector.write()["rows"], [{"provider": "fugu", "state": "Reading usage", "tabs": 0}])
                    with patch.object(sources, "configured_fugu_scope", side_effect=sources.SourceError("Sign in required")):
                        collector.scan()
                    self.assertEqual(collector.write()["rows"], [{"provider": "fugu", "state": "Sign in required", "tabs": 0}])
            finally:
                collector.close()

    def test_agy_structured_quota_uses_remaining_fraction_without_model_turns(self):
        payload = {"status": "SUCCESS", "num_turns": 0, "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": .9064},
                {"id": "gemini-5h", "window": "5h", "remaining_fraction": .5847},
                {"id": "disabled", "window": "5h", "remaining_fraction": 0, "disabled": True}]},
            {"name": "Claude and GPT models", "buckets": [
                {"id": "other-weekly", "window": "weekly", "remaining_fraction": 0},
                {"id": "other-5h", "window": "5h", "remaining_fraction": 1, "disabled": True}]}]}}}
        scope = {"env": {"HOME": "/profile"}}
        row = sources.parse_agy(payload, scope, 1800000000)
        self.assertEqual([v["remaining"] for v in row["windows"]], [90.6, 58.5])
        output = usage.render({"rows": [dict(row, state="Measured")]}, now=1800000030, width=61)
        self.assertIn("Google", output)
        self.assertIn("58.5%", output)
        self.assertIn("90.6%", output)
        self.assertNotIn("Gemini Models", output)
        for turns in (1, None, False):
            with self.assertRaises(sources.SourceError):
                sources.parse_agy(dict(payload, num_turns=turns), scope, 0)
        bad = dict(payload, command={"name": "usage", "data": {"groups": [{"buckets": [
            {"window": "weekly", "remaining_fraction": "NaN"},
            {"window": "5h", "remaining_fraction": 2}]}]}})
        with self.assertRaises(sources.SourceError):
            sources.parse_agy(bad, scope, 0)

    def test_grok_saved_login_ignores_inherited_api_key_and_accepts_oauth_proxy(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            (home / ".grok").mkdir()
            (home / ".grok/auth.json").write_text("{}")
            process = {"argv": ["grok", "--api-key", "hidden"], "executable": str(home / "grok-1.0")}
            scope = sources.scope_for("grok", process, {"HOME": str(home), "XAI_API_KEY": "hidden", "XAI_BASE_URL": "https://other.invalid"})
            self.assertNotIn("hidden", json.dumps(scope))
            self.assertNotIn("XAI_API_KEY", scope["env"])
            row = {"provider": "grok", "source": "grok-cli-proxy", "usage": {
                "identity": {"accountEmail": "test@example.invalid"},
                "primary": {"usedPercent": 11, "windowMinutes": 10080}}}
            parsed = sources.parse_codexbar(row, "grok", 0)
            self.assertEqual(parsed["windows"][0]["remaining"], 89)
            with self.assertRaises(sources.SourceError):
                sources.parse_codexbar(dict(row, source="manual-cookie"), "grok", 0)

    def test_agy_probe_is_scoped_and_rejects_login_change(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            exe = home / "agy"
            exe.touch(); exe.chmod(0o700)
            token = home / ".gemini/antigravity-cli/antigravity-oauth-token"
            token.parent.mkdir(parents=True); token.write_text("first-login")
            scope = sources.scope_for("agy", {"argv": ["agy"], "executable": str(exe)},
                                      {"HOME": str(home), "GOOGLE_API_KEY": "hidden"})
            self.assertNotIn("hidden", json.dumps(scope))
            payload = {"status": "SUCCESS", "num_turns": 0, "command": {"name": "usage", "data": {
                "groups": [{"buckets": [{"window": "5h", "remaining_fraction": .7}]}]}}}
            with patch.object(runtime, "capture", return_value=(0, json.dumps(payload).encode())) as probe:
                self.assertEqual(sources.fetch(scope, home / "state", threading.Event())["windows"][0]["remaining"], 70)
                self.assertEqual(probe.call_args.args[0], [str(exe), "-p", "/usage", "--output-format", "json"])
                self.assertEqual(probe.call_args.kwargs["cwd"], str(home))
            def change_login(*args, **kwargs):
                token.write_text("another-login")
                return 0, json.dumps(payload).encode()
            with patch.object(runtime, "capture", side_effect=change_login):
                with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    sources.fetch(scope, home / "state", threading.Event())

    @unittest.skipIf(os.name == "nt", "macOS Keychain login; Windows has no pwd module")
    def test_agy_keychain_login_without_legacy_file_and_rotation(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            exe = home / "agy"
            exe.touch(); exe.chmod(0o700)
            def credential(token):
                data = json.dumps({"token": token, "id_token_email": "test@example.invalid"}).encode()
                return subprocess.CompletedProcess([], 0, b"go-keyring-base64:" + base64.b64encode(data), b"")
            with patch.object(sources.platform, "system", return_value="Darwin"), \
                    patch("pwd.getpwuid", return_value=type("User", (), {"pw_dir": str(home)})()), \
                    patch.object(sources.subprocess, "run", return_value=credential("private-first")) as keychain:
                scope = sources.scope_for("agy", {"argv": ["agy"], "executable": str(exe)}, {"HOME": str(home)})
                self.assertTrue(scope["agy_keychain"])
                self.assertNotIn("private-first", json.dumps(scope))
                self.assertNotIn("test@example.invalid", json.dumps(scope))
                keychain.return_value = credential("private-second")
                with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    sources.fetch(scope, home / "state", threading.Event())
                legacy = home / ".gemini/antigravity-cli/antigravity-oauth-token"
                legacy.parent.mkdir(parents=True)
                legacy.write_text("legacy-login")
                dual = sources.scope_for("agy", {"argv": ["agy"], "executable": str(exe)}, {"HOME": str(home)})
                keychain.return_value = credential("private-third")
                with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    sources.fetch(dual, home / "state", threading.Event())
                other = home / "other-profile"
                other.mkdir()
                with self.assertRaisesRegex(sources.SourceError, "Sign in required"):
                    sources.scope_for("agy", {"argv": ["agy"], "executable": str(exe)}, {"HOME": str(other)})
                with patch.dict(os.environ, {"HOME": str(other)}):
                    with self.assertRaisesRegex(sources.SourceError, "Sign in required"):
                        sources.scope_for("agy", {"argv": ["agy"], "executable": str(exe)}, {"HOME": str(other)})

    def test_probe_cleanup_timeout_is_a_failed_read(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            exe = home / "agy"
            exe.touch(); exe.chmod(0o700)
            token = home / ".gemini/antigravity-cli/antigravity-oauth-token"
            token.parent.mkdir(parents=True); token.write_text("login")
            scope = sources.scope_for("agy", {"argv": ["agy"], "executable": str(exe)}, {"HOME": str(home)})
            # runtime.stop_process can time out while reaping a probe on a busy machine.
            with patch.object(runtime, "capture", side_effect=subprocess.TimeoutExpired(["agy"], 2)):
                with self.assertRaisesRegex(sources.SourceError, "Last update failed"):
                    sources.fetch(scope, home / "state", threading.Event())

    @needs_tomllib
    def test_fugu_modern_and_legacy_profiles_bind_the_configured_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary); root = home / ".codex"; root.mkdir()
            exe = home / "codex"; exe.touch(); exe.chmod(0o700)
            provider = '[model_providers.sakana]\nbase_url = "https://api.sakana.ai/v1"\nenv_key = "SAKANA_API_KEY"\n'
            (root / "config.toml").write_text(provider)
            modern = root / "fugu.config.toml"; modern.write_text('model_provider = "sakana"\n')
            process = {"argv": ["codex", "-p", "fugu"], "executable": str(exe)}
            env = {"HOME": str(home), "SAKANA_API_KEY": "private-key", "OPENAI_API_KEY": "other-key"}
            scope = sources.scope_for("codex", process, env)
            self.assertEqual(scope["provider"], "fugu")
            self.assertEqual(scope["api_key"], "private-key")
            self.assertIn(str(modern), scope["files"])
            modern.unlink()
            (root / "config.toml").write_text(provider + '\n[profiles.fugu]\nmodel_provider = "sakana"\n')
            legacy = sources.scope_for("codex", process, env)
            self.assertEqual(legacy["provider"], "fugu")
            self.assertNotEqual(scope["key"], legacy["key"])
            with self.assertRaisesRegex(sources.SourceError, "^Sakana API key missing$") as missing:
                sources.scope_for("codex", process, {"HOME": str(home)})
            self.assertEqual(missing.exception.provider, "fugu")
            (root / "config.toml").write_text(provider.replace("api.sakana.ai", "other.invalid") +
                                             '\n[profiles.fugu]\nmodel_provider = "sakana"\n')
            with self.assertRaises(sources.SourceError):
                sources.scope_for("codex", process, env)

    def test_failed_fugu_profiles_keep_the_service_route(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary); root = home / ".codex"; root.mkdir()
            exe = home / "codex"; exe.touch(); exe.chmod(0o700)
            process = {"argv": ["codex", "-p", "fugu"], "executable": str(exe)}
            config = root / "config.toml"
            for text in (None, "[broken", "", 'model_providers = "wrong"',
                         '[profiles.fugu]\nmodel_provider = "sakana"\n[model_providers.sakana]\nbase_url = 123'):
                with self.subTest(config=text):
                    if text is None:
                        config.unlink(missing_ok=True)
                    else:
                        config.write_text(text)
                    with self.assertRaises(sources.SourceError) as failure:
                        sources.scope_for("codex", process, {"HOME": str(home)})
                    self.assertEqual(failure.exception.provider, "fugu")
            config.write_text("")
            (root / "fugu.config.toml").write_text("[broken")
            with self.assertRaises(sources.SourceError) as failure:
                sources.scope_for("codex", process, {"HOME": str(home)})
            self.assertEqual(failure.exception.provider, "fugu")
            self.assertEqual(sources.route_hint("codex", ["codex", "--profile=fugu-work"]), "fugu")
            self.assertEqual(sources.route_hint("codex", ["codex-fugu"]), "fugu")
            self.assertEqual(sources.route_hint("codex", ["codex"]), "codex")

    def test_fugu_process_inspection_failure_stays_out_of_openai_row(self):
        for argv, provider in ((["codex", "-p", "fugu"], "fugu"), (["codex"], "codex")):
            with self.subTest(argv=argv), \
                    patch.object(field, "control", return_value={"process_info": {
                        "shell_pid": 1, "foreground_processes": [{"pid": 2, "argv": argv}]}}), \
                    patch.object(runtime, "process_start", return_value="started"), \
                    patch.object(runtime, "process_environment", side_effect=RuntimeError("unavailable")):
                with self.assertRaises(sources.SourceError) as failure:
                    usage.verified_scope("herdr", "codex", {"pane_id": "p"})
                self.assertEqual(failure.exception.provider, provider)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); server = {"key": "server", "lifetime": "one"}
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            try:
                with patch.object(runtime, "server_identity", return_value=server), \
                        patch.object(field, "snapshot", return_value=([{"tab_id": "a"}], [
                            {"agent": "codex", "tab_id": "a", "pane_id": "p"}], [])), \
                        patch.object(usage, "verified_scope", side_effect=sources.SourceError("Account unknown", provider="fugu")):
                    collector.scan()
                self.assertEqual(collector.write()["rows"], [{"provider": "fugu", "state": "Account unknown", "tabs": 1}])
            finally:
                collector.close()

    def test_fugu_usage_percent_is_used_not_remaining(self):
        payload = {"plan": "max", "window_seconds": 18000,
                   "window_usage": {"usage_percent": 6.0848578}, "weekly_usage": {"usage_percent": 55.0257938}}
        row = sources.parse_fugu(payload, "private-key", 1800000000)
        self.assertEqual([v["remaining"] for v in row["windows"]], [93.9, 45])
        self.assertEqual([v["minutes"] for v in row["windows"]], [300, 10080])
        self.assertNotIn("private-key", json.dumps(row))
        self.assertNotIn("plan", row)
        for bad in ({}, {"weekly_usage": {"usage_percent": "NaN"}}, {"window_usage": {"usage_percent": -1}}):
            with self.assertRaises(sources.SourceError):
                sources.parse_fugu(bad, "private-key", 0)

    def test_codex_preserves_pools_without_default_duplicate(self):
        row = measured()
        self.assertEqual([v["remaining"] for v in row["windows"]], [79, 10, 95])
        self.assertEqual(row["credits"][0]["balance"], 12)
        self.assertNotIn("account-one", json.dumps(row))
        for identity in (None, "", " "):
            with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                sources.parse_codex({"type": "chatgpt"}, limits(identity), 0)
        with self.assertRaises(sources.SourceError):
            sources.parse_codex({"type": "apiKey"}, limits(), 0)

    def test_missing_and_invalid_windows_are_not_full(self):
        for used in (None, -1, 101, "NaN", "inf", True):
            self.assertIsNone(sources.window({"usedPercent": used}, "Weekly", "a"))
        self.assertEqual(sources.window({"usedPercent": 100}, "Weekly", "a")["remaining"], 0)

    def test_codexbar_identity_sources_and_four_antigravity_windows(self):
        row = {"provider": "claude", "source": "claude", "usage": {
            "identity": {"accountEmail": "test@example.invalid"}, "primary": {"usedPercent": 10}}}
        auth = {"loggedIn": True, "email": "test@example.invalid", "orgId": "org", "subscriptionType": "max"}
        self.assertEqual(sources.parse_codexbar([row], "claude", 0, auth)["plan"], "max")
        for mutation in ({"source": "web"}, {"usage": {"primary": {"usedPercent": 10}}}):
            with self.assertRaises(sources.SourceError):
                sources.parse_codexbar(dict(row, **mutation), "claude", 0, auth)
        with self.assertRaises(sources.SourceError):
            sources.parse_codexbar(row, "claude", 0, dict(auth, email="other@example.invalid"))
        grok = dict(row, provider="grok", source="grok-web")
        self.assertEqual(sources.parse_codexbar(grok, "grok", 0)["source"], "grok-web")
        agy = dict(row, provider="antigravity", source="cli", usage=dict(row["usage"], extraRateWindows=[
            {"id": str(i), "title": f"Pool {i}", "window": {"usedPercent": i}} for i in range(4)]))
        self.assertEqual(len(sources.parse_codexbar(agy, "antigravity", 0)["windows"]), 4)

    def test_auth_failure_differs_from_missing_account_identity(self):
        scope = {"executable": "claude", "env": {}}
        for data, state in (({"loggedIn": False}, "Sign in required"),
                            ({"loggedIn": True, "email": ""}, "Account unknown")):
            with patch.object(runtime, "capture", return_value=(0, json.dumps(data).encode())):
                with self.assertRaisesRegex(sources.SourceError, state):
                    sources.auth_status(scope, time.monotonic() + 1, threading.Event())

    def test_scope_rejects_ambient_account_and_overrides(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            exe = home / "codex"
            exe.touch()
            exe.chmod(0o700)
            process = {"argv": ["codex", "-m", "gpt-6-astra"], "executable": str(exe)}
            for env in ({}, {"HOME": "relative"}, {"HOME": str(home), "OPENAI_API_KEY": "secret"}):
                with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    sources.scope_for("codex", process, env)
            scope = sources.scope_for("codex", process, {"HOME": str(home), "UNRELATED_SECRET": "secret"})
            self.assertNotIn("secret", json.dumps(scope))
            with self.assertRaisesRegex(sources.SourceError, "Limits unavailable"):
                sources.scope_for("codex", dict(process, argv=["codex", "-p", "fugu"]), {"HOME": str(home)})

    @needs_tomllib
    def test_codex_settings_for_another_provider_are_not_openai(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            exe = home / "codex"
            exe.touch()
            exe.chmod(0o700)
            process = {"argv": ["codex", "-m", "gpt-6-astra"], "executable": str(exe)}
            (home / ".codex").mkdir()
            (home / ".codex/config.toml").write_text('model_provider = "fugu"')
            with self.assertRaisesRegex(sources.SourceError, "Limits unavailable"):
                sources.scope_for("codex", process, {"HOME": str(home)})

    def test_membership_includes_idle_tabs_in_other_workspaces(self):
        agents = [{"agent": "codex", "tab_id": "a", "pane_id": "1", "agent_status": "idle"},
                  {"agent": "codex", "tab_id": "a", "pane_id": "2", "agent_status": "done"},
                  {"agent": "grok", "tab_id": "b", "pane_id": "3"},
                  {"agent": "claude", "tab_id": "closed", "pane_id": "4"}]
        self.assertEqual(set(usage.eligible([{"tab_id": "a"}, {"tab_id": "b"}], agents)), {"codex", "grok"})

    def test_collector_agy_binds_profile_and_deduplicates_tabs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            server = {"key": "server", "lifetime": "one"}
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            tabs = [{"tab_id": "a"}, {"tab_id": "b"}]
            agents = [{"agent": "agy", "tab_id": "a", "pane_id": "1"},
                      {"agent": "agy", "tab_id": "a", "pane_id": "2"},
                      {"agent": "agy", "tab_id": "b", "pane_id": "3"}]
            try:
                with patch.object(runtime, "server_identity", return_value=server), patch.object(field, "snapshot", return_value=(tabs, agents, [])), \
                        patch.object(usage, "verified_scope", return_value={"key": "agy-profile", "provider": "agy"}):
                    collector.scan()
                self.assertEqual(collector.write()["rows"], [{"provider": "agy", "state": "Reading usage", "tabs": 2}])
                with patch.object(runtime, "server_identity", return_value=server), patch.object(field, "snapshot", side_effect=RuntimeError()):
                    collector.scan()
                self.assertEqual(collector.write()["rows"][0]["tabs"], 2)
                with patch.object(runtime, "server_identity", return_value=dict(server, lifetime="two")), patch.object(field, "snapshot", side_effect=RuntimeError()):
                    collector.scan()
                self.assertEqual(collector.write()["rows"], [])
            finally:
                collector.close()

    def test_windows_dependency_state_keeps_agy_identity_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            server = {"key": "server", "lifetime": "one"}
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            tabs = [{"tab_id": provider} for provider in ("claude", "grok", "agy")]
            agents = [{"agent": tab["tab_id"], "tab_id": tab["tab_id"], "pane_id": "p"} for tab in tabs]
            try:
                with patch.object(usage.os, "name", "nt"), patch.object(runtime, "server_identity", return_value=server), \
                        patch.object(field, "snapshot", return_value=(tabs, agents, [])), \
                        patch.object(usage, "verified_scope", side_effect=sources.SourceError("Account unknown")):
                    collector.scan()
                rows = {row["provider"]: row["state"] for row in collector.write()["rows"]}
                # Claude reads its own /usage, so on Windows only Grok stops at the missing CodexBar build.
                self.assertEqual(rows, {"agy": "Account unknown", "claude": "Account unknown", "grok": "CodexBar has no Windows build"})
            finally:
                collector.close()

    def test_accounts_group_tabs_and_late_response_is_discarded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            collector = usage.Collector(root / "state", root / "shared", "herdr", {"key": "s", "lifetime": "l"})
            collector.validated = True
            try:
                for key, tabs, account in (("a", {"1", "2"}, "one"), ("b", {"2", "3"}, "one"), ("c", {"4"}, "two")):
                    collector.bindings[key] = {"scope": {"key": key, "provider": "codex", "stamp": "stamp"}, "tabs": tabs}
                    collector.cache[key] = {"result": measured(account), "state": "Measured"}
                rows = collector.write()["rows"]
                self.assertEqual(sorted(row["tabs"] for row in rows), [1, 3])
                future = Future()
                generation = collector.generation(collector.bindings["a"])
                collector.pending["a"] = future, generation
                collector.bindings["a"]["tabs"] = {"new"}
                future.set_result(measured("wrong"))
                collector.drain()
                self.assertEqual(collector.cache["a"]["result"]["account"], measured("one")["account"])
                collector.pending["gone"] = future, generation
                collector.drain()
                self.assertNotIn("gone", collector.cache)
            finally:
                collector.close()

    def test_failures_keep_age_and_honor_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            collector = usage.Collector(root / "state", root / "shared", "herdr", {"key": "s"})
            try:
                entry = {"scope": {"key": "a", "provider": "codex", "stamp": "stamp"}, "tabs": {"tab"}}
                collector.bindings["a"] = entry
                collector.cache["a"] = {"result": measured(), "failures": 0}
                for delay in (120, 240, 300):
                    future = Future()
                    future.set_exception(sources.SourceError("Last update failed"))
                    collector.pending["a"] = future, collector.generation(entry)
                    with patch.object(usage.time, "time", return_value=100):
                        collector.drain()
                    self.assertEqual(collector.cache["a"]["next_at"], 100 + delay)
                    self.assertEqual(collector.cache["a"]["result"]["observed_at"], 1800000000)
                future = Future()
                future.set_exception(sources.SourceError("Last update failed", 900))
                collector.pending["a"] = future, collector.generation(entry)
                with patch.object(usage.time, "time", return_value=100):
                    collector.drain()
                self.assertEqual(collector.cache["a"]["next_at"], 1000)
            finally:
                collector.close()

    def test_unexpected_parse_error_does_not_stop_other_reads(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            collector = usage.Collector(root / "state", root / "shared", "herdr", {"key": "s"})
            self.addCleanup(collector.close)
            collector.validated = True
            for key, provider in (("bad", "teamclaude"), ("good", "codex")):
                scope = {"key": key, "provider": provider, "files": []}
                scope["stamp"] = sources.current_stamp(scope)
                entry = {"scope": scope, "tabs": set()}
                collector.bindings[key] = entry
                future = Future()
                collector.pending[key] = future, collector.generation(entry)
                if key == "bad":
                    future.set_exception(TypeError("Unexpected quota payload"))
                else:
                    future.set_result(measured())
            collector.drain()
            rows = {row["provider"]: row["state"] for row in collector.write()["rows"]}
            self.assertEqual(rows, {"teamclaude": "Last update failed", "codex": "Measured"})

    def test_stale_and_expired_resets_do_not_change_usage(self):
        row = dict(measured(), state="Last update failed", tabs=2)
        row["windows"][1]["reset_text"] = "next Tuesday"
        output = usage.render({"rows": [row]}, now=1800000300, width=28)
        self.assertIn("Waiting for fresh", output)
        self.assertIn("79%*", output)
        self.assertNotIn("next Tuesday", output)
        self.assertNotIn("Reset", output)
        self.assertTrue(all(len(line) <= 28 for line in output.splitlines()))
        with patch.object(field, "ZoneInfo", side_effect=field.ZoneInfoNotFoundError()):
            self.assertIn("79%*", usage.render({"rows": [row]}, now=1800000300))

    def test_table_groups_services_and_keeps_accounts_and_unknowns(self):
        first = dict(measured("one"), state="Measured", tabs=18)
        second = dict(measured("two"), state="Measured", tabs=3)
        snapshot = {"rows": [first, second, {"provider": "codex", "tabs": 7, "state": "Account unknown"},
                             {"provider": "agy", "tabs": 2, "state": "Account unknown"}]}
        output = usage.render(snapshot, now=1800000030, width=88)
        self.assertEqual(sum(line.startswith("OpenAI ") for line in output.splitlines()), 1)
        self.assertEqual(sum(line.startswith("Google ") for line in output.splitlines()), 1)
        self.assertNotIn(first["account"][:6], output)
        self.assertNotIn(second["account"][:6], output)
        self.assertEqual(output.count("79%"), 1)
        self.assertEqual(output.count("Account unknown"), 1)
        self.assertNotIn("agent", output)
        self.assertNotIn("tabs", output)
        for width in (20, 28, 32, 38, 39, 43, 44, 49, 50, 61, 88):
            plain = usage.render(snapshot, now=1800000030, width=width)
            self.assertTrue(all(len(line) <= width for line in plain.splitlines()), (width, plain))

    def test_percentage_table_omits_details_and_uses_lowest_allowance(self):
        row = dict(measured(), state="Measured", tabs=4, plan="promax")
        row["windows"] += [{"id": "other-week", "label": "Model identifier", "minutes": 10080,
                            "remaining": 2, "reset_at": 1800003600}]
        output = usage.render({"rows": [row]}, now=1800000030, width=61)
        self.assertIn("Session left", output)
        self.assertIn("Week left", output)
        self.assertIn("79%", output)
        self.assertIn("2%", output)
        self.assertNotIn("10%", output)
        for hidden in ("promax", "credits", "Updated", "Native", "Model identifier", row["account"][:6], "█", "░"):
            self.assertNotIn(hidden, output)
        self.assertIn("Week resets", output)

    def test_weekly_reset_follows_lowest_percentage_across_logins(self):
        now = 1704067200  # Monday, January 1, 2024, 00:00 UTC.
        rows = [dict(measured("one"), state="Measured", observed_at=now),
                dict(measured("two"), state="Measured", observed_at=now)]
        rows[0]["windows"] = [
            {"id": "session", "label": "Session", "minutes": 300, "remaining": 5, "reset_at": now + 3600},
            {"id": "week", "label": "Weekly", "minutes": 10080, "remaining": 10, "reset_at": now + 86400}]
        rows[1]["windows"] = [{"id": "week", "label": "Weekly", "minutes": 10080,
                               "remaining": 5, "reset_at": 1704626100}]
        output = usage.render({"rows": rows}, now=now, width=61,
                              zone=timezone(timedelta(hours=-5), "EST"))
        self.assertEqual(sum(line.startswith("OpenAI ") for line in output.splitlines()), 1)
        self.assertIn("Sun 06:15 EST", output)
        self.assertNotIn("Mon 19:00", output)
        self.assertNotIn("Sun 20:00", output)

    def test_weekly_reset_handles_ties_missing_and_expired_times(self):
        now = 1704067200
        for resets, expected in (((1704626100, 1704626100), "Sun 11:15 UTC"),
                                 ((1704626100, 1704539700), "Varies"),
                                 ((1704626100, None), "--"),
                                 ((None, None), "--"),
                                 ((1704626100, now - 1), "--")):
            with self.subTest(resets=resets):
                row = dict(measured(), state="Measured", observed_at=now)
                row["windows"] = [{"id": str(index), "label": "Weekly", "minutes": 10080,
                                    "remaining": 10, "reset_at": reset} for index, reset in enumerate(resets)]
                output = usage.render({"rows": [row]}, now=now, width=61, zone=timezone.utc)
                self.assertTrue(output.splitlines()[2].endswith(expected), output)
                if now - 1 in resets:
                    self.assertIn("10%*", output)
                    self.assertIn("Waiting for fresh limits", output)
                row["windows"].reverse()
                self.assertEqual(usage.render({"rows": [row]}, now=now, width=61, zone=timezone.utc), output)

    def test_claude_absent_session_does_not_copy_weekly_limit(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo("America/New_York")
            expected_reset = 1795338000
        except ZoneInfoNotFoundError:
            expected_reset = None
        now = 1794869400
        auth = {"loggedIn": True, "email": "test@example.invalid", "orgId": "org", "subscriptionType": "max"}
        payload = {"is_error": False, "num_turns": 0, "subtype": "success", "result":
                   "Current week (all models): 61% used · resets Nov 22 at 4am (America/New_York)\n"
                   "Current week (Fable): 100% used · resets Nov 22 at 4am (America/New_York)\n"}
        row = dict(sources.parse_claude(payload, now, auth), state="Measured")
        self.assertEqual(len(row["windows"]), 2)
        self.assertFalse(any(w["id"] == "primary" for w in row["windows"]))
        self.assertEqual(row["windows"][0]["reset_at"], expected_reset)
        output = usage.render({"rows": [row]}, now=now, width=61, zone=timezone.utc)
        line = next(line for line in output.splitlines() if line.startswith("Claude ") and "week left" not in line)
        self.assertIn("--", line)
        self.assertIn("39%", line)
        self.assertNotIn("0%", line)
        self.assertIn("Claude Fable: 0% week left", output)
        row["windows"].reverse()
        self.assertEqual(usage.render({"rows": [row]}, now=now, width=61, zone=timezone.utc), output)
        payload["result"] = "Current session: 12% used\n" + payload["result"]
        row = dict(sources.parse_claude(payload, now, auth), state="Measured")
        self.assertEqual(next(w for w in row["windows"] if w["id"] == "primary")["remaining"], 88)
        self.assertIn("88%", usage.render({"rows": [row]}, now=now, width=61, zone=timezone.utc))
        legacy = dict(payload, result="Current week (all models): 82% used - resets Aug 23 at 4:59am")
        self.assertEqual(sources.parse_claude(legacy, now, auth)["windows"][0]["remaining"], 18)
        # Claude Code 2.1.345 puts the week's day between the use and the reset.
        dated = dict(payload, result="Current week (all models): 68% used · day 1 of 7 · resets Nov 22 at 4am (America/New_York)")
        week = sources.parse_claude(dated, now, auth)["windows"][0]
        self.assertEqual((week["id"], week["remaining"], week["reset_at"]), ("secondary", 32, expected_reset))

        note = "Reset time needs the tzdata Python package"
        with patch("zoneinfo.ZoneInfo", side_effect=ZoneInfoNotFoundError):
            missing = dict(sources.parse_claude(payload, now, auth), state="Measured")
            self.assertIsNone(missing["windows"][1]["reset_at"])
            output = usage.render({"rows": [missing]}, now=now, width=61)
            table, models = output.split("Claude Fable:")
            self.assertIn("39% " + note, " ".join(table.split()))
            self.assertIn("0% week left; " + note, " ".join(models.split()))

            for invalid in ("Feb 31 at 4am", "Nov 22 at 4:99am"):
                with self.subTest(reset=invalid):
                    malformed = dict(dated, result=dated["result"].replace("Nov 22 at 4am", invalid))
                    row = dict(sources.parse_claude(malformed, now, auth), state="Measured")
                    self.assertIn("32% --", " ".join(usage.render({"rows": [row]}, now=now, width=61).split()))

            session = "Current session: 12% used · resets Nov 22 at 4am (America/New_York)\n"
            winner = dict(sources.parse_claude(dict(legacy, result=session + legacy["result"]), now, auth),
                          state="Measured")
            self.assertIsNone(winner["windows"][0]["reset_at"])
            other = dict(sources.parse_claude(dated, now, dict(auth, email="other@example.invalid")), state="Measured")
            output = usage.render({"rows": [winner, other]}, now=now, width=61)
            self.assertIn("18% --", " ".join(output.split()))
            self.assertNotIn("tzdata", output)

        unknown = dict(dated, result=dated["result"].replace("America/New_York", "Unknown/Zone"))
        with patch("zoneinfo.ZoneInfo", side_effect=lambda key: timezone.utc if key == "America/New_York" else ZoneInfo(key)):
            row = dict(sources.parse_claude(unknown, now, auth), state="Measured")
        output = usage.render({"rows": [row]}, now=now, width=61)
        self.assertIn("32% --", " ".join(output.split()))
        self.assertNotIn("tzdata", output)
        for mutation in ({"is_error": True}, {"num_turns": 1}, {"num_turns": False}, {"subtype": "error"},
                         {"result": "Current week (all models): 101% used"}, {"result": "Total cost: $0.00"}):
            with self.subTest(mutation=mutation), self.assertRaises(sources.SourceError):
                sources.parse_claude(dict(payload, **mutation), now, auth)

    @patch("zoneinfo.ZoneInfo", return_value=timezone.utc)
    def test_claude_reset_uses_nearest_year_across_new_year(self, _zone):
        auth = {"loggedIn": True, "email": "test@example.invalid"}
        payload = {"is_error": False, "num_turns": 0, "subtype": "success"}
        december = dict(payload, result="Current week (all models): 67% used · resets Dec 31 at 9am (UTC)")
        january = dict(payload, result="Current week (all models): 67% used · resets Jan 1 at 9am (UTC)")
        row = dict(sources.parse_claude(december, 1798761600, auth), state="Measured")
        self.assertEqual(row["windows"][0]["reset_at"], 1798707600)
        output = usage.render({"rows": [row]}, now=1798761600, width=61, zone=timezone.utc)
        self.assertIn("33%* --", " ".join(output.split()))
        self.assertIn("Waiting for fresh limits: Claude", output)
        self.assertEqual(sources.parse_claude(january, 1798707600, auth)["windows"][0]["reset_at"], 1798794000)

    def test_claude_new_year_and_leap_day_resets_in_the_reported_zone(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        auth = {"loggedIn": True, "email": "test@example.invalid"}
        for zone, reset, observed, expected in (
            ("Pacific/Kiritimati", "Dec 31 at 11:30pm", 1798713000, 1798709400),
            ("America/Los_Angeles", "Jan 1 at 12:30am", 1798788600, 1798792200),
            ("America/New_York", "Feb 29 at 4am", 1803805200, None),  # Feb 28, 2027
            ("America/New_York", "Feb 29 at 4am", 1835341200, 1835427600),  # Feb 28, 2028
            ("America/New_York", "Feb 29 at 4am", 1835514000, 1835427600),  # Mar 1, 2028
        ):
            with self.subTest(zone=zone, observed=observed):
                try:
                    ZoneInfo(zone)
                except ZoneInfoNotFoundError:
                    expected = None
                payload = {"is_error": False, "num_turns": 0, "subtype": "success",
                           "result": f"Current week (all models): 67% used · resets {reset} ({zone})"}
                week = sources.parse_claude(payload, observed, auth)["windows"][0]
                self.assertEqual(week["reset_at"], expected)

    def test_claude_reads_its_own_usage_on_every_system(self):
        # Claude doesn't need CodexBar, so Windows reads it the same way: npm's claude.cmd launcher, a home from
        # USERPROFILE (Windows sets no HOME), and SYSTEMROOT, without which a Windows child has no network.
        auth = {"loggedIn": True, "email": "test@example.invalid", "orgId": "org", "subscriptionType": "max"}
        payload = {"is_error": False, "num_turns": 0, "subtype": "success",
                   "result": "Current week (all models): 61% used · resets Nov 22 at 4am (America/New_York)\n"}
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            exe = home / ("claude.cmd" if os.name == "nt" else "claude")
            exe.touch(); exe.chmod(0o700)
            env = {"USERPROFILE" if os.name == "nt" else "HOME": str(home), "SYSTEMROOT": "C:\\Windows"}
            scope = sources.scope_for("claude", {"argv": [str(exe)], "executable": str(exe)}, sources.agent_env("claude", env))
            self.assertEqual(scope["env"]["SYSTEMROOT"], "C:\\Windows")
            with patch.object(sources, "resolve_codexbar", side_effect=AssertionError("direct claude read")), \
                    patch.object(sources, "auth_status", return_value=auth), \
                    patch.object(runtime, "capture", return_value=(0, json.dumps(payload).encode())) as probe:
                fetched = sources.fetch(scope, home / "state", threading.Event())
            self.assertEqual(probe.call_args.args[0], [str(exe), "/usage", "-p", "--output-format", "json"])
            self.assertEqual(probe.call_args.kwargs["cwd"], str(home))
            self.assertEqual(fetched["source"], "claude")
            other = dict(auth, email="other@example.invalid")
            with patch.object(sources, "auth_status", side_effect=[auth, other]), \
                    patch.object(runtime, "capture", return_value=(0, json.dumps(payload).encode())):
                with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    sources.fetch(scope, home / "state", threading.Event())
            with patch.object(sources, "auth_status", return_value=auth), \
                    patch.object(runtime, "capture", return_value=(1, b"")):
                with self.assertRaisesRegex(sources.SourceError, "Last update failed"):
                    sources.fetch(scope, home / "state", threading.Event())

    def test_claude_model_tied_accounts_and_expired_reset(self):
        now = 1794869400
        first = dict(measured(), provider="claude", state="Measured", observed_at=now,
                     windows=[{"id": "fable", "label": "Fable only", "scope": "model", "minutes": 10080,
                               "remaining": 0, "reset_at": now + 86400}])
        second = dict(first, windows=[dict(first["windows"][0], reset_at=now + 172800)])
        output = usage.render({"rows": [first, second]}, now=now, width=61)
        self.assertIn("Claude Fable: 0% week left; resets Varies.", output)
        self.assertEqual(output, usage.render({"rows": [second, first]}, now=now, width=61))
        first["windows"][0]["reset_at"] = now - 1
        expired = usage.render({"rows": [first]}, now=now, width=61)
        self.assertIn("Claude Fable: 0%* week left; resets --.", expired)
        self.assertIn("Waiting for fresh limits: Claude.", expired)

    def test_codex_reset_credits_give_the_count_and_the_oldest_expiry(self):
        def credit(expires, status="available"):
            return {"id": "private-id", "grantedAt": 1, "resetType": "codexRateLimits", "status": status, "expiresAt": expires}
        for summary, expected in (
                ({"availableCount": 2, "credits": [credit(1800500000), credit(1800100000), credit(1, "redeemed")]},
                 {"count": 2, "expiry_known": True, "expires_at": 1800100000}),
                # Only the count came back, or the list was capped: the oldest isn't guessed.
                ({"availableCount": 2, "credits": None}, {"count": 2, "expiry_known": False, "expires_at": None}),
                ({"availableCount": 2, "credits": [credit(1800100000)]}, {"count": 2, "expiry_known": False, "expires_at": None}),
                ({"availableCount": 1, "credits": [credit(None)]}, {"count": 1, "expiry_known": True, "expires_at": None}),
                ({"availableCount": 0, "credits": []}, {"count": 0, "expiry_known": True, "expires_at": None}),
                # An expiry that can't be read is unknown, never "no expiry".
                ({"availableCount": 1, "credits": [credit("soon")]}, {"count": 1, "expiry_known": False, "expires_at": None}),
                ({"availableCount": 1, "credits": [credit(0)]}, {"count": 1, "expiry_known": False, "expires_at": None}),
                ({"availableCount": 1, "credits": [credit("2027-01-15T08:00:00Z")]},
                 {"count": 1, "expiry_known": True, "expires_at": 1800000000.0}),
                (None, None), ({"availableCount": True}, None), ({"availableCount": -1}, None)):
            with self.subTest(summary=summary):
                self.assertEqual(sources.parse_reset_credits(summary), expected)
        data = dict(limits(), rateLimitResetCredits={"availableCount": 1, "credits": [credit(1800100000)]})
        result = sources.parse_codex({"type": "chatgpt"}, data, 1800000000)
        self.assertEqual(result["resets"], {"count": 1, "expiry_known": True, "expires_at": 1800100000})
        self.assertNotIn("private-id", json.dumps(result))
        self.assertNotIn("resets", measured())

    def test_reset_columns_appear_only_when_a_service_has_a_reset(self):
        now = 1800000000
        def codex(count, expires=now + 6 * 86400, known=True, account="one"):
            return dict(measured(account), state="Measured", observed_at=now,
                        resets={"count": count, "expiry_known": known, "expires_at": expires})
        claude = {"provider": "claude", "state": "Measured", "observed_at": now, "account": "c",
                  "windows": [{"id": "secondary", "minutes": 10080, "remaining": 55, "reset_at": now + 3600, "scope": "service"}]}
        heading = lambda output: output.splitlines()[0]
        for rows in ([claude], [claude, codex(0)]):
            self.assertNotIn("Resets", usage.render({"rows": rows}, now=now, width=88, zone=timezone.utc))
        output = usage.render({"rows": [claude, codex(2)]}, now=now, width=88, zone=timezone.utc)
        self.assertTrue(heading(output).endswith("Week resets       Resets  Expires"))
        lines = output.splitlines()
        self.assertRegex(next(line for line in lines if line.startswith("OpenAI")), r"\s2  Jan 21$")
        self.assertRegex(next(line for line in lines if line.startswith("Claude")), r"\s--  --$")
        for rows, cells in (([codex(1, None)], r"\s1  No expiry$"), ([codex(2, None, False)], r"\s2  --$"),
                            ([codex(1, now + 9 * 86400), codex(2, now + 6 * 86400, account="two")], r"\s3  Jan 21$"),
                            ([codex(1, now + 9 * 86400), codex(1, None, False, account="two")], r"\s2  --$"),
                            # A date already past, or a login that didn't report resets, leaves it unknown.
                            ([codex(2, now - 60)], r"\s2  --$"),
                            ([codex(1, now + 9 * 86400), dict(measured("two"), state="Measured", observed_at=now)], r"\s1  --$"),
                            ([codex(1, now + 9 * 86400), {"provider": "codex", "state": "Reading usage", "tabs": 1}], r"\s1  --$")):
            with self.subTest(rows=len(rows), cells=cells):
                table = usage.render({"rows": rows}, now=now, width=88, zone=timezone.utc).splitlines()
                self.assertRegex(next(line for line in table if line.startswith("OpenAI")), cells)
        # Too narrow for the two columns: the table stays as it is, with one line under it.
        narrow = usage.render({"rows": [claude, codex(2)]}, now=now, width=68, zone=timezone.utc)
        self.assertNotIn("Resets", heading(narrow))
        self.assertIn("OpenAI: 2 resets. The oldest expires Jan 21.", narrow)
        self.assertIn("OpenAI: 1 reset. It doesn't expire.", usage.render({"rows": [codex(1, None)]}, now=now, width=40))
        self.assertIn("OpenAI: 2 resets.\n", usage.render({"rows": [codex(2, None, False)]}, now=now, width=40))
        # The note is information, so it isn't drawn in the warning color.
        self.assertIn("\nOpenAI: 2 resets. The oldest", usage.render({"rows": [codex(2)]}, now=now, width=60, color=True, zone=timezone.utc))
        for width in range(20, 121):
            for rows in ([claude], [claude, codex(2)]):
                output = usage.render({"rows": rows}, now=now, width=width, zone=timezone.utc)
                # The reset columns leave the rest of the layout as it was.
                self.assertEqual("Percent left." in output, width < 32, (width, output))
                for line in output.splitlines():
                    self.assertLessEqual(len(line), width, (width, line))

    def test_failed_higher_allowance_login_stays_visible_without_resets(self):
        now = 1800000000
        fresh = dict(measured("fresh"), state="Measured", observed_at=now)
        cached = dict(measured("cached"), state="Last update failed", observed_at=now)
        for window in cached["windows"]:
            window["remaining"] = 99
        for row in (fresh, cached):
            for window in row["windows"]:
                window["reset_at"] = now + 3600
        output = usage.render({"rows": [fresh, cached]}, now=now, width=88)
        self.assertIn("Waiting for fresh limits: OpenAI", output)
        self.assertNotIn("99%", output)

    def test_stale_resets_on_a_higher_allowance_login_are_not_reported_as_current(self):
        now = 1800000000
        fresh = dict(measured("fresh"), state="Measured", observed_at=now)
        for window in fresh["windows"]:
            window["reset_at"] = now + 3600
        stale = dict(measured("stale"), state="Last update failed", observed_at=now - 121,
                     resets={"count": 2, "expiry_known": True, "expires_at": now + 6 * 86400})
        for window in stale["windows"]:
            window["remaining"] = 99
        for width in (60, 88):
            output = usage.render({"rows": [fresh, stale]}, now=now, width=width, zone=timezone.utc)
            with self.subTest(width=width):
                self.assertIn("Waiting for fresh limits", output)
                self.assertNotIn("2 resets", output)
                self.assertNotIn("Jan 21", output)

    def test_a_newer_reading_without_resets_drops_the_older_resets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            collector = usage.Collector(root / "state", root / "shared", "herdr", {"key": "server", "lifetime": "one"})
            try:
                collector.validated = True
                older = dict(measured(), observed_at=1800000000, resets={"count": 2, "expiry_known": True, "expires_at": 1800100000})
                newer = dict(measured(), observed_at=1800000060)
                for key, result in (("a", older), ("b", newer)):
                    collector.bindings[key] = {"scope": {"key": key, "provider": "codex"}, "tabs": {key}}
                    collector.cache[key] = {"result": result, "state": "Measured"}
                rows = collector.write()["rows"]
                self.assertEqual(len(rows), 1)
                self.assertNotIn("resets", rows[0])
            finally:
                collector.close()

    def test_partial_unreadable_tabs_do_not_warn_when_plan_is_measured(self):
        row = dict(measured(), state="Measured")
        for state in ("Account unknown", "Limits unavailable", "Reading usage", *sources.DEPENDENCY_STATES):
            with self.subTest(state=state):
                notice = {"provider": "codex", "state": state}
                plain = usage.render({"rows": [row]}, now=1800000030, width=61)
                self.assertEqual(usage.render({"rows": [row, notice]}, now=1800000030, width=61), plain)
                self.assertIn(state, " ".join(usage.render({"rows": [notice]}, now=1800000030, width=61).split()))
        for state in ("Last update failed", "Sign in required"):
            notice = {"provider": "codex", "state": state}
            self.assertIn(f"OpenAI: {state}.", usage.render({"rows": [row, notice]}, now=1800000030, width=61))

    def test_percentages_align_right_and_resets_are_not_dimmed(self):
        now = 1704067200
        row = dict(measured(), state="Measured", observed_at=now)
        row["windows"] = [{"id": "week", "label": "Weekly", "minutes": 10080,
                            "remaining": 87.3, "reset_at": now + 3600}]
        other = dict(row, provider="grok", windows=[dict(row["windows"][0], remaining=9)])
        plain = usage.render({"rows": [row, other]}, now=now, width=61, zone=timezone.utc)
        lines = plain.splitlines()
        self.assertEqual(lines[2].index("87.3%") + 5, lines[3].index("9%") + 2)
        with patch.dict(os.environ, {"TERM": "xterm"}):
            os.environ.pop("NO_COLOR", None)
            colored = usage.render({"rows": [row]}, now=now, width=61, color=True, zone=timezone.utc)
            self.assertIn("Mon 01:00 UTC", colored)
            self.assertNotIn("\033[2mMon", colored)

    def test_weekly_reset_timezones_and_narrow_layout(self):
        now = 1704067200
        row = dict(measured(), state="Measured", observed_at=now)
        row["windows"] = [{"id": "week", "label": "Weekly", "minutes": 10080,
                            "remaining": 40, "reset_at": now + 3600}]
        for zone, expected in ((timezone.utc, "Mon 01:00 UTC"),
                               (timezone(timedelta(hours=-5), "EST"), "Sun 20:00 EST"),
                               (timezone(timedelta(hours=5, minutes=30)), "Mon 06:30 +0530")):
            with self.subTest(zone=zone):
                for width in (39, 49, 50, 61):
                    output = usage.render({"rows": [row]}, now=now, width=width, zone=zone)
                    self.assertIn(expected, output)
                    self.assertTrue(all(len(line) <= width for line in output.splitlines()), output)
        output = usage.render({"rows": [row]}, now=now, width=38, zone=timezone.utc)
        self.assertNotIn("Mon 01:00", output)
        self.assertIn("Widen pane for weekly reset times.", output)

    def test_missing_period_and_unreadable_login_do_not_make_percentages(self):
        row = dict(measured(), state="Measured", tabs=4)
        row["windows"] = [row["windows"][1]]
        output = usage.render({"rows": [row, {"provider": "grok", "state": "Account unknown", "tabs": 3}]},
                              now=1800000030, width=61)
        self.assertEqual(next(line.split()[1] for line in output.splitlines() if line.startswith("OpenAI ")), "--")
        self.assertEqual(next(line.split()[1] for line in output.splitlines() if line.startswith("Grok ")), "--")
        self.assertNotIn("0%", output.replace("10%", ""))
        self.assertIn("Grok: Account unknown.", output)

    def test_table_color_preserves_plain_text_and_no_color(self):
        import re
        snapshot = {"rows": [dict(measured(), state="Measured", tabs=4)]}
        plain = usage.render(snapshot, now=1800000030, width=61)
        with patch.dict(os.environ, {"TERM": "xterm"}):
            env = dict(os.environ)
            env.pop("NO_COLOR", None)
            with patch.dict(os.environ, env, clear=True):
                styled = usage.render(snapshot, now=1800000030, width=61, color=True)
                self.assertIn("\033[1;31m", styled)
                self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", styled), plain)
            with patch.dict(os.environ, {"NO_COLOR": ""}):
                self.assertEqual(usage.render(snapshot, now=1800000030, width=61, color=True), plain)

    def test_readout_viewport_scrolls_and_keeps_top_visible(self):
        output = "\n".join(f"Line {i}" for i in range(30)) + "\n"
        visible, offset = page(output, 0, 40, 10)
        self.assertEqual(visible.splitlines()[0], "Line 0")
        self.assertEqual(len(visible.splitlines()), 10)
        self.assertIn("Up/Down", visible)
        screen = Readout()
        screen.output = output
        screen.size = os.terminal_size((40, 10))
        screen.key("\033[6~")
        self.assertEqual(screen.offset, 8)
        screen.key("G")
        visible, screen.offset = page(output, screen.offset, 40, 10)
        self.assertIn("Line 29", visible)
        screen.key("g")
        self.assertEqual(screen.offset, 0)
        screen.feed("jj\033OB")
        self.assertEqual(screen.offset, 3)
        screen.key("q")
        self.assertTrue(screen.stop.is_set())
        self.assertEqual(page("Short\n", 20, 40, 10), ("Short", 0))
        self.assertEqual(len(page(output, 0, 20, 1)[0].splitlines()), 1)
        self.assertEqual(page(output, 0, 20, 1), ("Line 0", 0))
        self.assertEqual(page(output, 30, 20, 1), ("Line 29", 29))
        self.assertEqual(page(output, 1, 20, 1, sideways=True), ("Line 1", 1))
        self.assertEqual(fit("你好abcdef", 6), "你好ab")
        self.assertEqual(fit("你好abcdef", 4, column=1), " 好a")
        self.assertEqual(fit("e\u0301xyz", 2, column=1), "xy")
        self.assertEqual(fit("❤️❤️❤️❤️ tab", 4), "❤️❤️")
        self.assertEqual(fit("❤️ tab", 4, column=1), "  ta")
        self.assertEqual(fit("\033[31mabcdef\033[0m", 3), "\033[31mabc\033[0m")
        self.assertEqual(page("abcdef\n", 0, 3, 10), ("abc", 0))

        name = "abcdefghijklmnopqrstu"
        screen = Readout(horizontal=True)
        screen.size = os.terminal_size((5, 8))
        screen.max_column = len(name) - screen.size.columns
        seen = set()
        for _ in name:
            seen.update(fit(name, screen.size.columns, column=screen.column))
            screen.key("\033[C")
        self.assertEqual(seen, set(name))

    @unittest.skipIf(os.name == "nt", "requires a Unix pseudoterminal")
    def test_readout_live_terminal_scroll_and_close_restore_terminal(self):
        import fcntl
        import pty
        import select
        import struct
        import termios
        master, slave = pty.openpty()
        # A real pane has a size. Python before 3.11 keeps a 0x0 size instead of the default.
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 40, 0, 0))
        code = r'''import sys
sys.path.insert(0, sys.argv[1])
from terminal_readout import Readout
with Readout(horizontal=True) as r:
    r.draw("\n".join(f"{i:02} Bookstore / Guest payments migration complete" for i in range(100)))
    while not r.stop.is_set():
        r.wait(.1)
'''
        proc = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "bin")], stdin=slave, stdout=slave, stderr=slave)
        output = b""
        try:
            deadline = time.monotonic() + 5
            while b"Arrow keys scroll" not in output and time.monotonic() < deadline:
                if select.select([master], [], [], .1)[0]:
                    output += os.read(master, 8192)
            self.assertIn(b"Arrow keys scroll", output)
            os.write(master, b"G")
            deadline = time.monotonic() + 5
            while b"99" not in output and time.monotonic() < deadline:
                if select.select([master], [], [], .1)[0]:
                    output += os.read(master, 8192)
            self.assertIn(b"99", output)
            self.assertNotIn(b"migration complete", output)
            os.write(master, b"\x1b[C\x1b[C")
            deadline = time.monotonic() + 5
            while b"migration complete" not in output and time.monotonic() < deadline:
                if select.select([master], [], [], .1)[0]:
                    output += os.read(master, 8192)
            self.assertIn(b"migration complete", output)
            left = len(output)
            os.write(master, b"\x1bOD\x1bOD")
            deadline = time.monotonic() + 5
            while b"99 Bookstore" not in output[left:] and time.monotonic() < deadline:
                if select.select([master], [], [], .1)[0]:
                    output += os.read(master, 8192)
            self.assertIn(b"99 Bookstore", output[left:])
            os.write(master, b"q")
            proc.wait(timeout=5)
            while select.select([master], [], [], .1)[0]:
                try:
                    chunk = os.read(master, 8192)
                    if not chunk:
                        break
                    output += chunk
                except OSError:
                    break
            self.assertEqual(proc.returncode, 0, output)
            self.assertIn(b"99", output)
            self.assertIn(b"\x1b[?25h\x1b[?1049l", output)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)
            os.close(slave)

    def test_kernel_lock_survives_file_age_and_releases_on_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "lock"
            first, second = runtime.FileLock(path), runtime.FileLock(path)
            try:
                self.assertTrue(first.acquire())
                os.utime(path, (1, 1))
                self.assertFalse(second.acquire())
                first.close()
                self.assertTrue(second.acquire())
            finally:
                first.close()
                second.close()
            code = "import sys,time;sys.path.insert(0,sys.argv[1]);from usage_runtime import FileLock;l=FileLock(__import__('pathlib').Path(sys.argv[2]));assert l.acquire();print('locked',flush=True);time.sleep(30)"
            child = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "bin"), str(path)], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(child.stdout.readline().strip(), "locked")
                child.terminate()
                child.wait(timeout=5)
                third = runtime.FileLock(path)
                self.assertTrue(third.acquire())
                third.close()
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait()
                child.stdout.close()

    def test_socket_replacement_changes_lifetime(self):
        if os.name == "nt":
            self.skipTest("Unix socket lifetime")
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "socket"
            path.touch()
            response = subprocess.CompletedProcess([], 0, json.dumps({"server": {"running": True, "socket": str(path)}}), "")
            with patch.object(runtime.subprocess, "run", return_value=response):
                before = runtime.server_identity("herdr", 1)
                new = path.with_name("new")
                new.touch()
                os.replace(new, path)
                after = runtime.server_identity("herdr", 1)
            self.assertEqual(before["key"], after["key"])
            self.assertNotEqual(before["lifetime"], after["lifetime"])

    def test_watcher_reports_slow_herdr_status_and_recovers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "socket").touch()
            response = subprocess.CompletedProcess([], 0, json.dumps({"server": {"running": True, "socket": str(root / "socket")}}), "")
            calls, draws = [], []

            def status(command, **kwargs):
                calls.append(command)
                if len(calls) == 1:
                    raise subprocess.TimeoutExpired(command, kwargs["timeout"])
                return response

            class Screen:
                def __init__(self, stop):
                    self.stop = stop

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def draw(self, output):
                    draws.append(output)

                def wait(self, _):
                    if len(draws) == 2:
                        self.stop.set()

            with patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "xdg")}), \
                    patch.object(runtime.subprocess, "run", side_effect=status), \
                    patch.object(field, "snapshot", return_value=([], [], [])), \
                    patch.object(usage, "Readout", Screen):
                usage.run(root / "state", "herdr", True, threading.Event(), 5)
            self.assertEqual(draws[0], "Plan Usage\nHerdr server status timed out\n")
            self.assertIn("No open service plans.", draws[1])

    def test_slow_herdr_after_a_validated_scan_keeps_the_table_marked_stale(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        server = {"key": "server", "lifetime": "one"}
        draws = []

        class Screen:
            def __init__(self, stop):
                self.stop = stop

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def draw(self, output):
                draws.append(output)
                if len(draws) == 2:
                    self.stop.set()

            def wait(self, _):
                pass
        agents = [{"agent": "fugu", "tab_id": "a", "pane_id": "p1"}, {"agent": "codex", "tab_id": "b", "pane_id": "p2"}]
        scopes = {"p1": {"key": "fugu-key", "provider": "fugu"}, "p2": {"key": "codex-key", "provider": "codex"}}
        xdg = root / "xdg"
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(xdg)}):
            field.write_json(runtime.shared_dir(server) / "snapshot.json", {"server": server, "bindings": {
                "fugu-key": {"state": "Measured", "result": dict(measured(), provider="fugu", account="f"),
                               "next_at": time.time() + 600},
                "codex-key": {"state": "Measured", "result": measured(), "next_at": time.time() + 600}}})
            with patch.object(runtime, "server_identity",
                              side_effect=[server, server, RuntimeError("Herdr server status timed out")]), \
                    patch.object(field, "snapshot", return_value=([{"tab_id": "a"}, {"tab_id": "b"}], agents, [])), \
                    patch.object(usage, "verified_scope", side_effect=lambda binary, provider, agent: scopes[agent["pane_id"]]), \
                    patch.object(usage, "Readout", Screen):
                usage.run(root / "state", "herdr", True, threading.Event(), 5)
        self.assertNotIn("Herdr scan failed", draws[0])
        self.assertIn("Herdr scan failed. Plan data is not current.", draws[1])
        self.assertIn("%*", draws[1])
        waiting = [line for line in draws[1].splitlines() if "Waiting for fresh limits" in line]
        self.assertEqual(len(waiting), 1)
        self.assertIn("OpenAI", waiting[0])
        self.assertIn("Fugu", waiting[0])

    def test_server_status_timeout_marks_collected_limits_stale_then_recovers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            endpoint = root / "socket"
            endpoint.touch()
            response = subprocess.CompletedProcess([], 0, json.dumps({
                "server": {"running": True, "socket": str(endpoint)}}), "")
            with patch.object(runtime.subprocess, "run", return_value=response):
                server = runtime.server_identity("herdr", 2)
            collector = usage.Collector(root / "state", root / "shared", "herdr", server)
            collector.validated = True
            collector.bindings["a"] = {"scope": {"key": "a", "provider": "codex"}, "tabs": {"tab"}}
            collector.cache["a"] = {"state": "Measured", "result": measured()}
            try:
                failure = subprocess.TimeoutExpired(["herdr", "private-command-text"], 2)
                with patch.object(runtime.subprocess, "run", side_effect=failure):
                    collector.scan()
                collector.schedule()
                self.assertEqual(collector.pending, {})
                stale = collector.write()
                self.assertTrue(stale["scan_failed"])
                self.assertIn("Herdr scan failed.", usage.render(stale, now=1800000030))
                self.assertIn("79%*", usage.render(stale, now=1800000030))
                with patch.object(runtime.subprocess, "run", return_value=response), \
                        patch.object(field, "snapshot", return_value=([], [], [])):
                    collector.scan()
                recovered = collector.write()
                self.assertFalse(recovered["scan_failed"])
                self.assertEqual(recovered["rows"], [])
                self.assertEqual(collector.cache, {})
            finally:
                collector.close()


    def test_a_monthly_limit_gets_its_own_line(self):
        reset = 1800000000 + 19 * 86400
        monthly = {"usedPercent": 100, "windowDurationMins": 43200, "resetsAt": reset}
        weekly = {"usedPercent": 40, "windowDurationMins": 10080}
        for pool, week in (({"primary": monthly}, "--"), ({"primary": weekly, "secondary": monthly}, "60%")):
            with self.subTest(week=week):
                row = sources.parse_codex({"type": "chatgpt"}, {
                    "accountId": "fixture", "rateLimits": dict(pool, limitId="codex")}, 1800000000)
                output = usage.render({"rows": [dict(row, state="Measured")]}, now=1800000030,
                                      width=88, zone=timezone.utc)
                self.assertIn("OpenAI: 0% month left; resets Feb 3.", output)
                self.assertEqual(output.splitlines()[2].split()[1:3], ["--", week])
                self.assertNotIn("Limits unavailable", output)

        def reading(account, name, window):
            row = sources.parse_codex({"type": "chatgpt"}, {
                "accountId": account, "rateLimits": {"primary": window, "limitId": "codex", "limitName": name}},
                1800000000)
            return dict(row, state="Measured")

        def table(*rows):
            return usage.render({"rows": list(rows)}, now=1800000030, width=88, zone=timezone.utc)

        # A limit's name must not move it out of the column its duration puts it in.
        for name, minutes, columns, month in (("Monthly Pro", 300, ["70%", "--"], False),
                                              ("Weekly Pro", 300, ["70%", "--"], False),
                                              ("Weekly Pro", 43200, ["--", "--"], True)):
            with self.subTest(name=name, minutes=minutes):
                output = table(reading("a", name, {"usedPercent": 30, "windowDurationMins": minutes}))
                self.assertEqual(output.splitlines()[2].split()[1:3], columns)
                self.assertEqual("OpenAI: 70% month left" in output, month)
        # Tied logins that reset at different times on one day still differ.
        output = table(reading("a", None, monthly), reading("b", None, dict(monthly, resetsAt=reset + 3600)))
        self.assertIn("OpenAI: 0% month left; resets Varies.", output)

    def test_invalid_usage_preferences_keep_the_table_and_pause_requests(self):
        syntax, shape = "is invalid at line 1, column ", "must be a JSON object in valid UTF-8."
        cases = (("trailing comma", b'{"excluded_providers": ["private-marker"],} \x1b[2J', syntax),
                 ("array", b'["private-marker", "\\u001b[2J"]', shape),
                 ("UTF-16", '{"private-marker": []}'.encode("utf-16"), shape))
        for case, content, problem in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary); server = {"key": "server", "lifetime": "one"}
                collector = usage.Collector(root / "state", root / "shared", "herdr", server)
                preferences = root / "shared/usage-preferences.json"
                try:
                    with patch.object(runtime, "server_identity", return_value=server), \
                            patch.object(field, "snapshot", return_value=([{"tab_id": "a"}], [
                                {"agent": "codex", "tab_id": "a", "pane_id": "p"}], [])), \
                            patch.object(usage, "verified_scope", return_value={"key": "k", "provider": "codex"}), \
                            patch.object(sources, "fetch", return_value=measured()):
                        collector.scan()
                        collector.cache["k"] = {"state": "Measured", "result": measured()}
                        preferences.write_bytes(content)
                        collector.scan()
                        collector.schedule(force=True)
                        self.assertEqual(collector.pending, {})
                        snapshot = collector.write()
                        warning = snapshot["preferences_error"]
                        self.assertIn("usage-preferences.json " + problem, warning)
                        self.assertIn("Usage requests are paused until you fix it.", warning)
                        for private in (temporary, "private-marker", "\x1b"):
                            self.assertNotIn(private, warning)
                        output = usage.render(snapshot, now=1800000030, width=120)
                        self.assertIn(warning, output)
                        self.assertIn("79%", output)
                        self.assertNotIn("Herdr scan failed", output)
                        preferences.write_text("{}", encoding="utf-8-sig")
                        collector.scan()
                        collector.schedule(force=True)
                        self.assertEqual(list(collector.pending), ["k"])
                        self.assertNotIn("usage-preferences.json", usage.render(collector.write(), now=1800000030))
                finally:
                    collector.close()

    def test_refresh_without_a_reading_says_how_to_get_one(self):
        server = {"key": "server", "lifetime": "two"}
        with tempfile.TemporaryDirectory() as temporary, \
                patch.dict(os.environ, {"XDG_STATE_HOME": temporary}), \
                patch.object(sys, "argv", ["plan-usage", "--state-dir", temporary, "refresh"]), \
                patch.object(usage.signal, "signal"), \
                patch.object(runtime, "server_identity", return_value=server):
            # Never read, then a reading left over from before a server restart.
            for saved in (None, {"server": dict(server, lifetime="one"), "rows": []}):
                if saved:
                    field.write_json(runtime.shared_dir(server) / "snapshot.json", saved)
                with self.subTest(saved=bool(saved)), patch.object(sys, "stdout", new_callable=io.StringIO) as output:
                    self.assertEqual(usage.main(), 0)
                    self.assertIn("No reading yet. To get one, run: sh bin/plan-usage collect", output.getvalue())
                    self.assertNotIn("Herdr scan failed", output.getvalue())
                    self.assertNotIn("No open service plans", output.getvalue())

    def test_refresh_server_status_timeout_returns_clean_failure(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(sys, "argv", ["plan-usage", "--state-dir", temporary, "refresh"]), \
                patch.object(usage.signal, "signal"), \
                patch.object(runtime.subprocess, "run", side_effect=subprocess.TimeoutExpired(
                    ["herdr", "private-command-text"], 2, output="private-output", stderr="private-stderr")), \
                patch.object(sys, "stderr", new_callable=io.StringIO) as errors, \
                patch.object(sys, "stdout", new_callable=io.StringIO) as output:
            result = usage.main()
        self.assertEqual(result, 1)
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(errors.getvalue(), "plan-usage: Herdr server status timed out\n")


    def test_codex_stdio_handshake_notifications_and_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            script = Path(temporary) / "server.py"
            script.write_text('''import json,sys,time
for line in sys.stdin:
 d=json.loads(line)
 if d["method"]=="initialized":continue
 print(json.dumps({"method":"account/rateLimits/updated","params":{}}),flush=True)
 if d["method"]=="initialize":r={}
 elif d["method"]=="account/read":
  assert d["params"]["refreshToken"] is False
  r={"account":{"type":"chatgpt","planType":"pro"}}
 elif d["method"]=="account/rateLimits/read":r={"accountId":"fixture","rateLimits":{"primary":{"usedPercent":40}}}
 else:raise AssertionError(d)
 print(json.dumps({"id":d["id"],"result":r}),flush=True)
''')
            spawn = runtime.spawn
            scope = {"executable": "unused", "env": os.environ.copy()}
            with patch.object(runtime, "spawn", side_effect=lambda *_: spawn([sys.executable, str(script)], scope["env"])):
                self.assertEqual(sources.codex_read(scope, time.monotonic() + 5, threading.Event())["windows"][0]["remaining"], 60)
            with patch.object(runtime, "spawn", side_effect=lambda *_: spawn([sys.executable, "-c", "import time;time.sleep(30)"], scope["env"])):
                start = time.monotonic()
                with self.assertRaises(sources.SourceError):
                    sources.codex_read(scope, time.monotonic() + .15, threading.Event())
                self.assertLess(time.monotonic() - start, 4)

    def test_output_is_bounded_during_capture(self):
        with self.assertRaisesRegex(RuntimeError, "too large"):
            runtime.capture([sys.executable, "-c", "import sys;sys.stdout.write('x'*100000);sys.stdout.flush()"], os.environ.copy(), time.monotonic() + 5, limit=1024)

    def test_explicit_invalid_codexbar_never_falls_back(self):
        with patch.dict(os.environ, {"LANTERN_CODEXBAR_BIN": "/absent/tool"}), patch.object(sources.shutil, "which", side_effect=AssertionError("no fallback")):
            # Windows has no CodexBar build, so it says that before it looks at the setting.
            expected = sources.CODEXBAR_WINDOWS if os.name == "nt" else sources.CODEXBAR_SETTING
            with patch.object(sources, "install", side_effect=AssertionError("no install")), \
                    self.assertRaisesRegex(sources.SourceError, f"^{expected}$"):
                sources.resolve_codexbar(Path("state"), time.monotonic() + 1, threading.Event())

    @unittest.skipIf(os.name == "nt", "CodexBar has no Windows build")
    def test_missing_codexbar_is_installed_once_per_watcher(self):
        import http.client
        missing = "^CodexBar 0.74.0 not found. Ask Lantern to install it$"

        def resolve(state, cancel=None):
            return sources.resolve_codexbar(state, time.monotonic() + 5, cancel or threading.Event())

        def fake_install(state, cancel=None, deadline=None):
            tool = sources.tools_dir(state) / "CodexBarCLI"
            tool.parent.mkdir(parents=True)
            tool.write_text("#!/bin/sh\necho 'CodexBar 0.74.0'\n")
            tool.chmod(0o700)
            return tool

        @contextlib.contextmanager
        def machine(temporary):
            with patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": temporary}), \
                    patch.object(sources, "codexbar_asset", return_value="macos-arm64"), \
                    patch.object(sources.shutil, "which", return_value=None):
                os.environ.pop("LANTERN_CODEXBAR_BIN", None)
                yield

        # Installed once, then found without another install.
        with tempfile.TemporaryDirectory() as temporary:
            with machine(temporary), patch.object(sources, "install", side_effect=fake_install) as install:
                state = Path(temporary) / "herd"
                tool = str(sources.tools_dir(state) / "CodexBarCLI")
                self.assertEqual([resolve(state), resolve(state)], [tool, tool])
                install.assert_called_once()
        # Any failed install, including a garbled HTTP reply, leaves the hint and is not retried.
        for failure in (OSError("offline"), http.client.BadStatusLine("garbage")):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                with machine(temporary), patch.object(sources, "install", side_effect=failure) as install:
                    for _ in range(2):
                        with self.assertRaisesRegex(sources.SourceError, missing):
                            resolve(Path(temporary) / "herd")
                    install.assert_called_once()
        # A watcher that stops mid-download leaves the try for the next one. A read
        # whose watcher has already stopped starts no download.
        with tempfile.TemporaryDirectory() as temporary:
            stopped = threading.Event()

            def stopped_once(state, cancel=None, deadline=None):
                if not stopped.is_set():
                    stopped.set()
                    raise RuntimeError("CodexBar install was stopped")
                return fake_install(state)

            with machine(temporary), patch.object(sources, "install", side_effect=stopped_once) as install:
                state = Path(temporary) / "herd"
                for _ in range(2):
                    with self.assertRaisesRegex(sources.SourceError, missing):
                        resolve(state, stopped)
                self.assertEqual(install.call_count, 1)
                self.assertEqual(resolve(state), str(sources.tools_dir(state) / "CodexBarCLI"))
                self.assertEqual(install.call_count, 2)
        # A second row waits for the install in progress and then uses it.
        with tempfile.TemporaryDirectory() as temporary:
            started, release, found = threading.Event(), threading.Event(), []

            def slow_install(state, cancel=None, deadline=None):
                started.set()
                release.wait(5)
                return fake_install(state)
            with machine(temporary), patch.object(sources, "install", side_effect=slow_install) as install:
                state = Path(temporary) / "herd"
                rows = [threading.Thread(target=lambda: found.append(resolve(state))) for _ in range(2)]
                rows[0].start()
                started.wait(5)
                rows[1].start()
                time.sleep(.2)
                release.set()
                for row in rows:
                    row.join(5)
                self.assertEqual(found, [str(sources.tools_dir(state) / "CodexBarCLI")] * 2)
                install.assert_called_once()
        # No release for this system: every read says so, and nothing is downloaded.
        with tempfile.TemporaryDirectory() as temporary, \
                patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": temporary}), \
                patch.object(sources.platform, "system", return_value="FreeBSD"), \
                patch.object(sources.shutil, "which", return_value=None), \
                patch.object(sources.urllib.request, "urlopen", side_effect=AssertionError("no download")):
            os.environ.pop("LANTERN_CODEXBAR_BIN", None)
            for _ in range(2):
                with self.assertRaisesRegex(sources.SourceError, "^CodexBar has no build for this system$"):
                    resolve(Path(temporary) / "herd")

    def test_dependency_notes_say_what_is_missing_and_what_to_do(self):
        rows = [{"provider": "claude", "state": sources.CODEXBAR_MISSING},
                {"provider": "fugu", "state": sources.FUGU_KEY_MISSING},
                {"provider": "codex", "state": sources.NEEDS_PYTHON}]
        output = " ".join(usage.render({"rows": rows}, now=1800000030, width=61).split())
        for note in ("Claude: CodexBar 0.74.0 not found. Ask Lantern to install it.",
                     "Fugu: Sakana API key missing.", "OpenAI: Needs Python 3.11 or newer."):
            self.assertIn(note, output)

    def test_unknown_scopes_at_one_provider_do_not_overlap(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            collector = usage.Collector(root / "state", root / "shared", "herdr", {"key": "s"})
            collector.validated = True
            for key, provider in (("a", "claude"), ("b", "claude"), ("c", "codex")):
                collector.bindings[key] = {"scope": {"key": key, "provider": provider}, "tabs": {key}}
            try:
                with patch.object(collector.pool, "submit", side_effect=lambda *_: Future()):
                    collector.schedule()
                self.assertEqual(set(collector.pending), {"a", "c"})
            finally:
                collector.pending.clear()
                collector.close()

    def test_claude_keeps_absent_config_selector_absent(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            exe = home / "claude.exe"
            exe.touch()
            exe.chmod(0o700)
            process = {"argv": ["claude"], "executable": str(exe), "cwd": temporary}
            scope = sources.scope_for("claude", process, {"HOME": temporary})
            self.assertNotIn("CLAUDE_CONFIG_DIR", scope["env"])
            default_key = scope["key"]
            explicit = sources.scope_for("claude", process, {"HOME": temporary, "CLAUDE_CONFIG_DIR": str(home / ".claude")})
            self.assertNotEqual(default_key, explicit["key"])
            custom = str(home / "custom")
            scope = sources.scope_for("claude", process, {"HOME": temporary, "CLAUDE_CONFIG_DIR": custom})
            self.assertEqual(scope["env"]["CLAUDE_CONFIG_DIR"], custom)

    def test_claude_accepts_native_versioned_binary_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            def executable(relative):
                path = home / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch(); path.chmod(0o700)
                return str(path)
            for relative in (".local/share/claude/versions/2.1.292", "bin/claude"):
                with self.subTest(executable=relative):
                    scope = sources.scope_for("claude", {"argv": ["claude"], "executable": executable(relative)},
                                              {"HOME": temporary})
                    self.assertEqual(scope["executable"], str(home / relative))
            for provider, relative in (("claude", "tools/versions/1.2.3"),
                                       ("claude", "claude-tools/versions/1.2.3"),
                                       ("claude", ".local/share/claude/versions/latest"),
                                       ("claude", ".local/share/claude/versions/2.1"),
                                       ("claude", ".local/share/claude/builds/2.1.292"),
                                       ("codex", ".local/share/claude/versions/2.1.292")):
                with self.subTest(provider=provider, executable=relative), \
                        self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    sources.scope_for(provider, {"argv": [provider], "executable": executable(relative)},
                                      {"HOME": temporary})

    def test_native_claude_tab_is_selected_and_verified(self):
        with tempfile.TemporaryDirectory() as temporary:
            exe = Path(temporary) / ".local/share/claude/versions/2.1.292"
            exe.parent.mkdir(parents=True)
            exe.touch(); exe.chmod(0o700)
            info = {"process_info": {"shell_pid": 1, "foreground_processes": [
                {"pid": 2, "argv": ["claude", "--resume"], "cwd": temporary}]}}
            with patch.object(field, "control", return_value=info), \
                    patch.object(runtime, "process_start", return_value="started"), \
                    patch.object(runtime, "process_environment", return_value={"HOME": temporary}), \
                    patch.object(runtime, "process_executable", return_value=str(exe)):
                scope = usage.verified_scope("herdr", "claude", {"pane_id": "p"})
            self.assertEqual((scope["provider"], scope["executable"]), ("claude", str(exe)))

    @unittest.skipUnless(os.name == "nt", "reads a Windows process's own environment block")
    def test_windows_agent_environment_and_program_are_read(self):
        # Without this read, every Codex and Claude tab on Windows showed Account unknown.
        with tempfile.TemporaryDirectory() as temporary:
            env = {key: value for key, value in os.environ.items() if key.upper() not in ("HOME", "USERPROFILE")}
            env.update({"Lantern_Probe": "seen", "HOME": "C:\\elsewhere", "USERPROFILE": temporary})
            child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE, env=env)
            try:
                read = runtime.process_environment(child.pid)
                self.assertEqual(read["LANTERN_PROBE"], "seen")
                self.assertEqual(os.path.normcase(os.path.realpath(runtime.process_executable(child.pid))),
                                 os.path.normcase(os.path.realpath(sys.executable)))
                # Codex takes its home from the profile folder even when USERPROFILE says otherwise; Claude follows
                # USERPROFILE. An inherited HOME counts for neither. The lookup runs under the changed USERPROFILE,
                # as it would in a Codex tab, and must still name the real profile.
                # JSON keeps a non-ASCII profile path intact through the child's console code page.
                asked = json.loads(subprocess.run(
                    [sys.executable, "-c", "import json, sys; sys.path.insert(0, sys.argv[1]); "
                     "import usage_runtime; print(json.dumps(usage_runtime.windows_profile()))", str(ROOT / "bin")],
                    env=env, capture_output=True, text=True, check=True).stdout)
                self.assertEqual(os.path.normcase(asked), os.path.normcase(os.environ["USERPROFILE"]))
                self.assertEqual(sources.agent_home("codex", read), runtime.windows_profile())
                self.assertEqual(sources.agent_home("claude", read), temporary)
            finally:
                child.stdin.close()
                child.wait()
        # A 32-bit program's memory has another layout, so it is never read.
        wow64 = Path(os.environ["SYSTEMROOT"]) / "SysWOW64" / "cmd.exe"
        if wow64.is_file():
            child = subprocess.Popen([str(wow64), "/c", "pause"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
            try:
                with self.assertRaisesRegex(RuntimeError, "Account unknown"):
                    runtime.process_environment(child.pid)
            finally:
                child.kill()
                child.wait()
        # A process Lantern can't open (System, pid 4) is refused.
        with self.assertRaisesRegex(RuntimeError, "Account unknown"):
            runtime.process_environment(4)

    @unittest.skipUnless(os.name == "nt", "runs a batch file through cmd.exe")
    def test_windows_npm_claude_cmd_runs_from_a_plain_folder_and_is_refused_where_npm_cannot(self):
        # npm's claude.cmd runs through cmd.exe. A folder with a space works; one with "&" breaks npm's own
        # SET dp0=%~dp0 line, so the pin is refused with a message instead of failing every read.
        with tempfile.TemporaryDirectory() as temporary:
            env = {"USERPROFILE": temporary, "SYSTEMROOT": os.environ["SYSTEMROOT"], "COMSPEC": os.environ["COMSPEC"]}
            for name in ("npm dir", "R&D"):
                folder = Path(temporary) / name
                folder.mkdir()
                (folder / "claude.cmd").write_bytes(b"@echo off\r\necho ran %*\r\n")
            script = str(Path(temporary) / "npm dir" / "claude.cmd")
            scope = sources.scope_for("claude", {"argv": [script], "executable": script}, sources.agent_env("claude", env))
            code, output = runtime.capture([scope["executable"], "auth", "status", "--json"], scope["env"],
                                           time.monotonic() + 20)
            self.assertEqual((code, output.decode().strip()), (0, "ran auth status --json"))
            refused = str(Path(temporary) / "R&D" / "claude.cmd")
            with self.assertRaisesRegex(sources.SourceError, "^npm's claude.cmd can't run from a path with &"):
                sources.scope_for("claude", {"argv": [refused], "executable": refused}, sources.agent_env("claude", env))

    @unittest.skipIf(os.name == "nt" or not shutil.which("cc"), "needs a C compiler on macOS or Linux")
    def test_program_path_survives_its_file_being_deleted(self):
        import select
        with tempfile.TemporaryDirectory() as temporary:
            source, program = Path(temporary) / "wait.c", Path(temporary) / "wait"
            source.write_text('#include <unistd.h>\nint main(void) { write(1, "R", 1); sleep(30); return 0; }\n')
            subprocess.run(["cc", "-o", str(program), str(source)], check=True)
            child = subprocess.Popen([str(program)], stdout=subprocess.PIPE)
            try:
                # proc_pidpath can name the image before dyld maps it. Wait
                # for main before reproducing an updater deleting that image.
                self.assertTrue(select.select([child.stdout], [], [], 5)[0], "Test program did not start")
                self.assertEqual(child.stdout.read(1), b"R")
                expected = os.path.realpath(program)
                self.assertEqual(runtime.process_executable(child.pid), expected)
                # Like Claude's updater removing a version that a tab still runs.
                program.unlink()
                self.assertEqual(runtime.process_executable(child.pid), expected)
                # Both systems report the old path again once a new file is there.
                program.write_text("replacement")
                self.assertEqual(runtime.process_executable(child.pid), expected)
            finally:
                child.kill()
                child.wait()
                child.stdout.close()

    def test_claude_tab_on_a_deleted_version_reads_through_the_current_version(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            versions = home / ".local/share/claude/versions"
            elsewhere = home / "other/claude/versions"
            for folder in (versions, elsewhere, home / ".local/bin"):
                folder.mkdir(parents=True)
            for path in (versions / "2.1.301", versions / "helper", elsewhere / "2.1.302"):
                path.touch(); path.chmod(0o700)
            launcher = home / ".local/bin/claude"
            deleted = str(versions / "2.1.300")
            launcher.symlink_to(versions / "2.1.301")
            scope = sources.scope_for("claude", {"argv": ["claude"], "executable": deleted}, {"HOME": str(home)})
            self.assertEqual(scope["executable"], str(versions / "2.1.301"))
            for target in (elsewhere / "2.1.302", versions / "helper", None):
                launcher.unlink()
                if target:
                    launcher.symlink_to(target)
                with self.subTest(launcher=target), self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    sources.scope_for("claude", {"argv": ["claude"], "executable": deleted}, {"HOME": str(home)})
            launcher.symlink_to(versions / "2.1.301")
            for provider, executable in (("claude", str(versions / "latest")), ("claude", str(home / "gone/claude")),
                                         ("codex", deleted)):
                with self.subTest(provider=provider, executable=executable), \
                        self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                    sources.scope_for(provider, {"argv": [provider], "executable": executable}, {"HOME": str(home)})

    def test_agent_started_in_place_of_the_pane_shell_is_read(self):
        with tempfile.TemporaryDirectory() as temporary:
            exe = Path(temporary) / "claude"
            exe.touch(); exe.chmod(0o700)
            for processes, expected in (([{"pid": 2, "argv": ["claude"]}], 2),
                                        ([{"pid": 2, "argv": ["claude"]}, {"pid": 3, "argv": ["claude", "-p"]}], 3),
                                        ([{"pid": 2, "argv": ["-zsh"]}], None)):
                info = {"process_info": {"shell_pid": 2, "foreground_processes": [dict(p, cwd=temporary) for p in processes]}}
                read = []
                with self.subTest(processes=processes), patch.object(field, "control", return_value=info), \
                        patch.object(runtime, "process_start", return_value="started"), \
                        patch.object(runtime, "process_environment", return_value={"HOME": temporary}), \
                        patch.object(runtime, "process_executable", side_effect=lambda pid: read.append(pid) or str(exe)):
                    if expected is None:
                        with self.assertRaisesRegex(sources.SourceError, "Account unknown"):
                            usage.verified_scope("herdr", "claude", {"pane_id": "p"})
                    else:
                        self.assertEqual(usage.verified_scope("herdr", "claude", {"pane_id": "p"})["provider"], "claude")
                        self.assertEqual(set(read), {expected})

    def test_tls_context_falls_back_when_python_has_no_certificates(self):
        with tempfile.TemporaryDirectory() as temporary:
            bundle = Path(temporary) / "cert.pem"
            bundle.write_text("system roots")
            missing = str(Path(temporary) / "missing.pem")
            certifi = Mock(where=Mock(return_value="certifi.pem"))
            def created(cafile=None):
                return Mock(cafile=cafile, cert_store_stats=Mock(return_value={"x509_ca": 0 if cafile is None else 1}))
            clean = {k: v for k, v in os.environ.items() if k not in ("SSL_CERT_FILE", "SSL_CERT_DIR")}
            for system, env, module, expected in (((missing, str(bundle)), {}, certifi, str(bundle)),
                                                  ((missing,), {}, certifi, "certifi.pem"),
                                                  ((missing,), {}, None, None),
                                                  ((str(bundle),), {"SSL_CERT_FILE": "chosen.pem"}, None, None)):
                with self.subTest(system=system, env=env, certifi=bool(module)), \
                        patch.object(runtime.ssl, "create_default_context", side_effect=created), \
                        patch.object(runtime, "SYSTEM_CA_FILES", system), \
                        patch.dict(os.environ, dict(clean, **env), clear=True), \
                        patch.dict(sys.modules, {"certifi": module}):
                    self.assertEqual(runtime.tls_context().cafile, expected)
            with patch.object(runtime.ssl, "create_default_context",
                              return_value=Mock(cafile=None, cert_store_stats=Mock(return_value={"x509_ca": 3}))):
                self.assertIsNone(runtime.tls_context().cafile)

    def test_codexbar_download_and_fugu_read_verify_with_the_shared_context(self):
        import ssl
        import urllib.error
        context = ssl.create_default_context()
        with tempfile.TemporaryDirectory() as temporary, patch.object(runtime, "tls_context", return_value=context):
            with patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": temporary}), \
                    patch.object(sources.platform, "system", return_value="Darwin"), \
                    patch.object(sources.platform, "machine", return_value="arm64"), \
                    patch.object(sources.urllib.request, "urlopen", return_value=io.BytesIO(b"bad")) as opened:
                with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
                    sources.install(Path(temporary) / "herd")
            self.assertIs(opened.call_args.kwargs["context"], context)
            seen = []
            real_init = sources.urllib.request.HTTPSHandler.__init__

            def spy(self, *args, **kwargs):
                seen.append(kwargs.get("context"))
                return real_init(self, *args, **kwargs)

            opener = Mock()
            opener.open.side_effect = urllib.error.URLError("offline")
            with patch.object(sources.urllib.request.HTTPSHandler, "__init__", spy), \
                    patch.object(sources.urllib.request, "build_opener", return_value=opener):
                with self.assertRaisesRegex(sources.SourceError, "Last update failed"):
                    sources.fugu_read({"api_key": "private-key"}, time.monotonic() + 5, threading.Event())
            self.assertEqual(seen, [context])

    def test_watchers_record_the_code_they_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            views.record_watcher(state, "usage")
            self.assertEqual(field.read_json(state / "usage-watcher.json", {}),
                             {"pid": os.getpid(), "code": views.code_stamp(ROOT)})
            with patch.object(views, "record_watcher") as recorded, patch.object(usage, "run"), \
                    patch.object(sys, "argv", ["plan-usage", "--state-dir", temporary, "watch"]):
                self.assertEqual(usage.main(), 0)
            recorded.assert_called_once_with(state, "usage")
            screen = MagicMock()
            screen.__enter__.side_effect = KeyboardInterrupt
            with patch.object(views, "record_watcher") as recorded, patch.object(field, "Readout", return_value=screen), \
                    patch.object(field, "resolve_herdr", return_value="herdr"), \
                    patch.object(sys, "argv", ["field-status", "--state-dir", temporary, "watch"]):
                self.assertEqual(field.main(), 0)
            recorded.assert_called_once_with(state, "field")
            code = state / "bin" / "plan_usage.py"
            code.parent.mkdir()
            code.write_text("old")
            before = views.code_stamp(state)
            code.write_text("new")
            self.assertNotEqual(views.code_stamp(state), before)

    def test_claude_ui_counters_do_not_change_auth_binding(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / ".claude.json"
            scope = {"provider": "claude", "files": [str(path)]}
            path.write_text(json.dumps({"oauthAccount": {"accountUuid": "one"}, "numStartups": 1}))
            before = sources.current_stamp(scope)
            path.write_text(json.dumps({"oauthAccount": {"accountUuid": "one"}, "numStartups": 2}))
            self.assertEqual(sources.current_stamp(scope), before)
            path.write_text(json.dumps({"oauthAccount": {"accountUuid": "two"}, "numStartups": 2}))
            self.assertNotEqual(sources.current_stamp(scope), before)

    @unittest.skipIf(os.name == "nt", "requires Unix PTY process groups")
    def test_stop_reaps_helper_in_separate_process_group(self):
        self._assert_stop_reaps_detached_helper(os.environ.copy())

    def _assert_stop_reaps_detached_helper(self, env):
        helper_code = """
import os
import signal
import sys
import time

signal.signal(signal.SIGTERM, signal.SIG_IGN)
deadline = time.monotonic() + 30
while os.path.isdir(sys.argv[1]) and time.monotonic() < deadline:
    time.sleep(0.1)
"""
        provider_code = """
import os
import subprocess
import sys
import time
from pathlib import Path

pid_file = Path(sys.argv[1])
child = subprocess.Popen(
    [sys.executable, "-c", sys.argv[2], str(pid_file.parent), "lantern-test-detached-helper"],
    start_new_session=True,
)
pending = pid_file.with_suffix(".tmp")
pending.write_text(str(child.pid))
os.replace(pending, pid_file)
time.sleep(30)
"""
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "pid"
            proc = runtime.spawn([sys.executable, "-c", provider_code, str(path), helper_code], env)
            pid, marker = None, ""
            try:
                deadline = time.monotonic() + 5
                while not path.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(path.exists())
                pid = int(path.read_text())
                marker = runtime.process_start(pid)
                time.sleep(.5)
                runtime.stop_process(proc)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    state = subprocess.run(
                        ["/bin/ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True,
                    ).stdout.strip()
                    if not state or state.startswith("Z"):
                        break
                    time.sleep(.05)
                self.assertTrue(not state or state.startswith("Z"), state)
                self.assertIsNotNone(proc.returncode)
            finally:
                try:
                    if pid is not None and marker and runtime.process_start(pid) == marker:
                        with contextlib.suppress(ProcessLookupError):
                            os.kill(pid, signal.SIGKILL)
                finally:
                    try:
                        runtime.stop_process(proc)
                    finally:
                        proc.stdin.close()
                        proc.stdout.close()

    @contextlib.contextmanager
    def _block_tracker_ps(self, directory):
        log = directory / "ps-attempts"
        log.touch()
        sitecustomize = directory / "sitecustomize.py"
        sitecustomize.write_text(r"""
import os
import subprocess


def block_tracker_ps(log):
    original = subprocess.check_output

    def check_output(*args, **kwargs):
        argv = args[0] if args else kwargs.get("args")
        if isinstance(argv, (list, tuple)) and list(argv[:2]) == ["/bin/ps", "-axo"]:
            with open(log, "a", encoding="ascii") as stream:
                stream.write(f"{os.getpid()}\n")
            raise OSError("Tracker must not invoke ps with native child discovery")
        return original(*args, **kwargs)

    return check_output


if __name__ == "sitecustomize":
    subprocess.check_output = block_tracker_ps(os.environ["LANTERN_TEST_PS_LOG"])
""")
        # The watcher and its Python lease must both use the blocker.
        block_tracker_ps = runpy.run_path(str(sitecustomize))["block_tracker_ps"]
        with patch("subprocess.check_output", block_tracker_ps(log)):
            yield log

    @unittest.skipUnless(sys.platform in ("linux", "darwin"), "requires native child discovery")
    def test_stop_reaps_helper_without_ps(self):
        with tempfile.TemporaryDirectory() as temporary, self._block_tracker_ps(Path(temporary)) as log:
            env = os.environ.copy()
            search_path = [temporary]
            if env.get("PYTHONPATH"):
                search_path.append(env["PYTHONPATH"])
            env["PYTHONPATH"] = os.pathsep.join(search_path)
            env["LANTERN_TEST_PS_LOG"] = str(log)
            with self.subTest(check="detached helper reaped"):
                self._assert_stop_reaps_detached_helper(env)
            self.assertEqual(log.read_text(), "")

    @unittest.skipUnless(sys.platform in ("linux", "darwin"), "requires native child discovery")
    def test_child_pids_lists_new_subprocess(self):
        with tempfile.TemporaryDirectory() as temporary, self._block_tracker_ps(Path(temporary)) as log:
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            try:
                self.assertIn(child.pid, runtime.child_pids(os.getpid()))
                if sys.platform == "linux":
                    self.assertEqual(runtime._parent_table()[child.pid], os.getpid())
                self.assertEqual(log.read_text(), "")
            finally:
                child.kill()
                child.wait()

    @unittest.skipIf(os.name == "nt", "requires Unix provider lease")
    def test_provider_lease_stops_native_child_after_parent_is_killed(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "pid"
            code = "import os,sys,time;sys.path.insert(0,sys.argv[1]);import usage_runtime as r;child=r.spawn([sys.executable,'-c',\"import os,sys,time;open(sys.argv[1],'w').write(str(os.getpid()));time.sleep(30)\",sys.argv[2]],os.environ.copy());time.sleep(30)"
            parent = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "bin"), str(path)])
            try:
                deadline = time.monotonic() + 5
                while not path.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(path.exists())
                pid = int(path.read_text())
                parent.kill()
                parent.wait(timeout=5)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    state = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True).stdout.strip()
                    if not state or state.startswith("Z"):
                        break
                    time.sleep(.05)
                self.assertTrue(not state or state.startswith("Z"), state)
            finally:
                if parent.poll() is None:
                    parent.kill()
                parent.wait()

    @unittest.skipIf(os.name == "nt", "requires Unix provider lease")
    def test_provider_lease_duration_expires_while_parent_stays_alive(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "pid"
            code = "import os,sys,time;open(sys.argv[1],'w').write(str(os.getpid()));time.sleep(30)"
            started = time.monotonic()
            lease = subprocess.Popen([sys.executable, str(ROOT / "bin/usage_child.py"), str(os.getpid()),
                                      runtime.process_start(os.getpid()), ".3", sys.executable, "-c", code, str(path)],
                                     start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                lease.wait(timeout=5)
                self.assertEqual(lease.returncode, 1)
                self.assertLess(time.monotonic() - started, 4)
                self.assertTrue(path.exists())
                state = subprocess.run(["/bin/ps", "-p", path.read_text(), "-o", "stat="], capture_output=True, text=True).stdout.strip()
                self.assertTrue(not state or state.startswith("Z"), state)
            finally:
                if lease.poll() is None:
                    runtime.stop_process(lease)
                lease.wait()
                lease.stdout.close()
                lease.stderr.close()

    @unittest.skipIf(os.name == "nt", "requires Unix inherited flock")
    def test_provider_lease_keeps_lock_until_cleanup_after_owner_death(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pid_file, lock_file = root / "pid", root / "lock"
            native = "import os,signal,sys,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);open(sys.argv[1],'w').write(str(os.getpid()));time.sleep(30)"
            code = "import os,sys,time;from pathlib import Path;sys.path.insert(0,sys.argv[1]);import usage_runtime as r;lock=r.FileLock(Path(sys.argv[2]));assert lock.acquire();env=dict(os.environ,LANTERN_USAGE_LOCK_FD=str(lock.fd));child=r.spawn([sys.executable,'-c',sys.argv[4],sys.argv[3]],env);time.sleep(30)"
            parent = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "bin"), str(lock_file), str(pid_file), native])
            contender = None
            try:
                deadline = time.monotonic() + 5
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(pid_file.exists())
                contender = runtime.FileLock(lock_file)
                self.assertFalse(contender.acquire())
                parent.kill()
                parent.wait(timeout=5)
                self.assertFalse(contender.acquire(), "lease must hold ownership during cleanup")
                deadline = time.monotonic() + 6
                while not contender.acquire() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(contender.held)
                state = subprocess.run(["/bin/ps", "-p", pid_file.read_text(), "-o", "stat="], capture_output=True, text=True).stdout.strip()
                self.assertTrue(not state or state.startswith("Z"), state)
            finally:
                if parent.poll() is None:
                    parent.kill()
                parent.wait()
                if contender:
                    contender.close()

    def test_installer_rejects_bad_digest_and_archive_escape(self):
        import hashlib
        import tarfile
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "herd"
            env = {"HERDR_PLUGIN_STATE_DIR": temporary}
            with patch.dict(os.environ, env), patch.object(sources.platform, "system", return_value="Darwin"), \
                    patch.object(sources.platform, "machine", return_value="arm64"), \
                    patch.object(sources.urllib.request, "urlopen", return_value=io.BytesIO(b"bad")):
                with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
                    sources.install(state)
            output = io.BytesIO()
            with tarfile.open(fileobj=output, mode="w:gz") as archive:
                entry = tarfile.TarInfo("../escape")
                entry.size = 1
                archive.addfile(entry, io.BytesIO(b"x"))
            data = output.getvalue()
            with patch.dict(os.environ, env), patch.object(sources.platform, "system", return_value="Darwin"), \
                    patch.object(sources.platform, "machine", return_value="arm64"), \
                    patch.dict(sources.ASSETS, {"macos-arm64": hashlib.sha256(data).hexdigest()}), \
                    patch.object(sources.urllib.request, "urlopen", return_value=io.BytesIO(data)):
                with self.assertRaisesRegex(RuntimeError, "archive path"):
                    sources.install(state)
            self.assertFalse((Path(temporary) / "tools/codexbar/escape").exists())

    def test_codexbar_download_returns_by_the_read_deadline(self):
        # The deadline covers the whole request: a stall, a trickle, headers
        # that arrive slower than the deadline, and chunk framing. resolve_codexbar
        # returns before connecting on Windows, so this calls install directly.
        import socket

        def serve(port_box, accepted, done, mode, cancel=None):
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                server.bind(("127.0.0.1", 0))
                server.listen(1)
                port_box.append(server.getsockname()[1])
                server.settimeout(0.2)
                conn = None
                opened = time.monotonic()
                while conn is None and time.monotonic() - opened < 5 and not done.is_set():
                    try:
                        conn, _ = server.accept()
                    except socket.timeout:
                        continue
                if conn is None:
                    return
                accepted.set()
                # Cancel only after accept. A timer can fire during setup, before
                # this connection exists, and the accept check then flakes.
                if cancel is not None:
                    cancel.set()
                try:
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                try:
                    buf = b""
                    conn.settimeout(1)
                    while b"\r\n\r\n" not in buf and len(buf) < 65536 and not done.is_set():
                        try:
                            piece = conn.recv(4096)
                        except socket.timeout:
                            break
                        if not piece:
                            return
                        buf += piece
                    head = b"HTTP/1.1 200 OK\r\nContent-Length: 1000000\r\nConnection: close\r\n\r\n"
                    # Keep the socket open well past the deadline so a client that
                    # only has an inactivity timeout cannot return in time.
                    end = time.monotonic() + 3
                    if mode == "headers":
                        payload = head + b"x" * 64
                        for byte in payload:
                            if done.is_set() or time.monotonic() >= end:
                                return
                            conn.sendall(bytes([byte]))
                            if done.wait(0.04):
                                return
                        return
                    if mode == "chunked":
                        conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                    else:
                        conn.sendall(head)
                    while time.monotonic() < end and not done.is_set():
                        if mode in ("trickle", "chunked"):
                            # No newline: a chunk-size line never completes, and a
                            # body byte arrives before an inactivity timeout.
                            conn.sendall(b"1" if mode == "chunked" else b"x")
                        if done.wait(0.04):
                            return
                except OSError:
                    return
                finally:
                    conn.close()
            finally:
                server.close()

        def attempt(mode, delay, cancel_on_accept=False):
            port_box, accepted, done = [], threading.Event(), threading.Event()
            cancel = threading.Event()
            thread = threading.Thread(target=serve, args=(port_box, accepted, done, mode,
                                                           cancel if cancel_on_accept else None),
                                      daemon=True)
            thread.start()
            try:
                while not port_box and thread.is_alive():
                    time.sleep(0.01)
                self.assertTrue(port_box)
                target = f"http://127.0.0.1:{port_box[0]}/release.tar.gz"
                real_open = sources.urllib.request.urlopen

                def redirected(url, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, *, context=None, **kwargs):
                    # Older install() calls urlopen directly. Keep that path on
                    # the local server so the real response parser still runs.
                    if context is None:
                        return real_open(target, data, timeout)
                    return real_open(target, data, timeout, context=context)

                with tempfile.TemporaryDirectory() as temporary, \
                        patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": temporary, "NO_PROXY": "*", "no_proxy": "*"}), \
                        patch.object(sources.platform, "system", return_value="Darwin"), \
                        patch.object(sources.platform, "machine", return_value="arm64"), \
                        patch.object(sources, "release_url", return_value=target, create=True), \
                        patch.object(sources.urllib.request, "urlopen", side_effect=redirected):
                    state = Path(temporary) / "herd"
                    start = time.monotonic()
                    with self.assertRaisesRegex(RuntimeError, "stopped" if cancel_on_accept else "timed out"):
                        sources.install(state, cancel, start + delay)
                    elapsed = time.monotonic() - start
                self.assertTrue(accepted.is_set(), "download never connected")
                if not cancel_on_accept:
                    self.assertGreaterEqual(elapsed, delay * 0.5)
                self.assertLess(elapsed, 1.5, f"{mode} install returned after {elapsed:.2f}s")
            finally:
                done.set()
                thread.join(2)

        for mode in ("stall", "trickle", "headers", "chunked"):
            with self.subTest(mode=mode):
                attempt(mode, 0.5)
        with self.subTest(mode="cancel"):
            attempt("stall", 30, cancel_on_accept=True)

    def test_download_deadline_covers_lookup_and_a_slow_handshake(self):
        # Restarting the handshake every poll slice never finishes a connection
        # that needs longer than one slice. Name lookup blocks before a socket
        # exists, so the same deadline has to bound that wait.
        import errno
        import select
        import socket

        def run_install(deadline_in, cancel_after=None, target="http://127.0.0.1:9/release.tar.gz"):
            cancel = threading.Event()
            caught = []
            with tempfile.TemporaryDirectory() as temporary, \
                    patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": temporary, "NO_PROXY": "*", "no_proxy": "*"}), \
                    patch.object(sources.platform, "system", return_value="Darwin"), \
                    patch.object(sources.platform, "machine", return_value="arm64"), \
                    patch.object(sources, "release_url", return_value=target, create=True):
                state = Path(temporary) / "herd"
                start = time.monotonic()
                if cancel_after is not None:
                    threading.Thread(target=lambda: (time.sleep(cancel_after), cancel.set()), daemon=True).start()
                try:
                    sources.install(state, cancel, start + deadline_in)
                except BaseException as exc:
                    caught.append(exc)
                elapsed = time.monotonic() - start
            self.assertTrue(caught, "install returned a CodexBar path")
            return elapsed, caught[0]

        with self.subTest(wait="handshake"):
            needed = sources._CONNECT_SLICE + 0.15
            port_box, accepted, done = [], threading.Event(), threading.Event()

            def serve():
                server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    server.bind(("127.0.0.1", 0))
                    server.listen(1)
                    port_box.append(server.getsockname()[1])
                    server.settimeout(0.2)
                    conn = None
                    opened = time.monotonic()
                    while conn is None and time.monotonic() - opened < 5 and not done.is_set():
                        try:
                            conn, _ = server.accept()
                        except socket.timeout:
                            continue
                    if conn is None:
                        return
                    accepted.set()
                    try:
                        conn.settimeout(1)
                        buf = b""
                        while b"\r\n\r\n" not in buf and len(buf) < 65536 and not done.is_set():
                            piece = conn.recv(4096)
                            if not piece:
                                return
                            buf += piece
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello")
                    except OSError:
                        return
                    finally:
                        conn.close()
                finally:
                    server.close()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                while not port_box and thread.is_alive():
                    time.sleep(0.01)
                self.assertTrue(port_box)
                pending = {}
                real_connect = socket.socket.connect
                real_select = select.select

                def slow_connect(self, address):
                    timeout = self.gettimeout()
                    if timeout == 0:
                        pending[id(self)] = (time.monotonic() + needed, address)
                        raise BlockingIOError(errno.EINPROGRESS, "in progress")
                    if timeout is not None and timeout < needed:
                        time.sleep(max(0, timeout))
                        raise socket.timeout("timed out")
                    time.sleep(needed)
                    return real_connect(self, address)

                def complete(sock, address):
                    pending.pop(id(sock), None)
                    sock.settimeout(None)
                    real_connect(sock, address)

                def slow_select(rlist, wlist, xlist, timeout=None):
                    tracked = [item for item in wlist if id(item) in pending]
                    if not tracked:
                        return real_select(rlist, wlist, xlist, timeout)
                    now = time.monotonic()
                    ready_at = min(pending[id(item)][0] for item in tracked)
                    limit = now + needed if timeout is None else now + max(0.0, timeout)
                    pause = min(ready_at, limit) - now
                    if pause > 0:
                        time.sleep(pause)
                    now = time.monotonic()
                    ready = []
                    for item in tracked:
                        at, address = pending[id(item)]
                        if now + 1e-3 < at:
                            continue
                        complete(item, address)
                        ready.append(item)
                    return [], ready, []

                target = f"http://127.0.0.1:{port_box[0]}/release.tar.gz"
                with patch.object(socket.socket, "connect", slow_connect), \
                        patch.object(select, "select", slow_select):
                    elapsed, exc = run_install(needed + 2.0, target=target)
                self.assertIsInstance(exc, RuntimeError, exc)
                self.assertIn("digest mismatch", str(exc), f"{exc!r} after {elapsed:.2f}s")
                self.assertTrue(accepted.is_set(), "slow handshake never completed")
                self.assertGreaterEqual(elapsed, needed * 0.5)
                self.assertLess(elapsed, needed + 1.2, f"handshake install returned after {elapsed:.2f}s")
            finally:
                done.set()
                thread.join(2)

        def slow_dns(*_args, **_kwargs):
            time.sleep(0.8)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 9))]

        with self.subTest(wait="lookup-deadline"):
            with patch.object(socket, "getaddrinfo", slow_dns):
                elapsed, exc = run_install(0.15)
            self.assertIsInstance(exc, RuntimeError, exc)
            self.assertIn("timed out", str(exc), f"{exc!r} after {elapsed:.2f}s")
            self.assertGreaterEqual(elapsed, 0.08)
            self.assertLess(elapsed, 0.45, f"lookup returned after {elapsed:.2f}s")

        with self.subTest(wait="lookup-cancel"):
            with patch.object(socket, "getaddrinfo", slow_dns):
                elapsed, exc = run_install(30, cancel_after=0.15)
            self.assertIsInstance(exc, RuntimeError, exc)
            self.assertIn("stopped", str(exc), f"{exc!r} after {elapsed:.2f}s")
            self.assertGreaterEqual(elapsed, 0.08)
            self.assertLess(elapsed, 0.5, f"lookup cancel returned after {elapsed:.2f}s")

    def test_failed_connect_on_the_exception_set_tries_the_next_address(self):
        # Winsock reports an unsuccessful nonblocking connect on the exception
        # set. A write-only wait never sees it and spends the deadline there.
        import errno
        import select
        import socket

        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        good = server.getsockname()
        bad = ("127.0.0.1", 1)
        refused = {}
        saw_exception = []
        real_connect = socket.socket.connect
        real_select = select.select
        real_getsockopt = socket.socket.getsockopt

        def connect(self, address):
            if address == bad and self.gettimeout() == 0:
                refused[id(self)] = errno.ECONNREFUSED
                raise BlockingIOError(errno.EINPROGRESS, "in progress")
            return real_connect(self, address)

        def windows_select(rlist, wlist, xlist, timeout=None):
            pending = [item for item in wlist if id(item) in refused]
            if not pending:
                return real_select(rlist, wlist, xlist, timeout)
            # Failure shows up only through exceptfds, which is how Winsock behaves.
            reported = [item for item in pending if item in xlist]
            if not reported:
                if timeout:
                    time.sleep(timeout)
                return [], [], []
            saw_exception.append(bad)
            return [], [], reported

        def getsockopt(self, level, option, *args):
            if option == socket.SO_ERROR and not args and id(self) in refused:
                return refused.pop(id(self))
            return real_getsockopt(self, level, option, *args)

        infos = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", bad),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", good),
        ]
        guard = sources._SocketDeadline(time.monotonic() + 0.8, None)
        try:
            with patch.object(socket, "getaddrinfo", return_value=infos), \
                    patch.object(socket.socket, "connect", connect), \
                    patch.object(socket.socket, "getsockopt", getsockopt), \
                    patch.object(select, "select", windows_select):
                started = time.monotonic()
                sock = sources._connect_bounded(("ignored.example", 9), None, None, guard)
                elapsed = time.monotonic() - started
            try:
                self.assertEqual(sock.getpeername(), good)
            finally:
                sock.close()
            self.assertTrue(saw_exception, "failed connect was not reported on the exception set")
            self.assertLess(elapsed, 0.4, f"fallback connect took {elapsed:.2f}s")
        finally:
            guard.stop()
            server.close()

    def test_fugu_read_returns_by_its_deadline_when_the_body_trickles(self):
        # Socket inactivity does not stop a body that keeps arriving, and a
        # stop has to abort the read before that cap as well.
        import socket
        import urllib.request

        def serve(port_box, ready, done, cancel=None):
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                server.bind(("127.0.0.1", 0))
                server.listen(1)
                port_box.append(server.getsockname()[1])
                ready.set()
                server.settimeout(0.2)
                conn = None
                opened = time.monotonic()
                while conn is None and time.monotonic() - opened < 5 and not done.is_set():
                    try:
                        conn, _ = server.accept()
                    except socket.timeout:
                        continue
                if conn is None:
                    return
                # Same as the download test: stop only after accept, not on a timer.
                if cancel is not None:
                    cancel.set()
                try:
                    buf = b""
                    conn.settimeout(1)
                    while b"\r\n\r\n" not in buf and not done.is_set():
                        try:
                            piece = conn.recv(4096)
                        except socket.timeout:
                            break
                        if not piece:
                            return
                        buf += piece
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000000\r\nConnection: close\r\n\r\n")
                    end = time.monotonic() + 3
                    while time.monotonic() < end and not done.is_set():
                        conn.sendall(b"x")
                        if done.wait(0.03):
                            return
                except OSError:
                    return
                finally:
                    conn.close()
            finally:
                server.close()

        def attempt(delay, cancel_on_accept=False):
            port_box, ready, done = [], threading.Event(), threading.Event()
            cancel = threading.Event()
            thread = threading.Thread(target=serve, args=(port_box, ready, done,
                                                           cancel if cancel_on_accept else None),
                                      daemon=True)
            thread.start()
            try:
                self.assertTrue(ready.wait(2))
                real_open = urllib.request.OpenerDirector.open

                def open_local(self, fullurl, *args, **kwargs):
                    if isinstance(fullurl, urllib.request.Request):
                        fullurl.full_url = f"http://127.0.0.1:{port_box[0]}/v1/usage"
                    return real_open(self, fullurl, *args, **kwargs)

                with patch.object(urllib.request.OpenerDirector, "open", open_local):
                    start = time.monotonic()
                    with self.assertRaises((sources.SourceError, ValueError, OSError)):
                        sources.fugu_read({"api_key": "k"}, start + delay, cancel)
                    elapsed = time.monotonic() - start
                if cancel_on_accept:
                    self.assertTrue(cancel.is_set(), "fugu read never connected")
                else:
                    self.assertGreaterEqual(elapsed, delay * 0.5)
                self.assertLess(elapsed, 1.5, f"fugu read returned after {elapsed:.2f}s")
            finally:
                done.set()
                thread.join(2)

        with self.subTest(wait="deadline"):
            attempt(0.5)
        with self.subTest(wait="cancel"):
            attempt(30, cancel_on_accept=True)

    def test_install_lock_wait_returns_by_the_read_deadline(self):
        release, held = threading.Event(), threading.Event()

        def hold():
            with sources.AUTO_INSTALL_LOCK:
                held.set()
                release.wait()

        holder = threading.Thread(target=hold)
        holder.start()
        self.assertTrue(held.wait(2), "lock holder did not start")
        workers = []
        try:
            with tempfile.TemporaryDirectory() as temporary, \
                    patch.object(sources.urllib.request, "urlopen", side_effect=OSError("offline")):
                state = Path(temporary) / "herd"
                tool = str(sources.tools_dir(state) / "CodexBarCLI")

                def attempt(delay, cancel_after=None):
                    box = []

                    def run():
                        # The deadline starts with the attempt. A clock started
                        # earlier fails when the worker is scheduled late.
                        started = time.monotonic()
                        cancel = threading.Event()
                        if cancel_after is not None:
                            threading.Thread(target=lambda: (time.sleep(cancel_after), cancel.set()),
                                             daemon=True).start()
                        try:
                            sources.auto_install(state, started + delay, cancel)
                        except BaseException as exc:
                            box.append((time.monotonic() - started, exc))
                        else:
                            box.append((time.monotonic() - started, None))

                    worker = threading.Thread(target=run)
                    workers.append(worker)
                    worker.start()
                    worker.join(1.5)
                    self.assertTrue(box, "lock wait produced no result")
                    return worker, box[0][0], box[0][1]

                try:
                    with self.subTest(wait="deadline"):
                        worker, elapsed, exc = attempt(0.4)
                        self.assertFalse(worker.is_alive(), f"lock wait still blocked after {elapsed:.2f}s")
                        self.assertGreaterEqual(elapsed, 0.3)
                        self.assertLess(elapsed, 1.5, f"lock wait returned after {elapsed:.2f}s")
                        self.assertIsInstance(exc, sources.SourceError)
                        self.assertEqual(exc.state, "Last update failed")
                        self.assertNotIn(tool, sources.AUTO_INSTALL_TRIED)
                    with self.subTest(wait="cancel"):
                        worker, elapsed, exc = attempt(30, cancel_after=0.25)
                        self.assertFalse(worker.is_alive(), f"cancelled lock wait still blocked after {elapsed:.2f}s")
                        self.assertGreaterEqual(elapsed, 0.2)
                        self.assertLess(elapsed, 1.5, f"cancelled lock wait returned after {elapsed:.2f}s")
                        self.assertIsInstance(exc, sources.SourceError)
                        self.assertEqual(exc.state, sources.CODEXBAR_MISSING)
                        self.assertNotIn(tool, sources.AUTO_INSTALL_TRIED)
                finally:
                    release.set()
                    holder.join(2)
                    for worker in workers:
                        worker.join(2)
        finally:
            release.set()
            holder.join(2)

    def test_installer_stops_when_the_watcher_stops(self):
        with tempfile.TemporaryDirectory() as temporary:
            stop = threading.Event()
            stop.set()
            with patch.dict(os.environ, {"HERDR_PLUGIN_STATE_DIR": temporary}), \
                    patch.object(sources.platform, "system", return_value="Darwin"), \
                    patch.object(sources.platform, "machine", return_value="arm64"), \
                    patch.object(sources.urllib.request, "urlopen", return_value=io.BytesIO(b"x" * 10)):
                with self.assertRaisesRegex(RuntimeError, "install was stopped"):
                    sources.install(Path(temporary) / "herd", stop)
            self.assertFalse((Path(temporary) / "tools/codexbar/0.74.0").exists())

    def test_first_failed_scan_retains_same_lifetime_membership_without_quota(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            server = {"key": "server", "lifetime": "one"}
            original = usage.Collector(root / "state", root / "shared", "herdr", server)
            original.validated = True
            original.bindings["a"] = {"scope": {"provider": "codex"}, "tabs": {"1", "2"}}
            original.cache["a"] = {"state": "Measured", "result": measured()}
            original.write()
            original.close()
            follower = usage.Collector(root / "state", root / "shared", "herdr", server)
            try:
                with patch.object(runtime, "server_identity", return_value=server), patch.object(field, "snapshot", side_effect=RuntimeError()):
                    follower.scan()
                rows = follower.write()["rows"]
                self.assertEqual(rows, [{"provider": "codex", "tabs": 2, "state": "Account unknown"}])
                self.assertNotIn("windows", rows[0])
                with patch.object(runtime, "server_identity", return_value=dict(server, lifetime="two")), patch.object(field, "snapshot", side_effect=RuntimeError()):
                    follower.scan()
                self.assertEqual(follower.write()["rows"], [])
            finally:
                follower.close()

    def test_field_tab_cli_has_full_setup_deadline(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(sys, "argv", ["field-status", "--state-dir", temporary, "pane"]), \
                patch.object(field, "open_pane", return_value=("pane", False)) as opened:
            self.assertEqual(field.main(), 0)
            self.assertEqual(opened.call_args.args[-1], 15)


class HerdrTimeoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.endpoint = self.root / "socket"
        self.endpoint.touch()
        self.auth = self.root / "auth.json"
        self.auth.write_text("{}")
        self.set_provider("codex")
        self.tabs = [{"tab_id": "t1"}]
        self.agents = [{"agent": "codex", "tab_id": "t1", "pane_id": "p1"}]
        self.timed_out = False
        self.mismatch_pids = set()

        patches = contextlib.ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.object(runtime.subprocess, "run", side_effect=self.run_herdr))
        patches.enter_context(patch.object(field, "snapshot", side_effect=lambda *_: (self.tabs, self.agents, [])))
        patches.enter_context(patch.object(runtime, "process_start", return_value="started"))
        patches.enter_context(patch.object(runtime, "process_executable", return_value="/bin/codex"))
        patches.enter_context(patch.object(runtime, "process_environment", return_value={}))
        patches.enter_context(patch.object(sources, "scope_for", side_effect=self.scope_for))
        patches.enter_context(patch.object(sources, "configured_fugu_scope", return_value=None))
        patches.enter_context(patch.object(sources, "configured_teamclaude_scope", return_value=None))

    def set_provider(self, provider):
        self.scope = {"provider": provider, "key": provider, "files": [str(self.auth)]}
        self.scope["stamp"] = sources.current_stamp(self.scope)

    def run_herdr(self, command, **kwargs):
        if command[-2:] == ["status", "--json"]:
            response = {"server": {"running": True, "socket": str(self.endpoint)}}
        elif "process-info" in command:
            if self.timed_out:
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            argv = ["codex", "-p", "fugu"] if self.scope["provider"] == "fugu" else ["codex"]
            process = {"pid": 100 + int(command[-1][1:]), "argv": argv}
            response = {"result": {"process_info": {"shell_pid": 10, "foreground_processes": [process]}}}
        else:
            self.fail(f"Unexpected Herdr command: {command}")
        return subprocess.CompletedProcess(command, 0, json.dumps(response), "")

    def scope_for(self, provider, process, env):
        if process["pid"] in self.mismatch_pids:
            raise sources.SourceError("Account unknown")
        return self.scope

    def collector(self):
        server = runtime.server_identity("herdr", 2)
        collector = usage.Collector(self.root / "state", self.root / "shared", "herdr", server)
        self.addCleanup(collector.close)
        return collector

    def test_one_herdr_timeout_keeps_binding_and_in_flight_read(self):
        for provider in ("codex", "fugu"):
            with self.subTest(provider=provider):
                self.set_provider(provider)
                self.timed_out = False
                collector = self.collector()
                collector.scan()
                entry = collector.bindings[provider]
                future = Future()
                result = measured(provider)
                result["provider"] = provider
                future.set_result(result)
                collector.pending[provider] = future, collector.generation(entry)

                self.timed_out = True
                collector.scan()
                self.assertIn(provider, collector.bindings)
                self.assertEqual(collector.bindings[provider]["tabs"], {"t1"})
                self.assertEqual(collector.notices, {})
                collector.drain()
                self.assertEqual(collector.cache[provider]["result"], result)
                self.assertNotIn(provider, collector.pending)

    def test_second_consecutive_timeout_drops_until_verified_again(self):
        collector = self.collector()
        collector.scan()
        self.timed_out = True
        collector.scan()
        self.assertIn("codex", collector.bindings)
        collector.scan()
        self.assertNotIn("codex", collector.bindings)
        self.assertEqual(collector.notices, {("codex", "Account unknown"): {"t1"}})

        self.timed_out = False
        collector.scan()
        self.timed_out = True
        collector.scan()
        self.assertIn("codex", collector.bindings)
        self.timed_out = False
        collector.scan()
        self.timed_out = True
        collector.scan()
        self.assertIn("codex", collector.bindings)

    def test_mismatch_drops_binding_and_its_unfinished_read(self):
        for with_sibling in (False, True):
            with self.subTest(with_sibling=with_sibling):
                if with_sibling:
                    self.tabs.append({"tab_id": "t2"})
                    self.agents.append({"agent": "codex", "tab_id": "t2", "pane_id": "p2"})
                collector = self.collector()
                collector.scan()
                future = Future()
                collector.pending["codex"] = future, collector.generation(collector.bindings["codex"])

                self.mismatch_pids = {101}
                collector.scan()
                self.mismatch_pids.clear()
                if with_sibling:
                    self.assertEqual(collector.bindings["codex"]["tabs"], {"t2"})
                else:
                    self.assertNotIn("codex", collector.bindings)
                self.assertEqual(collector.notices, {("codex", "Account unknown"): {"t1"}})
                collector.drain()

                collector.scan()
                self.assertEqual(collector.bindings["codex"]["tabs"], {tab["tab_id"] for tab in self.tabs})
                future.set_result(measured("old"))
                collector.drain()
                self.assertNotIn("codex", collector.cache)
                self.assertNotIn("codex", collector.pending)

    def test_confirming_read_timeout_is_not_an_account_error(self):
        process = {"pid": 101, "argv": ["codex"], "executable": "/bin/codex"}
        checked = {"process": process, "start": "started", "scope": self.scope, "hint": "codex"}

        def read_after():
            return field.control("herdr", ["pane", "process-info", "--pane", "p1"], 2)

        self.timed_out = True
        with self.assertRaises(RuntimeError) as failure:
            usage.confirm_process(checked, read_after)
        self.assertNotIsInstance(failure.exception, sources.SourceError)
        self.assertIn("timed out", str(failure.exception))
        self.assertIs(getattr(failure.exception, "checked", None), checked)


HERE = str(Path(__file__).resolve().parent)


def desktop_world(agents=("codex",), argv=None, bridge=None, server=None):
    """One desktop read: tab t<i> holds agent pane p<i>, whose program is pid 100+i."""
    rows, terminals = [], {}
    for index, agent in enumerate(agents):
        row = {"agent": agent, "tab_id": f"t{index}", "pane_id": f"p{index}", "terminal_id": f"term{index}"}
        if bridge:
            row.update(legacy_binary=bridge[0], legacy_pane_id=bridge[1])
        rows.append(row)
        terminals[row["terminal_id"]] = {"pid": 10 + index, "cwd": HERE, "foreground": {
            "pid": 100 + index, "argv": list(argv or [agent]), "cwd": HERE}}
    view = {"workspaces": [], "tabs": [{"tab_id": row["tab_id"]} for row in rows], "agents": rows, "panes": rows}
    return usage.desktop.World(server or {"key": "core", "lifetime": "one"}, view, terminals)


def core_terminal(address, pid, app=None, **fields):
    return {
        "address": address,
        "state": "live",
        "cwd": HERE,
        "pid": pid - 50,
        "status": {"app": app, "state": "working"} if app else None,
        "foreground": {"pid": pid, "argv": [app or "sh"], "cwd": HERE},
        **fields,
    }


def outside_tab_world(*parked, parent_tab="tb1", parent_app="claude-code"):
    tabs = [] if parent_tab is None else [
        {"id": parent_tab, "name": parent_tab, "terminals": [{"pane": "p1", "terminal": "t1"}]}
    ]
    inventory = {"spaces": [{"id": "w1", "name": "Local", "tabs": tabs}]}
    terminals = {row["address"]: row for row in (core_terminal("t1", 101, parent_app), *parked)}
    view = usage.desktop.snapshot(inventory, terminals, {})
    return usage.desktop.World({"key": "core", "lifetime": "one"}, view, terminals)


@contextlib.contextmanager
def logins(starts=None, stamps=None):
    """Each agent process has its own login, named after its pid and service."""
    def scope(provider, process, env):
        return {"key": f"{provider}-{process['pid']}", "provider": provider, "stamp": "stamp"}
    with patch.object(runtime, "process_start", side_effect=starts or (lambda pid: "started")), \
            patch.object(runtime, "process_environment", return_value={}), \
            patch.object(runtime, "process_executable", return_value="/bin/agent"), \
            patch.object(sources, "scope_for", side_effect=scope), \
            patch.object(sources, "current_stamp", side_effect=stamps or (lambda scope: scope["stamp"])):
        yield


class DesktopScanTests(unittest.TestCase):
    def setUp(self):
        configured = patch.object(sources, "configured_fugu_scope", return_value=None)
        configured.start()
        self.addCleanup(configured.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.reader = str(usage.desktop.READER)

    def collector(self):
        collector = usage.Collector(self.root / "state", self.root / "shared", self.reader, {"key": "core", "lifetime": "one"})
        self.addCleanup(collector.close)
        return collector

    def test_desktop_watch_cycle_reads_the_world_twice_for_any_number_of_agents(self):
        server = {"key": "core", "lifetime": "one"}
        for count in (1, 6):
            reads, statuses, draws = [], [], []

            def read_world(seconds=5):
                reads.append(seconds)
                return desktop_world(("codex",) * count)

            def status(timeout):
                statuses.append(timeout)
                return server

            class Screen:
                def __init__(self, stop):
                    self.stop = stop

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def draw(self, output):
                    draws.append(output)
                    self.stop.set()

                def wait(self, _):
                    pass

            with self.subTest(count=count), logins(), \
                    patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / f"xdg{count}")}), \
                    patch.object(usage.desktop, "read_world", side_effect=read_world), \
                    patch.object(usage.desktop, "server_identity", side_effect=status), \
                    patch.object(sources, "fetch", side_effect=sources.SourceError("Limits unavailable")), \
                    patch.object(usage, "Readout", Screen):
                usage.run(self.root / "state", self.reader, True, threading.Event(), 5)
                self.assertEqual((len(statuses), len(reads)), (1, 2))
                self.assertIn("OpenAI", draws[0])

    def test_process_changed_between_the_two_reads_is_account_unknown(self):
        for change in ("argv", "start", "stamp"):
            reads = [desktop_world(), desktop_world(argv=["codex", "resume"]) if change == "argv" else desktop_world()]
            starts = iter(["first", "second"]) if change == "start" else None
            stamps = iter(["changed"]) if change == "stamp" else None
            collector = self.collector()
            with self.subTest(change=change), \
                    logins(starts and (lambda pid: next(starts)), stamps and (lambda scope: next(stamps))), \
                    patch.object(usage.desktop, "read_world", side_effect=reads):
                collector.scan()
                self.assertEqual(collector.bindings, {})
                self.assertEqual(collector.notices, {("codex", "Account unknown"): {"t0"}})

    def test_failed_second_read_hides_an_account_whose_login_changed(self):
        collector = self.collector()
        with logins(), patch.object(usage.desktop, "read_world", side_effect=[desktop_world(("codex", "codex"))] * 2):
            collector.scan()
        # A configured login has no tab to check, and an inherited reading has no binding yet.
        collector.bindings["configured"] = {"scope": {"key": "configured", "provider": "fugu"}, "tabs": set()}
        for key in ("codex-100", "codex-101", "configured", "inherited"):
            collector.cache[key] = {"state": "Measured", "result": dict(measured(), account=key), "next_at": time.time() + 60}

        def relogged(provider, process, env):
            # The first tab's login changed after the last scan; the second tab's did not.
            suffix = "-new" if process["pid"] == 100 else ""
            return {"key": f"{provider}-{process['pid']}{suffix}", "provider": provider, "stamp": "stamp"}
        with logins(), patch.object(sources, "scope_for", side_effect=relogged), \
                patch.object(usage.desktop, "read_world", side_effect=[
                    desktop_world(("codex", "codex")), RuntimeError("Herdr desktop read timed out")]):
            collector.scan()
        self.assertTrue(collector.scan_error)
        self.assertEqual(sorted(collector.bindings), ["codex-101", "configured"])
        self.assertEqual(sorted(collector.cache), ["codex-101", "configured", "inherited"])
        snapshot = collector.write()
        self.assertTrue(snapshot["scan_failed"])
        self.assertEqual(sorted(row.get("account") for row in snapshot["rows"]), ["codex-101", "configured"])

    def test_core_restart_between_the_reads_hides_every_old_measurement(self):
        server = {"key": "core", "lifetime": "one"}
        save = field.write_json

        def full_disk(path, data):
            if path.name == "snapshot.json" and data["server"]["lifetime"] == "two":
                raise OSError("No space left on device")
            save(path, data)
        for saving in (save, full_disk):
            draws = []

            class Screen:
                def __init__(self, stop):
                    self.stop = stop

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def draw(self, output):
                    draws.append(output)
                    if len(draws) == 3:
                        self.stop.set()

                def wait(self, _):
                    pass
            restarted = desktop_world(server={"key": "core", "lifetime": "two"})
            with self.subTest(save=saving.__name__), \
                    patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / saving.__name__)}):
                field.write_json(runtime.shared_dir(server) / "snapshot.json", {"server": server, "bindings": {
                    "codex-100": {"state": "Measured", "result": dict(measured(), account="c"),
                                   "next_at": time.time() + 600}}})
                with logins(), patch.object(field, "write_json", side_effect=saving), \
                        patch.object(usage.desktop, "read_world", side_effect=[desktop_world()] * 3 + [restarted]), \
                        patch.object(usage.desktop, "server_identity",
                                     side_effect=[server, server, RuntimeError("Herdr desktop read timed out")]), \
                        patch.object(sources, "fetch", side_effect=sources.SourceError("Limits unavailable")), \
                        patch.object(usage, "Readout", Screen):
                    usage.run(self.root / "state", self.reader, True, threading.Event(), 5)
                self.assertIn("79%", draws[0])
                self.assertNotIn("79%", draws[1])
                self.assertEqual(draws[2], "Plan Usage\nHerdr desktop read timed out\n")

    def test_bridged_pane_is_checked_on_its_legacy_pane_and_fails_closed_when_the_bridge_moves(self):
        legacy = ("/opt/herdr/bin/herdr", "w1:p3")
        for second, bound in ((legacy, True), (("/opt/herdr/bin/herdr", "w1:p9"), False), (None, False)):
            calls = []

            def control(binary, args, timeout):
                calls.append((binary, args[-1]))
                return {"process_info": {"shell_pid": 10, "foreground_processes": [
                    {"pid": 100, "argv": ["codex"], "cwd": HERE}]}}
            collector = self.collector()
            with self.subTest(second=second), logins(), patch.object(field, "control", side_effect=control), \
                    patch.object(usage.desktop, "read_world", side_effect=[
                        desktop_world(bridge=legacy), desktop_world(bridge=second)]):
                collector.scan()
                self.assertEqual(bool(collector.bindings), bound)
                self.assertEqual(calls, [legacy] * (2 if bound else 1))

    def scan_desktop_pair(self, collector, first, second):
        def raise_error():
            raise second

        def confirming_read():
            if isinstance(second, Exception):
                return usage.desktop.boundary_errors(raise_error)
            return second

        reads = iter((lambda: first, confirming_read))
        with patch.object(usage.desktop, "read_world", side_effect=lambda: next(reads)()):
            collector.scan()

    def test_desktop_failed_confirmation_keeps_binding_once(self):
        for provider in ("codex", "fugu"):
            with self.subTest(provider=provider), logins():
                collector = self.collector()
                argv = ["codex", "-p", "fugu"] if provider == "fugu" else ["codex"]
                world = desktop_world(argv=argv)
                scope = {"key": provider, "provider": provider, "stamp": "stamp"}
                timeout = subprocess.TimeoutExpired("desktop read", 2)
                with patch.object(sources, "scope_for", return_value=scope):
                    self.scan_desktop_pair(collector, world, world)
                    cached = {"state": "Measured", "result": measured()}
                    collector.cache[provider] = cached
                    self.scan_desktop_pair(collector, world, timeout)
                    self.assertTrue(collector.scan_error)
                    self.assertEqual(collector.bindings[provider]["tabs"], {"t0"})
                    self.assertEqual(collector.cache[provider], cached)
                    self.assertEqual(collector.notices, {})
                    self.scan_desktop_pair(collector, world, timeout)
                self.assertNotIn(provider, collector.bindings)
                self.assertNotIn(provider, collector.cache)
                self.assertEqual(collector.notices, {(provider, "Account unknown"): {"t0"}})

    def test_desktop_wrapped_terminal_binds_the_child_account(self):
        wrapped = ["/bin/zsh", "-lic", '"$@"; exec "$0" -li', "/bin/zsh", "codex", "resume"]
        world = desktop_world(argv=wrapped)
        collector = self.collector()
        with logins(), patch.object(runtime, "child_pids", return_value={501}), \
                patch.object(usage.desktop, "process_argv", return_value=wrapped[4:]):
            self.scan_desktop_pair(collector, world, world)
        self.assertEqual(set(collector.bindings), {"codex-501"})

    def test_desktop_confirmation_timeout_preserves_first_read_source_error(self):
        collector = self.collector()
        world = desktop_world(argv=["codex", "-p", "fugu"])
        state = sources.FUGU_KEY_MISSING
        errors = [sources.SourceError(state), sources.SourceError(state)]
        with logins(), patch.object(sources, "scope_for", side_effect=errors):
            self.scan_desktop_pair(collector, world, world)
            self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))

        rows = collector.write()["rows"]
        self.assertEqual(rows, [{"provider": "fugu", "state": state, "tabs": 1}])

    def test_desktop_failed_confirmation_with_changed_account_drops_at_once(self):
        collector = self.collector()
        world = desktop_world()
        with logins():
            self.scan_desktop_pair(collector, world, world)
            self.assertIn("codex-100", collector.bindings)
            changed = {"key": "changed", "provider": "codex", "stamp": "stamp"}
            with patch.object(sources, "scope_for", return_value=changed):
                self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))
        self.assertEqual(collector.bindings, {})

    def test_desktop_failed_confirmation_with_restarted_process_drops_at_once(self):
        collector = self.collector()
        world = desktop_world()
        with logins():
            self.scan_desktop_pair(collector, world, world)
            self.assertIn("codex-100", collector.bindings)
            with patch.object(runtime, "process_start", return_value="restarted"):
                self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))
        self.assertEqual(collector.bindings, {})

    def test_desktop_malformed_confirmation_applies_known_change(self):
        collector = self.collector()
        world = desktop_world(("codex", "codex"))
        scope = {"key": "same", "provider": "codex", "stamp": "stamp"}
        changed = dict(scope, key="changed")

        def resolve(provider, process, env):
            return changed if process["pid"] == 100 else scope

        def first_read_timeout():
            raise subprocess.TimeoutExpired("desktop process info", 2)

        process_info = usage.desktop.process_info

        def read_process(world, pane, timeout):
            if pane == "p0":
                return usage.desktop.boundary_errors(first_read_timeout)
            return process_info(world, pane, timeout)

        with logins():
            with patch.object(sources, "scope_for", return_value=scope):
                self.scan_desktop_pair(collector, world, world)
                self.assertEqual(collector.bindings["same"]["tabs"], {"t0", "t1"})
            with patch.object(sources, "scope_for", side_effect=resolve):
                self.scan_desktop_pair(collector, world, ValueError("unexpected reply"))
            self.assertEqual(collector.bindings["same"]["tabs"], {"t1"})
            self.assertNotIn("changed", collector.bindings)
            with patch.object(sources, "scope_for", return_value=scope), \
                    patch.object(usage.desktop, "process_info", side_effect=read_process):
                self.scan_desktop_pair(collector, world, world)
            self.assertEqual(collector.bindings["same"]["tabs"], {"t1"})

    def test_confirming_timeout_after_process_exit_drops(self):
        collector = self.collector()
        world = desktop_world()
        with logins():
            self.scan_desktop_pair(collector, world, world)
            self.assertIn("codex-100", collector.bindings)
            with patch.object(runtime, "process_start", side_effect=["started", ""]):
                self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))
        self.assertEqual(collector.bindings, {})

    def test_closed_tab_is_removed_from_failed_confirmation_notice(self):
        collector = self.collector()
        world = desktop_world()
        timeout = subprocess.TimeoutExpired("desktop read", 2)
        with logins():
            self.scan_desktop_pair(collector, world, world)
            self.scan_desktop_pair(collector, world, timeout)
            self.scan_desktop_pair(collector, world, timeout)
            self.assertEqual(collector.notices, {("codex", "Account unknown"): {"t0"}})
            self.scan_desktop_pair(collector, desktop_world(()), timeout)
        snapshot = collector.write()
        self.assertEqual(snapshot["rows"], [])
        self.assertEqual(snapshot["membership"], [])

    def test_switched_pinned_login_drops_cached_reading_on_failed_confirmation(self):
        collector = self.collector()
        world = desktop_world(())
        field.write_json(collector.shared / "usage-preferences.json", {"pinned_providers": ["claude"]})
        cli = self.root / "claude.exe"
        cli.touch()
        cli.chmod(0o700)
        env = {"HOME": str(self.root), "USERPROFILE": str(self.root), "CLAUDE_CONFIG_DIR": str(self.root / "A")}
        with patch.dict(os.environ, env, clear=True), patch.object(usage.shutil, "which", return_value=str(cli)):
            self.scan_desktop_pair(collector, world, world)
            prior, = collector.bindings
            collector.cache[prior] = {"state": "Measured", "result": dict(measured(), provider="claude")}
            os.environ["CLAUDE_CONFIG_DIR"] = str(self.root / "B")
            self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))
            self.assertNotIn(prior, collector.bindings)
            self.assertNotIn(prior, collector.cache)

    def test_rotated_pool_key_cannot_reuse_cache_after_failed_confirmation(self):
        collector = self.collector()
        world = desktop_world(())
        env = {"LANTERN_TEAMCLAUDE_URL": "https://pool.example", "LANTERN_TEAMCLAUDE_API_KEY": "old"}
        with patch.dict(os.environ, env, clear=True):
            self.scan_desktop_pair(collector, world, world)
            prior = sources.configured_teamclaude_scope(os.environ)["key"]
            self.assertIn(prior, collector.bindings)
            collector.cache[prior] = {"state": "Measured", "result": dict(measured(), provider="teamclaude")}
            os.environ["LANTERN_TEAMCLAUDE_API_KEY"] = "new"
            self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))
            self.assertNotIn(prior, collector.bindings)
            self.assertNotIn(prior, collector.cache)

    def test_configured_login_without_tabs_needs_a_current_stamp_on_failed_confirmation(self):
        collector = self.collector()
        world = desktop_world(())
        config = self.root / "fugu.config.toml"
        config.write_text("first")
        scope = {"key": "old", "provider": "fugu", "files": [str(config)]}
        stamp = sources.current_stamp
        scope["stamp"] = stamp(scope)
        timeout = subprocess.TimeoutExpired("desktop read", 2)
        with logins(), patch.object(sources, "current_stamp", side_effect=stamp), \
                patch.object(sources, "configured_fugu_scope", return_value=scope):
            self.scan_desktop_pair(collector, world, world)
            collector.cache["old"] = {"state": "Measured", "result": dict(measured(), provider="fugu")}
            self.scan_desktop_pair(collector, world, timeout)
            self.assertTrue(collector.write()["rows"])
            config.write_text("different account")
            self.scan_desktop_pair(collector, world, timeout)
            self.assertEqual(collector.write()["rows"], [])
            self.assertNotIn("old", collector.cache)

    def test_excluding_codex_retains_a_fugu_profile_only(self):
        collector = self.collector()
        world = desktop_world(("codex", "codex"))
        world.terminals["term0"]["foreground"]["argv"] += ["-p", "fugu"]
        field.write_json(collector.shared / "usage-preferences.json", {"excluded_providers": ["codex"]})

        def local_scope(provider, process, env):
            service = "fugu" if "fugu" in process["argv"] else provider
            return {"key": service, "provider": service, "stamp": "stamp"}

        with logins(), patch.object(sources, "scope_for", side_effect=local_scope), \
                patch.object(collector.pool, "submit") as submit:
            self.scan_desktop_pair(collector, world, world)
            collector.schedule()
            self.assertEqual([call.args[1]["provider"] for call in submit.call_args_list], ["fugu"])
            self.assertEqual(collector.bindings["fugu"]["tabs"], {"t0"})

    def test_configured_binding_with_a_changed_stamp_is_removed_after_last_tab(self):
        collector = self.collector()
        world = desktop_world(argv=["codex", "-p", "fugu"])
        config = self.root / "fugu.config.toml"
        config.write_text("old configuration")
        scope = {"key": "old", "provider": "fugu", "files": [str(config)]}
        current_stamp = sources.current_stamp
        scope["stamp"] = current_stamp(scope)
        with logins(), patch.object(sources, "current_stamp", side_effect=current_stamp), \
                patch.object(sources, "configured_fugu_scope", return_value=scope), \
                patch.object(sources, "scope_for", return_value=scope):
            self.scan_desktop_pair(collector, world, world)
            self.assertEqual(collector.bindings["old"]["tabs"], {"t0"})
            collector.cache["old"] = {"state": "Measured", "result": measured()}
            config.write_text("new configuration with a changed stamp")
            changed = dict(scope, key="new", stamp=current_stamp(scope))
            self.assertNotEqual(changed["stamp"], scope["stamp"])
            with patch.object(sources, "scope_for", return_value=changed):
                self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))
        self.assertEqual(collector.bindings, {})
        self.assertNotIn("old", collector.cache)

    def test_pool_exclusion_and_rotation_drop_cached_rows_during_timeout(self):
        collector = self.collector()
        world = desktop_world(argv=["codex"])
        env = {"LANTERN_TEAMCLAUDE_URL": "https://proxy.example.com", "LANTERN_TEAMCLAUDE_API_KEY": "fixture"}
        with logins(stamps=lambda scope: scope.get("stamp", "fixture")), patch.dict(os.environ, env), patch.object(sources, "scope_for", side_effect=sources.SourceError("Account unknown")):
            self.scan_desktop_pair(collector, world, world)
            old = set(collector.bindings)
            self.assertEqual(len(old), 2)
            for key in old:
                collector.cache[key] = {"state": "Measured", "result": {"account": key, "provider": collector.bindings[key]["scope"].get("row", "teamclaude"), "windows": [], "observed_at": time.time()}}
            field.write_json(collector.shared / "usage-preferences.json", {"excluded_providers": ["codex"]})
            self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))
            self.assertEqual(len(collector.bindings), 1)
            self.assertFalse(any(row["provider"] == "teamclaude_codex" for row in collector.write()["rows"]))
            os.environ["LANTERN_TEAMCLAUDE_API_KEY"] = "rotated"
            self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))
            self.assertFalse(old & set(collector.bindings))
            self.assertFalse(old & set(collector.cache))

    def test_excluded_provider_drops_and_pinned_provider_survives_confirmation_failure(self):
        collector = self.collector()
        world = desktop_world(argv=["codex", "-p", "fugu"])
        fugu_scope = {"key": "fugu-key", "provider": "fugu", "files": [], "stamp": "s"}
        agy_scope = {"key": "agy-pin", "provider": "agy", "files": [], "stamp": "s"}
        field.write_json(collector.shared / "usage-preferences.json", {"pinned_providers": ["agy"]})
        with logins(), patch.object(sources, "current_stamp", return_value="s"), \
                patch.object(usage.shutil, "which", return_value="/usr/bin/agy"), \
                patch.object(sources, "scope_for", side_effect=lambda p, *_: agy_scope if p == "agy" else fugu_scope):
            self.scan_desktop_pair(collector, world, world)
            self.assertEqual(set(collector.bindings), {"fugu-key", "agy-pin"})
            collector.cache["fugu-key"] = {"state": "Measured", "result": measured()}
            collector.cache["agy-pin"] = {"state": "Measured", "result": measured("agy")}
            field.write_json(collector.shared / "usage-preferences.json", {
                "excluded_providers": ["fugu"], "pinned_providers": ["agy"]})
            self.scan_desktop_pair(collector, world, subprocess.TimeoutExpired("desktop read", 2))
        self.assertEqual(set(collector.bindings), {"agy-pin"})
        self.assertNotIn("fugu-key", collector.cache)
        self.assertIn("agy-pin", collector.cache)
        self.assertEqual(collector.notices, {})


    def test_invalid_preferences_keep_the_last_good_selection(self):
        collector = self.collector()
        world = desktop_world()
        preferences = collector.shared / "usage-preferences.json"
        field.write_json(preferences, {"excluded_providers": ["codex"], "pinned_providers": ["agy"]})
        agy = {"key": "agy-pin", "provider": "agy", "stamp": "stamp"}
        with logins(), patch.object(usage, "pinned_scope", return_value=agy), \
                patch.object(collector.pool, "submit") as submit:
            self.scan_desktop_pair(collector, world, world)
            collector.cache["agy-pin"] = {"state": "Measured", "result": measured("agy")}
            preferences.write_text('{"pinned_providers": ["agy"],}')
            self.scan_desktop_pair(collector, world, world)
            collector.schedule(force=True)
            submit.assert_not_called()
            self.assertEqual(set(collector.bindings), {"agy-pin"})
            self.assertIn("agy-pin", collector.cache)
            collector.write()

            # A new view knows no selection, but must not discard the saved reading.
            fresh = self.collector()
            self.scan_desktop_pair(fresh, world, world)
            snapshot = fresh.write()
            self.assertIn("agy-pin", snapshot["bindings"])
            self.assertEqual([(row["provider"], row["state"]) for row in snapshot["rows"]],
                             [("codex", "Limits unavailable")])

            # A selection does not carry over to another Herdr lifetime.
            restarted = desktop_world(server={"key": "core", "lifetime": "two"})
            self.scan_desktop_pair(collector, restarted, restarted)
            self.assertEqual(set(collector.bindings), {"codex-100"})

    def scan_outside_tab_worlds(self, collector, first, second):
        with logins(), patch.object(usage.desktop, "read_world", side_effect=[first, second]):
            collector.scan()
        self.assertFalse(collector.scan_error)

    def test_out_of_tab_sub_agent_counts_under_parent_tab(self):
        for name in ({}, {"name": None}):
            with self.subTest(name=name):
                collector = self.collector()
                child = core_terminal("t2", 102, "codex", parent="t1", **name)
                world = outside_tab_world(child)
                self.scan_outside_tab_worlds(collector, world, world)
                codex = [entry for entry in collector.bindings.values()
                         if entry["scope"]["provider"] == "codex"]
                self.assertEqual([entry["tabs"] for entry in codex], [{"tb1"}])
                rows = [row for row in collector.write()["rows"] if row["provider"] == "codex"]
                self.assertEqual([row["tabs"] for row in rows], [1])

    def test_nested_sub_agent_counts_under_root_tab(self):
        collector = self.collector()
        first_child = core_terminal("t2", 102, "codex", parent="t1")
        nested = core_terminal("t3", 103, "codex", parent="t2")
        world = outside_tab_world(first_child, nested)
        self.scan_outside_tab_worlds(collector, world, world)
        self.assertIn("codex-103", collector.bindings)
        self.assertEqual(collector.bindings["codex-103"]["tabs"], {"tb1"})

    def test_sub_agent_through_a_non_agent_intermediate_counts(self):
        collector = self.collector()
        intermediate = core_terminal("t7", 107, parent="t1")
        reviewer = core_terminal("t8", 108, "codex", parent="t7")
        world = outside_tab_world(intermediate, reviewer)
        self.scan_outside_tab_worlds(collector, world, world)
        self.assertIn("codex-108", collector.bindings)
        self.assertEqual(collector.bindings["codex-108"]["tabs"], {"tb1"})

    def test_unconfirmed_sub_agent_publishes_nothing_for_that_scan(self):
        for scenario, provider, second_tab in (("moved", "codex", "tb2"),
                                               ("parent_closed", "codex", None),
                                               ("unsupported_moved", "gemini", "tb2")):
            with self.subTest(scenario=scenario):
                collector = self.collector()
                child = core_terminal("t2", 102, provider, parent="t1")
                first = outside_tab_world(child, parent_app=None)
                second = outside_tab_world(child, parent_tab=second_tab, parent_app=None)
                self.scan_outside_tab_worlds(collector, first, second)
                self.assertFalse(any(e["scope"]["provider"] == provider for e in collector.bindings.values()))
                self.assertFalse(any(key[0] == provider for key in collector.notices))
                snapshot = collector.write()
                self.assertFalse(any(row["provider"] == provider for row in snapshot["rows"]))
                self.assertFalse(any("tb1" in entry["tabs"] for entry in snapshot["membership"]))

                if second_tab is not None:
                    self.scan_outside_tab_worlds(collector, second, second)
                    membership = [entry for entry in collector.write()["membership"] if entry["provider"] == provider]
                    self.assertEqual(membership, [{"provider": provider, "tabs": [second_tab]}])

    def test_sub_agent_without_a_determinable_parent_is_not_counted(self):
        valid = core_terminal("t2", 102, "codex", parent="t1")
        cases = {
            "null_parent": [core_terminal("t3", 103, "codex", parent=None)],
            "omitted_parent": [core_terminal("t3", 103, "codex")],
            "non_string_parent": [core_terminal("t3", 103, "codex", parent=12)],
            "remote_parent": [core_terminal("t3", 103, "codex", parent="mini/t4")],
            "unknown_parent": [core_terminal("t3", 103, "codex", parent="t99")],
            "cycle": [core_terminal("t5", 105, "codex", parent="t6"),
                      core_terminal("t6", 106, "codex", parent="t5")],
            "invalid_status": [core_terminal("t3", 103, "codex", parent="t1", status=["codex"])],
        }
        for scenario, invalid in cases.items():
            with self.subTest(scenario=scenario):
                collector = self.collector()
                world = outside_tab_world(valid, *invalid)
                self.assertEqual([row["terminal_id"] for row in world.view["agents"]], ["t1"])
                self.assertEqual([row["terminal_id"] for row in world.view.get("sub_agents", [])], ["t2"])
                self.scan_outside_tab_worlds(collector, world, world)
                codex = {key for key, entry in collector.bindings.items()
                         if entry["scope"]["provider"] == "codex"}
                self.assertEqual(codex, {"codex-102"})
                self.assertFalse(any(provider == "codex" for provider, _ in collector.notices))


class ViewTests(unittest.TestCase):
    maxDiff = None
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / "plugin-state/herd"
        self.fixture = self.root / "fixture.json"
        (self.root / "socket").touch()
        self.fixture.write_text(json.dumps({"workspace": True,
            "tabs": {"w9:t1": {"tab_id": "w9:t1", "workspace_id": "w9", "label": "home", "pane_count": 1}},
            "panes": {"w9:p1": {"pane_id": "w9:p1", "tab_id": "w9:t1", "workspace_id": "w9", "label": "Lantern", "agent": "codex"}}}))
        self.fake = self.root / "herdr"
        self.fake.write_bytes(b'#!/bin/sh\nexec "$VIEWS_PYTHON" "$VIEWS_BACKEND" "$@"\n')
        self.fake.chmod(0o700)
        self.env = {"HERDR_ENV": "1", "HERDR_REAL": str(self.fake), "VIEWS_PYTHON": sys.executable,
                    "VIEWS_BACKEND": str(ROOT / "tests/fixtures/views_herdr.py"), "VIEWS_FIXTURE": str(self.fixture),
                    "VIEWS_ROOT": str(ROOT), "VIEWS_STATE": str(self.state), "HERDR_WORKSPACE_ID": "wrong",
                    "HERDR_PANE_ID": "wrong:p1"}
        self.environment = patch.dict(os.environ, self.env)
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def setup_views(self, view="both"):
        return views.setup(self.state, ROOT, str(ROOT / "bin/herdr"), "w9", "w9:p1", str(self.root),
                           view=view, timeout=45 if os.name == "nt" else 15)

    def data(self):
        return json.loads(self.fixture.read_text())

    def save(self, data):
        self.fixture.write_text(json.dumps(data))

    def assert_layout(self):
        data = self.data()
        record = field.read_json(self.state / "views.json", {})
        usage = data["rects"][record["views"]["usage"]["pane_id"]]
        activity = data["rects"][record["views"]["field"]["pane_id"]]
        chat = data["rects"]["w9:p1"]
        self.assertEqual(usage["x"], activity["x"])
        self.assertEqual(usage["x"], chat["x"] + chat["width"])
        self.assertLess(activity["y"], usage["y"])
        self.assertGreater(activity["height"], usage["height"])
        self.assertAlmostEqual(activity["height"] / chat["height"], 2 / 3, delta=1 / chat["height"])
        self.assertEqual(chat["height"], usage["height"] + activity["height"])
        self.assertTrue(all(entry["tab_id"] == "w9:t1" for entry in record["views"].values()))
        self.assertEqual(data.get("focused_pane", "w9:p1"), "w9:p1")
        self.assertFalse(any(c[:2] == ["pane", "swap"] for c in data["calls"]))
        self.assertTrue(all("--no-focus" in c for c in data["calls"] if c[:2] == ["pane", "move"]))

    def test_closed_readout_restores_in_right_column(self):
        for kind in ("usage", "field"):
            self.assertEqual(self.setup_views()["errors"], [])
            entry = field.read_json(self.state / "views.json", {})["views"][kind]
            with patch.dict(os.environ, {"HERDR_HELPER_OK": "1"}):
                field.control(str(ROOT / "bin/herdr"), ["pane", "close", entry["pane_id"]], 2)
            self.assertEqual(self.setup_views()["errors"], [])
            self.assert_layout()

    def test_unowned_home_shell_prevents_duplicate_split_after_lost_response(self):
        original = field.control
        def uncertain(binary, args, timeout):
            result = original(binary, args, timeout)
            if args[:2] == ["pane", "split"]:
                raise RuntimeError("response lost")
            return result
        with patch.object(field, "control", side_effect=uncertain):
            self.assertTrue(self.setup_views("usage")["errors"])
        self.assertIn("unowned", self.setup_views()["errors"][0])
        self.assertEqual(sum(c[:2] == ["pane", "split"] for c in self.data()["calls"]), 1)
        self.assertFalse(any(c[:2] == ["pane", "run"] for c in self.data()["calls"]))

    def test_existing_pane_sizes_stay_unchanged_on_reopen(self):
        self.assertEqual(self.setup_views()["errors"], [])
        data = self.data()
        entries = field.read_json(self.state / "views.json", {})["views"]
        usage = data["rects"][entries["usage"]["pane_id"]]
        activity = data["rects"][entries["field"]["pane_id"]]
        activity["height"], usage["y"], usage["height"] = 18, 18, 22
        self.save(data)
        self.assertEqual(self.setup_views()["errors"], [])
        self.assertEqual(self.data()["rects"], data["rects"])

    def test_old_usage_above_field_layout_moves_without_restart(self):
        self.assertEqual(self.setup_views()["errors"], [])
        data = self.data()
        entries = field.read_json(self.state / "views.json", {})["views"]
        usage = data["rects"][entries["usage"]["pane_id"]]
        activity = data["rects"][entries["field"]["pane_id"]]
        usage.update(y=0, height=24)
        activity.update(y=24, height=16)
        self.save(data)
        processes = data["processes"]
        runs = sum(c[:2] == ["pane", "run"] for c in data["calls"])
        splits = sum(c[:2] == ["pane", "split"] for c in data["calls"])
        self.assertEqual(self.setup_views()["errors"], [])
        self.assert_layout()
        after = self.data()
        self.assertEqual(after["processes"], processes)
        self.assertEqual(sum(c[:2] == ["pane", "run"] for c in after["calls"]), runs)
        self.assertEqual(sum(c[:2] == ["pane", "split"] for c in after["calls"]), splits)
        self.assertEqual(sum(c[:2] == ["pane", "move"] for c in after["calls"]), 2)

    def test_new_and_saved_shells_wait_before_layout_repair_and_start(self):
        data = self.data()
        data["starting_reads"] = 2
        self.save(data)
        self.assertEqual(self.setup_views("usage")["errors"], [])
        self.assertEqual(self.setup_views()["errors"], [])
        self.assert_layout()
        data = self.data()
        pane = field.read_json(self.state / "views.json", {})["views"]["field"]["pane_id"]
        data["processes"][pane] = []
        data["starting"][pane] = 2
        self.save(data)
        self.assertEqual(self.setup_views("field")["errors"], [])
        self.assertEqual(self.data()["starting"][pane], 0)

    def test_explicit_long_setup_budget_allows_slow_control_process(self):
        data = self.data()
        data["delay_once"] = {"command": ["pane", "process-info"], "seconds": 2.1}
        self.save(data)
        result = views.setup(self.state, ROOT, str(ROOT / "bin/herdr"), "w9", "w9:p1",
                             str(self.root), timeout=45)
        self.assertEqual(result["errors"], [])
        self.assert_layout()

    def test_lost_layout_move_response_recovers_without_new_panes(self):
        for lost_stage in (True, False):
            self.assertEqual(self.setup_views("usage")["errors"], [])
            entry = field.read_json(self.state / "views.json", {})["views"]["usage"]
            data = self.data()
            data["processes"][entry["pane_id"]] = []
            self.save(data)
            original = field.control
            lost = []
            def uncertain(binary, args, timeout):
                result = original(binary, args, timeout)
                if args[:2] == ["pane", "move"] and ("--new-tab" in args) == lost_stage and not lost:
                    lost.append(True)
                    raise RuntimeError("response lost")
                return result
            # Recreate Field Status so repair must move usage through a temporary tab.
            old_field = field.read_json(self.state / "views.json", {}).get("views", {}).get("field")
            if old_field:
                with patch.dict(os.environ, {"HERDR_HELPER_OK": "1"}):
                    field.control(str(ROOT / "bin/herdr"), ["pane", "close", old_field["pane_id"]], 2)
            with patch.object(field, "control", side_effect=uncertain):
                self.assertTrue(self.setup_views()["errors"])
            self.assertTrue(lost)
            self.assertEqual(self.setup_views()["errors"], [])
            self.assert_layout()
            self.assertEqual(len(self.data()["panes"]), 3)
            self.assertEqual(len(self.data()["tabs"]), 1)

    def test_usage_first_then_field_uses_upper_right(self):
        self.assertEqual(self.setup_views("usage")["errors"], [])
        self.assertEqual(self.setup_views()["errors"], [])
        self.assert_layout()
        self.assertEqual(sum(c[:2] == ["pane", "split"] for c in self.data()["calls"]), 2)

    def test_exact_watchers_in_old_tabs_move_without_restart(self):
        data = self.data()
        for number, kind in enumerate(("field", "usage"), 2):
            tab, pane = f"w9:t{number}", f"w9:p{number}"
            data["tabs"][tab] = {"tab_id": tab, "workspace_id": "w9", "label": views.VIEWS[kind][0], "pane_count": 1}
            data["panes"][pane] = {"pane_id": pane, "tab_id": tab, "workspace_id": "w9"}
            data.setdefault("processes", {})[pane] = [{"pid": 200 + number, "argv": [sys.executable,
                str(ROOT / "bin" / views.VIEWS[kind][1]), "--state-dir", str(self.state), "watch"]}]
            field.write_json(runtime.private_dir(self.state) / f"{kind}-watcher.json",
                             {"pid": 200 + number, "code": views.code_stamp(ROOT)})
        self.save(data)
        self.assertEqual(self.setup_views()["errors"], [])
        self.assert_layout()
        data = self.data()
        self.assertEqual(len(data["tabs"]), 1)
        self.assertEqual(sum(c[:2] == ["pane", "move"] for c in data["calls"]), 2)
        self.assertFalse(any(c[:2] in (["pane", "run"], ["pane", "close"], ["pane", "split"]) for c in data["calls"]))

    def test_outdated_watcher_is_replaced_in_its_pane_after_update(self):
        self.assertEqual(self.setup_views()["errors"], [])
        entry = field.read_json(self.state / "views.json", {})["views"]["usage"]
        record = self.state / "usage-watcher.json"
        for older in ({"pid": 200, "code": "older release"}, None):
            with self.subTest(record=older):
                if older:
                    field.write_json(record, older)
                else:
                    record.unlink()  # Releases before watcher records wrote none.
                start = len(self.data()["calls"])
                self.assertEqual(self.setup_views("usage")["errors"], [])
                calls = self.data()["calls"][start:]
                runs = [c for c in calls if c[:2] == ["pane", "run"]]
                self.assertEqual(runs, [["pane", "run", entry["pane_id"], entry["command"]]])
                self.assertLess(calls.index(["pane", "send-keys", entry["pane_id"], "ctrl+c"]), calls.index(runs[0]))
                self.assertFalse(any(c[:2] in (["pane", "split"], ["pane", "close"]) for c in calls))
                self.assertEqual(field.read_json(record, {})["code"], views.code_stamp(ROOT))
        start = len(self.data()["calls"])
        self.assertEqual(self.setup_views()["errors"], [])
        self.assertFalse(any(c[:2] in (["pane", "send-keys"], ["pane", "run"]) for c in self.data()["calls"][start:]))
        self.assert_layout()

    def test_outdated_watcher_that_stops_slowly_is_replaced(self):
        self.assertEqual(self.setup_views()["errors"], [])
        entry = field.read_json(self.state / "views.json", {})["views"]["usage"]
        field.write_json(self.state / "usage-watcher.json", {"pid": 200, "code": "older release"})
        data = self.data()
        # Past the old 3s stop, and past the 7.5s slice of a 15s setup budget.
        data["interrupt_delay"] = 8
        self.save(data)
        start = len(self.data()["calls"])
        result = self.setup_views("usage")
        self.assertEqual(result["errors"], [])
        calls = self.data()["calls"][start:]
        runs = [c for c in calls if c[:2] == ["pane", "run"]]
        self.assertEqual(runs, [["pane", "run", entry["pane_id"], entry["command"]]])
        self.assertLess(calls.index(["pane", "send-keys", entry["pane_id"], "ctrl+c"]), calls.index(runs[0]))
        self.assertFalse(any(c[:2] in (["pane", "split"], ["pane", "close"]) for c in calls))

    def test_outdated_watcher_that_keeps_running_gets_no_input(self):
        self.assertEqual(self.setup_views()["errors"], [])
        pane = field.read_json(self.state / "views.json", {})["views"]["usage"]["pane_id"]
        field.write_json(self.state / "usage-watcher.json", {"pid": 200, "code": "older release"})
        data = self.data()
        data["ignores_interrupt"] = [pane]
        self.save(data)
        runs = sum(c[:2] == ["pane", "run"] for c in data["calls"])
        self.assertIn("did not stop", self.setup_views("usage")["errors"][0])
        self.assertEqual(sum(c[:2] == ["pane", "run"] for c in self.data()["calls"]), runs)

    def test_command_that_replaces_outdated_watcher_gets_no_interrupt(self):
        self.assertEqual(self.setup_views()["errors"], [])
        pane = field.read_json(self.state / "views.json", {})["views"]["usage"]["pane_id"]
        field.write_json(self.state / "usage-watcher.json", {"pid": 200, "code": "older release"})
        runs = sum(c[:2] == ["pane", "run"] for c in self.data()["calls"])
        original = field.control
        def takeover(binary, args, timeout):
            result = original(binary, args, timeout)
            if args == ["pane", "get", pane]:
                # The watcher exits and another command starts during the identity checks.
                data = self.data()
                data["processes"][pane] = [{"pid": 999, "argv": ["sleep", "300"]}]
                self.save(data)
            return result
        with patch.object(field, "control", side_effect=takeover):
            self.assertIn("identity changed", self.setup_views("usage")["errors"][0])
        calls = self.data()["calls"]
        self.assertFalse(any(c[:2] == ["pane", "send-keys"] for c in calls))
        self.assertEqual(sum(c[:2] == ["pane", "run"] for c in calls), runs)

    def test_outdated_watcher_with_a_short_lived_child_is_still_replaced(self):
        self.assertEqual(self.setup_views()["errors"], [])
        entry = field.read_json(self.state / "views.json", {})["views"]["usage"]
        field.write_json(self.state / "usage-watcher.json", {"pid": 200, "code": "older release"})
        original = field.control
        added = []
        def scan_child(binary, args, timeout):
            result = original(binary, args, timeout)
            if args == ["pane", "get", entry["pane_id"]] and not added:
                # The watcher's own Herdr scan appears beside it in the foreground.
                added.append(True)
                data = self.data()
                data["processes"][entry["pane_id"]].append(
                    {"pid": 999, "argv": ["herdr", "pane", "process-info", "--pane", "other"]})
                self.save(data)
            return result
        start = len(self.data()["calls"])
        with patch.object(field, "control", side_effect=scan_child):
            self.assertEqual(self.setup_views("usage")["errors"], [])
        calls = self.data()["calls"][start:]
        self.assertIn(["pane", "send-keys", entry["pane_id"], "ctrl+c"], calls)
        self.assertEqual([c for c in calls if c[:2] == ["pane", "run"]],
                         [["pane", "run", entry["pane_id"], entry["command"]]])

    def test_setup_splits_home_once_and_real_wrapper_stays_gated(self):
        result = self.setup_views()
        self.assertEqual(result["errors"], [])
        self.assertEqual(self.setup_views()["errors"], [])
        calls = self.data()["calls"]
        self.assertEqual(sum(c[:2] == ["pane", "split"] for c in calls), 2)
        self.assertEqual(len(self.data()["tabs"]), 1)
        self.assert_layout()
        self.assertEqual(sum(c[:2] == ["pane", "run"] for c in calls), 2)
        self.assertTrue(all("--no-focus" in c for c in calls if c[:2] == ["pane", "split"]))
        self.assertFalse(any(c[:2] in (["tab", "create"], ["pane", "close"]) for c in calls))
        env = dict(os.environ, HERDR_HELPER_OK="")
        denied = subprocess.run(field.herdr_command(str(ROOT / "bin/herdr"), ["tab", "create"]), env=env, capture_output=True, text=True)
        self.assertEqual(denied.returncode, 2)

    def test_owned_stopped_view_restarts_but_occupied_view_gets_no_input(self):
        self.setup_views()
        data = self.data()
        pid = field.read_json(self.state / "views.json", {})["views"]["field"]["pane_id"]
        data["processes"][pid] = []
        self.save(data)
        self.assertEqual(self.setup_views("field")["errors"], [])
        data = self.data()
        data["processes"][pid] = [{"pid": 3, "argv": ["editor"]}]
        runs = sum(c[:2] == ["pane", "run"] for c in data["calls"])
        self.save(data)
        self.assertIn("occupied", self.setup_views("field")["errors"][0])
        self.assertEqual(sum(c[:2] == ["pane", "run"] for c in self.data()["calls"]), runs)

    def test_unowned_label_and_old_split_do_not_receive_input(self):
        data = self.data()
        data["tabs"]["w9:t2"] = {"tab_id": "w9:t2", "workspace_id": "w9", "label": "Field Status", "pane_count": 1}
        data["panes"]["w9:p2"] = {"tab_id": "w9:t2", "workspace_id": "w9", "pane_id": "w9:p2"}
        self.save(data)
        field.write_json(self.state / "field-status-pane.json", {"home_pane_id": "w9:p1", "pane_id": "w9:p2"})
        self.assertIn("conflict", self.setup_views("field")["errors"][0])
        self.assertFalse(any(c[:2] == ["pane", "run"] for c in self.data()["calls"]))

    def test_running_exact_watcher_can_recover_ownership(self):
        self.setup_views()
        (self.state / "views.json").unlink()
        self.assertEqual(self.setup_views()["errors"], [])
        self.assertEqual(sum(c[:2] == ["pane", "split"] for c in self.data()["calls"]), 2)
        self.assert_layout()

    def test_uncertain_submission_rechecks_running_process_before_retry(self):
        original = field.control
        def uncertain(binary, args, timeout):
            value = original(binary, args, timeout)
            if args[:2] == ["pane", "run"]:
                raise RuntimeError("response lost")
            return value
        with patch.object(field, "control", side_effect=uncertain):
            self.assertTrue(self.setup_views("field")["errors"])
        self.assertEqual(self.setup_views("field")["errors"], [])
        self.assertEqual(sum(c[:2] == ["pane", "run"] for c in self.data()["calls"]), 1)

    def test_setup_lock_and_invalid_home_prevent_mutations(self):
        lock = runtime.FileLock(self.state / "view-setup.lock")
        self.assertTrue(lock.acquire())
        try:
            result = views.setup(self.state, ROOT, str(ROOT / "bin/herdr"), "w9", "w9:p1", str(self.root), timeout=1.5)
            self.assertTrue(result["busy"])
        finally:
            lock.close()
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            views.setup(self.state, ROOT, str(ROOT / "bin/herdr"), "wrong", "w9:p1", str(self.root))
        self.assertFalse(any(c[:2] == ["tab", "create"] for c in self.data()["calls"]))

    def test_busy_setup_reads_completed_owner_record(self):
        self.assertEqual(self.setup_views()["errors"], [])
        lock = runtime.FileLock(self.state / "view-setup.lock")
        self.assertTrue(lock.acquire())
        try:
            result = views.setup(self.state, ROOT, str(ROOT / "bin/herdr"), "w9", "w9:p1", str(self.root), timeout=1.5)
            self.assertEqual(result["errors"], [])
            self.assertTrue(result["setup_complete"])
        finally:
            lock.close()

    def test_windows_commands_quote_native_paths(self):
        command = views.watcher_command(Path("C:/Program Files/O'Brien"), Path("C:/Users/O'Brien/state"), "usage", "powershell")
        self.assertTrue(command.startswith("& '"))
        self.assertIn("O''Brien", command)
        self.assertIn("bin\\plan_usage.py", command)
        self.assertNotIn("sh ", command)

    def test_open_fresh_and_both_reuse_paths_restore_readouts(self):
        sh = shutil.which("sh")
        env = dict(os.environ, HERDR_PLUGIN_ROOT=str(ROOT), HERDR_PLUGIN_STATE_DIR=str(self.state.parent), HERDR_PLUGIN_CONFIG_DIR="")
        data = self.data()
        data.update(workspace=False, tabs={}, panes={})
        self.save(data)
        for mode in ("fresh", "remembered", "lost-record"):
            if mode != "fresh":
                data = self.data()
                data["tabs"] = {k: v for k, v in data["tabs"].items() if k == "w9:t1"}
                data["panes"] = {k: v for k, v in data["panes"].items() if k == "w9:p1"}
                data["processes"] = {}
                data["rects"] = {}
                data["tabs"]["w9:t1"]["pane_count"] = 1
                self.save(data)
            if mode == "lost-record":
                (self.state.parent / "pane.id").unlink()
            completed = subprocess.run([sh, str(ROOT / "open.sh")], env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            record = field.read_json(self.state / "views.json", {})
            self.assertEqual(record.get("errors"), [], (mode, completed.stderr))
            self.assertEqual(set(record["views"]), {"field", "usage"})
            self.assertEqual(len(self.data()["tabs"]), 1)
            self.assert_layout()

    def test_direct_launch_opens_readouts_before_chat(self):
        # Let launch.sh prepend $HOME/bin above Homebrew. It skips directories already on PATH.
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        agent = fake_bin / "codex"
        agent.write_bytes(b'#!/bin/sh\nprintf "fixture chat started\\n"\n')
        agent.chmod(0o700)
        conf = self.root / "config"
        conf.mkdir()
        # Shell fixtures need LF endings on Windows as well as Unix.
        (conf / "helper.conf").write_bytes(b'HELPER_AGENT=codex\nHELPER_MODEL=\nHELPER_PERMISSION=smart\n')
        env = dict(os.environ, HERDR_PLUGIN_ROOT=str(ROOT), HERDR_PLUGIN_STATE_DIR=str(self.state.parent),
                   HERDR_PLUGIN_CONFIG_DIR=str(conf), HERDR_WORKSPACE_ID="w9", HERDR_PANE_ID="w9:p1",
                   HERDR_BIN_PATH=str(self.fake), HOME=str(self.root), USERPROFILE=str(self.root))
        for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GROK_HOME", "PI_CODING_AGENT_DIR"):
            env.pop(key, None)
        completed = subprocess.run([shutil.which("sh"), str(ROOT / "launch.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("fixture chat started", completed.stdout)
        self.assertEqual(field.read_json(self.state / "views.json", {}).get("errors"), [], completed.stderr)
        self.assertEqual(len(self.data()["tabs"]), 1)
        self.assert_layout()


if __name__ == "__main__":
    unittest.main()
