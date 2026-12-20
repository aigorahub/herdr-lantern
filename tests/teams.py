"""Team transport contract tests. All actors and messages use private fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin" / "team_mailbox.py"


class Mailbox(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="lantern-team-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "state"
        self.counter = 0

    def invoke(self, *args, ok=True, state=True):
        command = [sys.executable, str(CLI)]
        if state:
            command += ["--state-dir", str(self.state)]
        result = subprocess.run(command + list(map(str, args)), stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=15)
        try:
            value = json.loads(result.stdout)
        except ValueError:
            self.fail(f"CLI did not return JSON: {result.stdout!r}; {result.stderr!r}")
        if ok:
            self.assertEqual(result.returncode, 0, value)
        else:
            self.assertNotEqual(result.returncode, 0, value)
            self.assertTrue(value.get("error"), value)
        return value

    def fixture(self, data):
        self.counter += 1
        path = self.root / f"input-{self.counter}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def actor(self, name, role="helper", run="run-a", tasks=None, peers=None, **identity):
        data = {"actor_id": name, "run_id": run, "role": role,
                "server_id": "server-a", "pane_id": f"pane-{name}",
                "session_id": f"session-{name}", "kind": "codex",
                "model": "gpt-6-astra", "generation": "1",
                "task_ids": tasks or ["task-a"], "peers": peers or []}
        data.update(identity)
        credential = self.state / f"credential-{name}.json"
        result = self.invoke("register", "--input", self.fixture(data), "--output", credential)
        token = json.loads(credential.read_text())["token"]
        self.assertTrue(token)
        self.assertNotIn(token, json.dumps(result))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(credential.stat().st_mode), 0o600)
        return credential

    def pair(self):
        return (self.actor("driver", "driver", peers=["helper"]),
                self.actor("helper", peers=["driver"]))

    def message(self, message_id="message-a", recipient="helper", kind="question", **fields):
        return {"schema_version": 1, "message_id": message_id, "run_id": "run-a",
                "task_id": "task-a", "recipient": recipient, "kind": kind,
                "body": {"text": "Read the relevant tests."}, **fields}

    def post(self, credential, message=None, ok=True):
        return self.invoke("post", "--actor", credential,
                           "--input", self.fixture(message or self.message()), ok=ok)

    def receive(self, credential):
        return self.invoke("receive", "--actor", credential, "--limit", "20")

    def review_fixture(self):
        self.driver = self.actor("driver", "driver", peers=["manager"])
        self.manager = self.actor("manager", "lantern", peers=["driver", "reader"])
        self.reader = self.actor("reader", "reviewer", peers=["manager"])
        self.a, self.b, self.c = "a" * 40, "a" * 7 + "b" * 33, "c" * 40
        self.target = {
            "provider": "github",
            "platform_host": "git.example",
            "number": 7,
            "platform_repo_id": 22,
            "platform_external_id": "PR_7",
        }
        self.assignment = {
            "run_id": "run-a",
            "task_id": "task-a",
            "recipient": "manager",
            "project_uid": "project",
            "issue_uid": "issue",
            "hub_id": "hub",
            "server_id": "server-a",
            "generation": "1",
            "driver_id": "driver",
            "reviewers": {"reader": "R"},
            "target": self.target,
            "cache_current": True,
            "requests": [
                {
                    "id": f"q{i}",
                    "reviewer": "reader",
                    "head_sha": head,
                    "round": i,
                    "scope": "full" if i < 3 else "delta",
                }
                for i, head in enumerate((self.a, self.b, self.b), 1)
            ],
        }
        self.thread = {"id": "1", "diff_head_sha": self.a, "resolved": False, "revision": "current"}
        self.snapshot = {
            "item": {
                "type": "pr",
                "name": "renamed",
                "provider": "github",
                "number": 7,
                "platform_host": "git.example",
                "platform_repo_id": 22,
            },
            "platform_external_id": "PR_7",
            "cache": {"detail_loaded": True, "detail_fetched_at": "2026-12-19T01:02:03Z"},
            "review_evidence": {"read_supported": True, "incomplete": False, "threads": [self.thread]},
        }
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        (self.checkout / "tracked").write_text("unchanged")
        (self.root / "sitecustomize.py").write_text("""
import os, sys

def observe(name, args):
    if name in ('subprocess.Popen', 'os.system', 'socket.connect', 'socket.sendto',
                'os.remove', 'os.rename', 'os.mkdir') or (
            name == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)):
        print(name, file=sys.stderr)

