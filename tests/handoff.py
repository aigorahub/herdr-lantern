"""Desktop handoff persistence across separate CLI invocations."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
from usage_runtime import FileLock

DRAFT = """active: café, t12
closed-temporary: none
failed-gates: none
durable-results: api: abc123
dependencies: waiting for t13
next: verify deployment
"""


class Handoff(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "desktop state"
        self.saved = self.state / "handoff.md"
        self.draft = self.root / "my draft.md"
        self.draft.write_bytes(DRAFT.replace("\n", "\r\n").encode())

    def invoke(self, *args, ok=True):
        env = dict(os.environ, LANTERN_DESKTOP_STATE_DIR=str(self.state),
                   LANTERN_APP_BIN="no-live-app", LANTERN_HC_BIN="no-live-core")
        result = subprocess.run([sys.executable, str(BIN / "desktop.py"), "handoff", *args],
                                env=env, capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        if not ok:
            self.assertEqual(result.stdout, b"")
        return result.stdout.decode("utf-8")

    def test_verified_private_record_and_fresh_id_without_session_access(self):
        self.invoke("show", ok=False)
        first = self.invoke("save", "--file", self.draft).strip()
        self.assertRegex(first, r"^handoff-id: [0-9a-f]{32}$")
        if os.name != "nt":
            self.assertEqual(self.saved.stat().st_mode & 0o777, 0o600)
        second = self.invoke("save", "--file", self.draft).strip()
        self.assertNotEqual(first, second)
        header, utc, body = self.invoke("show").split("\n", 2)
        self.assertEqual(header, second)
        self.assertRegex(utc, r"^utc: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(body, DRAFT)

    def test_malformed_drafts_or_busy_lock_preserve_previous_handoff(self):
        self.invoke("save", "--file", self.draft)
        original = self.saved.read_bytes()
        for bad in (DRAFT.split("next:")[0], DRAFT + "active: duplicate\n",
                    DRAFT.replace("t12", "\x1b[2J"), DRAFT.replace("t12", "x" * 16384)):
            self.draft.write_bytes(bad.encode())
            self.invoke("save", "--file", self.draft, ok=False)
        self.draft.write_bytes(DRAFT.encode())
        lock = FileLock(self.state / "handoff.lock")
        try:
            self.assertTrue(lock.acquire())
            self.invoke("save", "--file", self.draft, ok=False)
        finally:
            lock.close()
        self.assertEqual(self.saved.read_bytes(), original)

    def test_corrupt_record_is_neither_printed_nor_replaced(self):
        self.state.mkdir()
        self.saved.write_bytes(b"incomplete")
        self.invoke("show", ok=False)
        self.invoke("save", "--file", self.draft, ok=False)
        self.assertEqual(self.saved.read_bytes(), b"incomplete")

    @unittest.skipIf(os.name == "nt", "Creating Windows symlinks requires extra privileges")
    def test_redirected_draft_and_saved_record_are_refused(self):
        link = self.root / "redirect"
        link.symlink_to(self.draft)
        self.invoke("save", "--file", link, ok=False)
        self.invoke("save", "--file", self.draft)
        self.saved.rename(self.root / "outside")
        self.saved.symlink_to(self.root / "outside")
        self.invoke("show", ok=False)
        self.invoke("save", "--file", self.draft, ok=False)
        self.assertTrue(self.saved.is_symlink())


if __name__ == "__main__":
    unittest.main()