sys.addaudithook(observe)
print("observing", file=sys.stderr)
""")

    def report(self, message_id, request, verdict=None, *, actor=None, complete=True, link=False):
        finding = {"id": "F", "verdict": verdict, "priority": "P3", "text": "body-marker"}
        if link:
            finding["thread_id"] = "1"
        body = {
            "target": self.target,
            "head_sha": self.assignment["requests"][request - 1]["head_sha"],
            "complete": complete,
            "findings": [finding] if verdict else [],
        }
        self.post(
            actor or self.reader,
            self.message(message_id, "manager", "review_result", correlation_id=f"q{request}", body=body),
        )
        return self.receive(self.manager)["messages"][0]

    def project(self, head, messages=(), prior=None, *, ok=True):
        snapshot = dict(
            self.snapshot,
            pull_status={
                "head_sha": head,
                "ci_status": "failure",
                "review_decision": "APPROVED",
                "roborev": "aaaaaaa PASS",
            },
        )
        data = {
            "snapshot": snapshot,
            "assignment": dict(self.assignment, head_sha=head),
            "records": prior["records"] if prior else [],
            "messages": messages,
        }
        if prior:
            data["assignment"]["bindings"] = prior["bindings"]
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin/review_status.py")],
            cwd=self.checkout,
            check=False,
            env=dict(os.environ, PYTHONPATH=str(self.root)),
            capture_output=True,
            input=json.dumps(data),
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0 if ok else 2, result.stderr + result.stdout)
        self.assertEqual(result.stderr.splitlines(), ["observing"])
        self.assertEqual({p.name: p.read_text() for p in self.checkout.iterdir()}, {"tracked": "unchanged"})
        for marker in ["body-marker", "session-reader", "server-a", *(m["receipt"] for m in messages)]:
            self.assertNotIn(marker, result.stdout)
        return json.loads(result.stdout)

    def test_review_status_after_push(self):
        self.review_fixture()
        first = self.report("first", 1, "open", link=True)
        at_a = self.project(self.a, [first])
        self.assertEqual(at_a["unresolved"], ["F"])
        self.thread.update(revision="stale", resolved=True)
        self.post(
            self.driver,
            self.message(
                "progress",
                "manager",
                "progress",
                body={"target": self.target, "head_sha": self.b, "claimed_fixes": ["F"]},
            ),
        )
        claim = self.project(self.b, self.receive(self.manager)["messages"], at_a)
        self.assertEqual(claim["needs_review"], ["F"])
        self.assertEqual(claim["fixed"], [])
        self.thread.update(resolved=False)
        fix = self.report("fix", 2, "fixed")
        confirmed = self.project(self.b, [fix, fix], claim)
        self.assertEqual(confirmed["fixed"], ["F"])
        self.assertEqual(confirmed["open_threads"], [self.thread])
        self.assertEqual(len(confirmed["records"]), 3)
        self.assertEqual(self.project(self.b, prior=confirmed), confirmed)
        late = self.project(self.b, [dict(first, message_id="late")], confirmed)
        self.assertEqual(late["fixed"], ["F"])
        reopened = self.project(self.b, [self.report("again", 3, "open")], confirmed)
        self.assertEqual(reopened["unresolved"], ["F"])
        at_c = self.project(self.c, prior=confirmed)
        self.assertEqual(at_c["fixed"], [])
        self.assertEqual(at_c["needs_review"], ["F"])
        self.assertEqual(at_c["review"], "needed")
        self.thread.update(diff_head_sha=self.c, revision="current")
        self.assertEqual(self.project(self.c, prior=confirmed)["unknown"], ["F"])
        self.snapshot["review_evidence"]["threads"] = []
        self.assertEqual(self.project(self.b, prior=confirmed)["unknown"], ["F"])

    def test_review_status_wrong_scope(self):
        self.review_fixture()
        self.thread.update(revision="stale")
        fix = self.report("fix", 2, "fixed")
        for change in (
            {"task_id": "other"},
            {"correlation_id": "q1"},
            {"recipient": "other"},
            {"sender": dict(fix["sender"], role="helper")},
            {"sender": dict(fix["sender"], generation="2")},
            {"sender": dict(fix["sender"], actor_id="stranger")},
        ):
            result = self.project(self.b, [dict(fix, **change)])
            self.assertEqual(result["fixed"], [])
            self.assertTrue(result["problems"])
        for key, value in (
            ("platform_host", "other.example"),
            ("platform_external_id", "PR_8"),
            ("platform_repo_id", 8),
            ("number", 8),
        ):
            other = dict(fix["body"], target=dict(self.target, **{key: value}))
            self.assertEqual(self.project(self.b, [dict(fix, body=other)])["fixed"], [])
        opened = self.report("conflict", 2, "open")
        for opposite in [opened, dict(opened, message_id="fix")]:
            self.assertEqual(self.project(self.b, [fix, opposite])["unknown"], ["F"])
        confirmed = self.project(self.b, [fix])
        self.assertEqual(self.project("", prior=confirmed)["unknown"], ["F"])
        self.assignment["cache_current"] = False
        self.assertEqual(self.project(self.b, prior=confirmed)["unknown"], ["F"])
        self.assignment["cache_current"] = True
        external = self.snapshot.pop("platform_external_id")
        self.assertEqual(self.project(self.b, prior=confirmed)["unknown"], ["F"])
        self.snapshot["platform_external_id"] = external
        uid = self.assignment.pop("issue_uid")
        self.assertEqual(self.project(self.b, prior=confirmed)["unknown"], ["F"])
        self.assignment["issue_uid"] = "recycled"
        self.assertEqual(self.project(self.b, prior=confirmed)["unknown"], ["F"])
        self.assignment["issue_uid"] = uid
        self.assignment["hub_id"] = "another-hub"
        self.assertEqual(self.project(self.b, prior=confirmed)["unknown"], ["F"])
        self.assignment["hub_id"] = "hub"
        missing = dict(confirmed, bindings={})
        self.assertEqual(self.project(self.b, prior=missing)["unknown"], ["F"])
        confirmed["records"][0]["findings"][0]["id"] = "other"
        self.assertEqual(self.project(self.b, prior=confirmed)["fixed"], [])
        malformed = dict(fix, body=dict(fix["body"], complete="body-marker"))
        self.assertEqual(self.project(self.b, [malformed], ok=False)["error"], "invalid_complete")

    def test_review_status_bound_replay_after_lost_record(self):
        self.review_fixture()
        first = self.report("first", 1, "open")
        prior = self.project(self.a, [first])
        prior["records"] = []
        reused = dict(self.report("changed", 1, "fixed"), message_id="first")
        result = self.project(self.a, [reused], prior)
        self.assertEqual(result["unknown"], ["F"])
        self.assertEqual(result["records"], [])
        self.assertEqual(self.project(self.a, [first], prior)["unresolved"], ["F"])

    def test_review_status_bitbucket_cloud_identity(self):
        self.review_fixture()
        uuid = "11111111-2222-3333-4444-555555555555"
        self.target.update(
            provider="bitbucket",
            platform_host="bitbucket.org",
            bitbucket_repository_uuid=uuid,
            platform_repo_id=0,
        )
        item = self.snapshot["item"]
        item.update(self.target, bitbucket_repository_uuid="{" + uuid + "}")
        self.target["platform_external_id"] = self.snapshot["platform_external_id"] = "7"
        fix = self.report("fix", 1, "fixed")
        issue = dict(self.target, type="issue")
        issue_result = dict(fix, body=dict(fix["body"], target=issue))
        for assignment, message in ((issue, fix), (self.target, issue_result), (issue, issue_result)):
            with self.subTest(assignment=assignment, message_target=message["body"]["target"]):
                self.assignment["target"] = assignment
                result = self.project(self.a, [message])
                self.assertEqual(result["review"], "unknown")
                self.assertEqual(result["records"], [])
        self.assignment["target"] = dict(self.target, type="pr")
        confirmed = self.project(self.a, [fix])
        self.assertEqual(confirmed["fixed"], ["F"])
        item["platform_repo_id"] = 1
        self.assertEqual(self.project(self.a, prior=confirmed)["unknown"], ["F"])
        item.update(platform_repo_id=0, bitbucket_repository_uuid="11111111-2222-3333-4444-555555555556")
        self.assertEqual(self.project(self.a, prior=confirmed)["unknown"], ["F"])

    def test_review_status_opaque_external_id(self):
        self.review_fixture()
        for provider, external in (("github", "MDExOlB1bGxSZXF1ZXN0MTI="), ("bitbucket", "bb:PR/0042")):
            with self.subTest(provider=provider):
                self.target["provider"] = self.snapshot["item"]["provider"] = provider
                self.target["platform_external_id"] = self.snapshot["platform_external_id"] = external
                confirmed = self.project(self.a, [self.report(provider, 1, "fixed")])
                self.assertEqual(confirmed["fixed"], ["F"])
                self.assertEqual(confirmed["records"][0]["target"]["platform_external_id"], external)
                self.assertEqual(self.project(self.a, prior=confirmed), confirmed)
        for index, invalid in enumerate(("../private", "id\ntext", "é" * 129, "https://host/page")):
            self.target["platform_external_id"] = self.snapshot["platform_external_id"] = invalid
            report = self.report(f"bad-{index}", 1, "fixed")
            self.assertEqual(self.project(self.a, [report])["records"], [])

    def test_review_status_requires_all_assigned_reviewers(self):
        self.review_fixture()
        self.thread.update(revision="stale")
        empty = self.project(self.b, [self.report("empty", 2)])
        self.assertEqual(self.project(self.b, prior=empty)["review"], "observed")
        self.assertEqual(self.project(self.b, [self.report("delta", 3)])["review"], "needed")
        self.assignment["requests"].append(
            {"id": "other", "round": 3, "head_sha": self.b, "reviewer": "unverified", "scope": "full"}
        )
        self.assertEqual(self.project(self.b, prior=empty)["review"], "unknown")
        self.assignment["requests"].pop()
        self.snapshot["review_evidence"]["read_supported"] = False
        self.assertEqual(self.project(self.b, prior=empty)["review"], "unknown")
        self.snapshot["review_evidence"]["read_supported"] = True
        other = self.actor("second", "reviewer", peers=["manager"])
        self.assignment["reviewers"]["second"] = "S"
        self.assignment["requests"].append(
            {"id": "q4", "round": 3, "head_sha": self.b, "reviewer": "second", "scope": "full"}
        )
        one = self.project(self.b, [self.report("fixed", 2, "fixed")])
        self.assertEqual(one["needs_review"], ["F"])
        self.assertEqual(one["review"], "needed")
        partial = self.report("partial", 4, "fixed", actor=other, complete=False)
        self.assertEqual(self.project(self.b, [partial], one)["fixed"], [])
        two = self.project(self.b, [self.report("second", 4, "fixed", actor=other)], one)
        self.assertEqual(two["fixed"], ["F"])
        self.assertEqual(two["review"], "observed")

    @unittest.skipUnless(os.name == "nt", "Windows native callback path contract")
    def test_windows_callback_paths_round_trip_through_shell(self):
        # Exercise the same conversion used by launch.sh before persisting JSON.
        # PATH can name the WSL bash stub when tests start from PowerShell.
        git = Path(shutil.which("git")).resolve()
        shells = [parent / "bin" / "bash.exe" for parent in git.parents]
        bash = next((path for path in shells if path.is_file()), None)
        self.assertIsNotNone(bash, "Git for Windows bash is required")
        for target in (CLI, self.state):
            posix = subprocess.run([str(bash), "-lc", 'cygpath -u "$1"', "path", str(target)],
                                   capture_output=True, text=True, check=True).stdout.strip()
            native = subprocess.run([str(bash), "-lc", '. "$1"; helper_native_path "$2"',
                                     "path", str(ROOT / "lib.sh"), posix],
                                    capture_output=True, text=True, check=True).stdout.strip()
            persisted = json.loads(json.dumps({"path": native}))["path"]
            self.assertTrue(Path(persisted).is_absolute())
            self.assertEqual(Path(persisted).resolve(), target.resolve())
            if target == CLI:
                result = subprocess.run([sys.executable, persisted, "capabilities"],
                                        capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(result.stdout)["protocol"], 1)

    def test_capabilities_do_not_need_state(self):
        value = self.invoke("capabilities", state=False)
        self.assertEqual(value["protocol"], 1)
        self.assertEqual(value["delivery"], "checkpoint")
        self.assertIs(value["automatic_wake"], False)
        self.assertFalse(self.state.exists())

    def test_registration_cannot_replace_identity_or_credential(self):
        credential = self.actor("helper")
        original = credential.read_bytes()
        data = {}
        data.update(actor_id="helper", run_id="run-a", role="helper",
                    server_id="server-a", pane_id="different-pane",
                    session_id="different-session", kind="codex", model="gpt-6-astra",
                    generation="2", task_ids=["task-a"], peers=[])
        self.invoke("register", "--input", self.fixture(data), "--output", credential, ok=False)
        self.assertEqual(credential.read_bytes(), original)

    def test_post_receive_ack_migrates_a_legacy_store_without_losing_messages(self):
        driver, helper = self.pair()
        self.post(driver)
        self.assertEqual(self.receive(driver)["messages"], [])
        messages = self.receive(helper)["messages"]
        self.assertEqual(len(messages), 1)
        message = messages[0]
        self.assertEqual(message["message_id"], "message-a")
        self.assertEqual(message["sender"]["actor_id"], "driver")
        self.assertEqual(message["sender"]["session_id"], "session-driver")
        self.assertNotIn("token", message["sender"])
        self.assertEqual(message["status"], "claimed")
        self.assertRegex(message["receipt"], r"\A[0-9a-f]{48}\Z")
        self.post(driver, self.message("message-c"))
        consumed = self.receive(helper)["messages"][0]
        self.invoke("ack", "--actor", helper, "--message-id", "message-c", "--receipt", consumed["receipt"])
        self.post(driver, self.message("message-b"))
        with closing(sqlite3.connect(self.state / "mailbox.sqlite3")) as db, db:
            db.execute("DROP INDEX IF EXISTS inbox_recipient_status")
            db.execute("UPDATE messages SET created_at=1234.125")
            db.execute("CREATE INDEX IF NOT EXISTS inbox ON messages(recipient,status,created_at)")
            before = db.execute("SELECT message_id,payload,receipt,status,created_at FROM messages ORDER BY message_id").fetchall()
        self.invoke("inspect", "--actor", helper, "--message-id", "message-a")
        with closing(sqlite3.connect(self.state / "mailbox.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT message_id,payload,receipt,status,created_at FROM messages ORDER BY message_id").fetchall(), before)
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='index' AND name='inbox'").fetchall(), [])
            self.assertEqual([row[2] for row in db.execute("PRAGMA index_info(inbox_recipient_status)")], ["recipient", "status"])
        queued = self.receive(helper)["messages"]
        self.assertEqual([item["message_id"] for item in queued], ["message-b"])
        self.invoke("ack", "--actor", helper, "--message-id", "message-b", "--receipt", queued[0]["receipt"])
        self.invoke("ack", "--actor", helper, "--message-id", "message-a",
                    "--receipt", message["receipt"])
        self.assertEqual(self.receive(helper)["messages"], [])

    def test_duplicate_is_safe_but_changed_content_fails(self):
        driver, helper = self.pair()
        self.post(driver)
        self.post(driver)
        self.post(driver, self.message(body={"text": "Different work"}), ok=False)
        self.assertEqual(len(self.receive(helper)["messages"]), 1)

    def test_exact_registration_retry_keeps_the_same_credential(self):
        credential = self.actor("helper")
        original = credential.read_bytes()
        actor = json.loads(original)["actor"]
        result = self.invoke("register", "--input", self.fixture(actor), "--output", credential)
        self.assertIs(result["duplicate"], True)
        self.assertEqual(credential.read_bytes(), original)
        self.assertNotIn(json.loads(original)["token"], json.dumps(result))
        self.assertEqual(self.receive(credential)["messages"], [])

    def registration_crash(self, point, credential_name="crash-credential.json"):
        actor = {"actor_id": "crash-actor", "run_id": "run-a", "role": "helper",
                 "server_id": "server-a", "pane_id": "pane-crash", "session_id": "session-crash",
                 "kind": "codex", "model": "gpt-6-astra", "generation": "1",
                 "task_ids": ["task-a"], "peers": []}
        source = self.fixture(actor)
        credential = self.state / credential_name
        script = '''
import json, os, sys
sys.path.insert(0, sys.argv[1])
import team_mailbox
box = team_mailbox.Mailbox(sys.argv[2])
if sys.argv[5] == "commit":
    class CrashBeforeCommit:
        def __init__(self, db):
            self.db = db
        def execute(self, sql, *args):
            if sql == "COMMIT":
                os._exit(91)
            return self.db.execute(sql, *args)
    box.db = CrashBeforeCommit(box.db)
else:
    original_link = os.link
    def crash_after_link(*args, **kwargs):
        original_link(*args, **kwargs)
        os._exit(92)
    os.link = crash_after_link
box.register(team_mailbox.read_json(sys.argv[3]), sys.argv[4])
'''
        result = subprocess.run([sys.executable, "-c", script, str(ROOT / "bin"),
                                 str(self.state), str(source), str(credential), point],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 91 if point == "commit" else 92, result.stderr)
        self.assertEqual(result.stdout, "")
        original = credential.read_bytes()
        with closing(sqlite3.connect(self.state / "mailbox.sqlite3")) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM actors").fetchone()[0], 0)
        if point == "link":
            self.assertTrue(list(self.state.glob(".credential-*")))
        self.invoke("register", "--input", source, "--output", credential)
        self.assertEqual(credential.read_bytes(), original)
        self.assertEqual([p for p in self.state.glob(".credential-*") if p != credential], [])
        self.assertEqual(credential.stat().st_nlink, 1)
        self.assertEqual(self.receive(credential)["messages"], [])

    def test_registration_recovers_after_process_dies_before_database_commit(self):
        self.registration_crash("commit")

    def test_registration_recovers_after_process_dies_with_temporary_hardlink(self):
        self.registration_crash("link")

    def test_registration_recovery_keeps_output_with_temporary_name_prefix(self):
        self.registration_crash("link", ".credential-driver.json")

    def test_receive_caps_claimed_bytes_and_leaves_extra_messages_queued(self):
        driver, helper = self.pair()
        for index in range(20):
            self.post(driver, self.message(message_id=f"large-{index}", body={"text": "界" * 8000}))
        budget = self.invoke("capabilities", state=False)["max_claimed_bytes"]
        self.assertEqual(budget, 512 * 1024)
        first = self.receive(helper)["messages"]
        self.assertGreater(len(first), 0)
        self.assertLess(len(first), 20)
        encoded_size = sum(len(json.dumps(message, ensure_ascii=True, sort_keys=True,
                                         separators=(",", ":"))) + 1 for message in first)
        self.assertLessEqual(encoded_size, budget)
        with closing(sqlite3.connect(self.state / "mailbox.sqlite3")) as db, db:
            queued = db.execute("SELECT count(*) FROM messages WHERE status='queued'").fetchone()[0]
        self.assertEqual(queued, 20 - len(first))
        second = self.receive(helper)["messages"]
        self.assertEqual(len(first) + len(second), 20)
        self.assertEqual(len({m["message_id"] for m in first + second}), 20)

    def test_unicode_message_survives_cp1252_stdout(self):
        driver, helper = self.pair()
        body = {"text": "日本語 Ελληνικά 😀"}
        self.post(driver, self.message(body=body))
        environment = dict(os.environ, PYTHONIOENCODING="cp1252")
        result = subprocess.run([sys.executable, str(CLI), "--state-dir", str(self.state),
                                 "receive", "--actor", str(helper)], env=environment,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = result.stdout.decode("ascii")
        self.assertEqual(json.loads(text)["messages"][0]["body"], body)

    def test_run_task_and_peer_scopes(self):
        driver = self.actor("driver", "driver", peers=["helper", "other-run", "other-task"])
        helper = self.actor("helper", peers=["driver"])
        stranger = self.actor("stranger", peers=["driver"])
        self.actor("other-run", run="run-b")
        self.actor("other-task", tasks=["task-b"])
        for message in (self.message(run_id="run-b"), self.message(task_id="task-b"),
                        self.message(recipient="stranger"), self.message(recipient="other-run"),
                        self.message(recipient="other-task"), self.message(recipient="missing")):
            with self.subTest(message=message):
                self.post(driver, message, ok=False)
        self.post(stranger, self.message(recipient="helper"), ok=False)
        self.assertEqual(self.receive(helper)["messages"], [])

    def test_helper_cannot_assign_or_cancel(self):
        driver, helper = self.pair()
        for kind in ("assignment", "cancellation"):
            self.post(helper, self.message(recipient="driver", kind=kind), ok=False)
        self.post(driver, self.message(kind="assignment"))
        self.assertEqual(len(self.receive(helper)["messages"]), 1)

    def test_lantern_assignments_target_drivers_only(self):
        lantern = self.actor("lantern", "lantern", peers=["helper", "driver"])
        self.actor("helper")
        driver = self.actor("driver", "driver")
        self.post(lantern, self.message(kind="assignment"), ok=False)
        self.post(lantern, self.message(kind="assignment", recipient="driver"))
        self.assertEqual(len(self.receive(driver)["messages"]), 1)

    def test_receive_ack_and_reconcile_require_recipient_credentials(self):
        driver, helper = self.pair()
        self.post(driver)
        message = self.receive(helper)["messages"][0]
        self.invoke("ack", "--actor", driver, "--message-id", "message-a",
                    "--receipt", message["receipt"], ok=False)
        self.invoke("ack", "--actor", helper, "--message-id", "message-a",
                    "--receipt", "incorrect", ok=False)
        self.invoke("reconcile", "--actor", driver, "--message-id", "message-a",
                    "--outcome", "consumed", ok=False)
        forged = json.loads(helper.read_text())
        forged["token"] = "incorrect"
        self.invoke("receive", "--actor", self.fixture(forged), ok=False)
        self.assertEqual(self.receive(helper)["messages"], [])

    def test_credential_identity_drift_is_rejected(self):
        _, helper = self.pair()
        original = json.loads(helper.read_text())
        # Credentials bind the full registered identity, not only the actor ID.
        identity = original.get("actor", original.get("identity", original))
        identity["session_id"] = "replaced-session"
        self.invoke("receive", "--actor", self.fixture(original), ok=False)

    def test_retry_after_consumption_and_retirement_returns_recorded_outcome(self):
        driver, helper = self.pair()
        self.post(driver)
        receipt = self.receive(helper)["messages"][0]["receipt"]
        self.invoke("ack", "--actor", helper, "--message-id", "message-a", "--receipt", receipt)
        self.invoke("retire", "--actor", helper)
        retry = self.post(driver)
        self.assertTrue(retry["duplicate"])
        self.assertEqual(retry["status"], "consumed")
        self.post(driver, self.message(kind="blocked"), ok=False)
        self.post(driver, self.message(message_id="new"), ok=False)

    def test_retiring_sender_does_not_revive_expired_mail(self):
        driver, helper = self.pair()
        self.post(driver)
        with closing(sqlite3.connect(self.state / "mailbox.sqlite3")) as db, db:
            db.execute("UPDATE messages SET expires_at=0")
        self.invoke("retire", "--actor", driver)
        self.assertEqual(self.receive(helper)["unresolved"], [])
        view = self.invoke("inspect", "--actor", helper, "--message-id", "message-a")
        self.assertEqual(view["status"], "expired")

    def test_retirement_prevents_new_delivery_and_reuse(self):
        driver, helper = self.pair()
        self.post(driver)
        self.invoke("retire", "--actor", helper)
        self.invoke("receive", "--actor", helper, ok=False)
        self.post(driver, self.message(message_id="after-retirement"), ok=False)
        original = json.loads(helper.read_text())["actor"]
        self.invoke("register", "--input", self.fixture(original), "--output",
                    self.state / "replacement.json", ok=False)

    def test_retired_recipient_can_inspect_archived_work_but_cannot_act(self):
        driver, helper = self.pair()
        self.post(driver)
        self.receive(helper)
        self.expire_claim()
        self.assertEqual(self.receive(helper)["unresolved"], ["message-a"])
        self.post(driver, self.message(message_id="claimed"))
        receipt = self.receive(helper)["messages"][0]["receipt"]
        self.post(driver, self.message(message_id="queued"))
        self.invoke("retire", "--actor", helper)
        for message_id in ("message-a", "claimed", "queued"):
            archive = self.invoke("inspect", "--actor", helper, "--message-id", message_id)
            self.assertEqual(archive["status"], "retired")
            self.assertEqual(archive["message"]["message_id"], message_id)
            self.invoke("inspect", "--actor", driver, "--message-id", message_id, ok=False)
        self.invoke("receive", "--actor", helper, ok=False)
        self.invoke("ack", "--actor", helper, "--message-id", "claimed",
                    "--receipt", receipt, ok=False)
        self.invoke("reconcile", "--actor", helper, "--message-id", "message-a",
                    "--outcome", "consumed", ok=False)
        self.post(helper, self.message(message_id="late-report", recipient="driver"), ok=False)
        with closing(sqlite3.connect(self.state / "mailbox.sqlite3")) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages WHERE status IN "
                                        "('queued','claimed','unresolved')").fetchone()[0], 0)

    def expire_claim(self, message_id="message-a"):
        with closing(sqlite3.connect(self.state / "mailbox.sqlite3")) as db, db:
            db.execute("UPDATE messages SET claim_until=0 WHERE message_id=?", (message_id,))

    def test_expired_claim_needs_reconciliation_before_retry(self):
        driver, helper = self.pair()
        self.post(driver)
        claimed = self.receive(helper)["messages"][0]
        self.expire_claim()
        inbox = self.receive(helper)
        self.assertEqual(inbox["messages"], [])
        self.assertEqual(inbox["unresolved"], ["message-a"])
        self.invoke("ack", "--actor", helper, "--message-id", "message-a",
                    "--receipt", claimed["receipt"], ok=False)
        view = self.invoke("inspect", "--actor", helper, "--message-id", "message-a")
        self.assertEqual(view["status"], "unresolved")
        self.assertEqual(view["message"]["body"], self.message()["body"])
        self.invoke("inspect", "--actor", driver, "--message-id", "message-a", ok=False)
        self.invoke("reconcile", "--actor", helper, "--message-id", "message-a",
                    "--outcome", "retry")
        retried = self.receive(helper)["messages"][0]
        self.assertNotEqual(retried["receipt"], claimed["receipt"])
        self.invoke("ack", "--actor", helper, "--message-id", "message-a",
                    "--receipt", claimed["receipt"], ok=False)
        self.invoke("ack", "--actor", helper, "--message-id", "message-a",
                    "--receipt", retried["receipt"])

    def test_reconciled_consumption_never_delivers_again(self):
        driver, helper = self.pair()
        self.post(driver)
        self.receive(helper)
        self.expire_claim()
        self.invoke("reconcile", "--actor", helper, "--message-id", "message-a",
                    "--outcome", "consumed")
        self.post(driver)
        inbox = self.receive(helper)
        self.assertEqual(inbox["messages"], [])
        self.assertEqual(inbox["unresolved"], [])

    def test_expired_queued_message_is_not_delivered(self):
        driver, helper = self.pair()
        self.post(driver)
        with closing(sqlite3.connect(self.state / "mailbox.sqlite3")) as db, db:
            db.execute("UPDATE messages SET expires_at=0")
        self.assertEqual(self.receive(helper)["messages"], [])
        view = self.invoke("inspect", "--actor", helper, "--message-id", "message-a")
        self.assertEqual(view["status"], "expired")

    def test_retired_sender_reports_need_reconciliation(self):
        driver, helper = self.pair()
        self.post(driver)
        self.invoke("retire", "--actor", driver)
        inbox = self.receive(helper)
        self.assertEqual(inbox["messages"], [])
        self.assertEqual(inbox["unresolved"], ["message-a"])
        self.invoke("reconcile", "--actor", helper, "--message-id", "message-a",
                    "--outcome", "retry", ok=False)
        self.invoke("reconcile", "--actor", helper, "--message-id", "message-a",
                    "--outcome", "consumed")

    def test_message_cannot_spoof_sender_or_expand_authority(self):
        driver, helper = self.pair()
        self.post(driver, self.message(sender={"actor_id": "lantern"}), ok=False)
        for fields in ({"schema_version": 2}, {"body": "not an object"},
                       {"ttl_seconds": 0}, {"ttl_seconds": 604801},
                       {"ttl_seconds": True}, {"kind": "grant_permission"}):
            with self.subTest(fields=fields):
                self.post(driver, self.message(**fields), ok=False)
        self.assertEqual(self.receive(helper)["messages"], [])

    def test_credentials_cannot_be_written_outside_private_state(self):
        credential = self.actor("helper")
        actor = json.loads(credential.read_text())["actor"]
        actor["actor_id"] = "other-helper"
        output = self.root / "outside.json"
        self.invoke("register", "--input", self.fixture(actor), "--output", output, ok=False)
        self.assertFalse(output.exists())

    def test_concurrent_claims_never_return_a_message_twice(self):
        driver, helper = self.pair()
        for index in range(12):
            self.post(driver, self.message(message_id=f"message-{index}"))
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.receive(helper), range(6)))
        ids = [message["message_id"] for result in results for message in result["messages"]]
        self.assertEqual(len(ids), 12)
        self.assertEqual(len(set(ids)), 12)

    def test_concurrent_duplicate_posts_store_one_message(self):
        driver, helper = self.pair()
        source = self.fixture(self.message())
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: self.invoke("post", "--actor", driver,
                                                "--input", source), range(6)))
        self.assertEqual(len(self.receive(helper)["messages"]), 1)

    def test_peers_require_shared_server_and_coordination_generation(self):
        driver = self.actor("driver", "driver", peers=["helper", "remote", "stale"])
        helper = self.actor("helper")
        remote = self.actor("remote", server_id="server-b")
        stale = self.actor("stale", generation="2")
        self.post(driver)
        self.assertEqual(len(self.receive(helper)["messages"]), 1)
        for name, actor in (("remote", remote), ("stale", stale)):
            result = self.post(driver, self.message(message_id=name, recipient=name), ok=False)
            self.assertEqual(result["error"], "generation_mismatch")
            self.assertEqual(self.receive(actor)["messages"], [])

    def test_pending_cap_keeps_duplicates_safe_and_consumption_frees_capacity(self):
        driver, helper = self.pair()
        spec = importlib.util.spec_from_file_location("team_capacity_fixture", CLI)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.MAX_PENDING, 10000)
        # Exercise the boundary without filling the production-sized queue.
        module.MAX_PENDING = 2
        sender, receiver = json.loads(driver.read_text()), json.loads(helper.read_text())
        box = module.Mailbox(self.state)
        self.addCleanup(box.close)
        first = self.message(message_id="first")
        box.post(sender, first)
        box.post(sender, self.message(message_id="second"))
        with self.assertRaisesRegex(module.MailboxError, "queue_full"):
            box.post(sender, self.message(message_id="third"))
        self.assertTrue(box.post(sender, first)["duplicate"])
        claimed = box.receive(receiver)["messages"]
        with self.assertRaisesRegex(module.MailboxError, "queue_full"):
            box.post(sender, self.message(message_id="third"))
        box.ack(receiver, claimed[0]["message_id"], claimed[0]["receipt"])
        self.assertEqual(box.post(sender, self.message(message_id="third"))["status"], "queued")

    def test_large_pack_prioritizes_blockers_without_duplicate_claims(self):
        tasks = [f"task-{i}" for i in range(100)]
        driver = self.actor("driver", "driver", tasks=tasks, peers=["helper"])
        helper = self.actor("helper", tasks=tasks, peers=["driver"])
        spec = importlib.util.spec_from_file_location("team_load_fixture", CLI)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sender = json.loads(helper.read_text())
        receiver = json.loads(driver.read_text())
        box = module.Mailbox(self.state)
        self.addCleanup(box.close)
        for i, task in enumerate(tasks):
            box.post(sender, self.message(message_id=f"report-{i}", recipient="driver",
                     task_id=task, kind="blocked" if i == 99 else "completion"))

        def claim(_):
            consumer = module.Mailbox(self.state)
            try:
                return consumer.receive(receiver, 20)["messages"]
            finally:
                consumer.close()

        with ThreadPoolExecutor(max_workers=5) as pool:
            batches = list(pool.map(claim, range(5)))
        self.assertEqual([len(batch) for batch in batches], [20] * 5)
        self.assertTrue(any(batch[0]["kind"] == "blocked" for batch in batches))
        received = [message for batch in batches for message in batch]
        self.assertEqual(len({message["message_id"] for message in received}), 100)
        for message in received:
            box.ack(receiver, message["message_id"], message["receipt"])
        self.assertEqual(box.receive(receiver), {"messages": [], "unresolved": []})


class Observer(unittest.TestCase):
    @unittest.skipUnless(hasattr(socket, "AF_UNIX") and os.name != "nt",
                         "Fake Unix socket server requires Unix")
    def test_subscription_and_snapshot_use_separate_read_only_connections(self):
        with tempfile.TemporaryDirectory(prefix="lantern-observe-") as directory:
            path = str(Path(directory) / "s")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(path)
                server.listen(2)
                server.settimeout(5)

                def serve():
                    requests = []
                    with server.accept()[0] as subscriber:
                        subscriber.settimeout(5)
                        request = json.loads(subscriber.makefile("rb").readline())
                        requests.append(request)
                        subscriber.sendall((json.dumps({"id": request["id"],
                            "result": {"type": "subscription_started"}}) + "\n").encode())
                        # An event that arrives while the snapshot is requested must survive.
                        event = {"type": "pane.agent_status_changed", "pane_id": "pane-a",
                                 "status": "done"}
                        subscriber.sendall((json.dumps(event) + "\n").encode())
                        with server.accept()[0] as snapshot:
                            snapshot.settimeout(5)
                            request = json.loads(snapshot.makefile("rb").readline())
                            requests.append(request)
                            snapshot.sendall((json.dumps({"id": request["id"],
                                "result": {"workspaces": [], "test_marker": "snapshot"}}) + "\n").encode())
                    return requests

                with ThreadPoolExecutor(max_workers=1) as pool:
                    serving = pool.submit(serve)
                    result = subprocess.run([sys.executable, str(CLI), "observe", "--socket", path,
                                             "--pane", "pane-a", "--seconds", "1"],
                                            stdin=subprocess.DEVNULL, capture_output=True,
                                            text=True, timeout=10)
                    requests = serving.result(timeout=6)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                value = json.loads(result.stdout)
                self.assertEqual([item["method"] for item in requests],
                                 ["events.subscribe", "session.snapshot"])
                self.assertEqual(requests[0]["params"]["subscriptions"],
                                 [{"type": "pane.agent_status_changed", "pane_id": "pane-a"}])
                self.assertEqual(value["snapshot"]["test_marker"], "snapshot")
                self.assertEqual(len(value["events"]), 1)
                self.assertEqual(value["events"][0]["pane_id"], "pane-a")
                self.assertIs(value["automatic_wake"], False)
                self.assertIs(value["reconcile_required"], True)
                self.assertIs(value["disconnected"], True)

    def test_observer_rejects_agent_control_before_writing_to_socket(self):
        spec = importlib.util.spec_from_file_location("team_observer_test", ROOT / "bin/team_observer.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        class SocketThatMustNotWrite:
            def sendall(self, _):
                raise AssertionError("Observer attempted a forbidden socket write")

        for method in ("agent.prompt", "agent.send_keys", "agent.start", "tab.close"):
            with self.subTest(method=method):
                with self.assertRaises(module.ObserverError):
                    module.request(SocketThatMustNotWrite(), method, {}, "test")

    def test_observer_failure_returns_json_for_monitor_fallback(self):
        with tempfile.TemporaryDirectory(prefix="lantern-missing-socket-") as directory:
            result = subprocess.run([sys.executable, str(CLI), "observe", "--socket",
                                     str(Path(directory) / "missing"), "--pane", "pane-a",
                                     "--seconds", "0.1"], stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(json.loads(result.stdout)["error"])
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
