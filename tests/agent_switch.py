"""Provider switch tests at the external CLI boundary."""
import base64
import json
import os
import re
import shlex
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
import agent_switch as switch
import machine_limit
from usage_runtime import FileLock


class ProviderSwitch(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='lantern-switch-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / 'state with spaces & 50% quota'
        self.log = self.root / 'commands.jsonl'
        self.fixture = self.root / 'fixture.json'
        self.fixture.write_text(json.dumps({'status': 'blocked', 'session': 'session-1', 'available': True}))
        self.context = self.root / 'task with spaces & 50% quota.md'
        self.context.write_bytes('Complete issue 60.\r\nPreserve the source transcript.\nKeep "quotes", 50% quota, %PATH%, & and |.\nUnicode: café.\n'.encode('utf-8'))
        (self.root / 'bin').mkdir()
        fake = self.root / 'boundary.py'
        fake.write_text('''import json, os, sys
from pathlib import Path
fixture = json.loads(Path(os.environ['SWITCH_FIXTURE']).read_text())
args = sys.argv[1:]
with open(os.environ['SWITCH_LOG'], 'a') as stream:
    stream.write(json.dumps(args) + '\\n')
if args == ['tab', 'list']:
    value = {'tabs': [{'tab_id': 't1', 'workspace_id': 'w1'}]}
elif args == ['agent', 'list']:
    value = {'agents': [{'pane_id': 'p1', 'tab_id': 't1', 'name': 'old', 'agent': 'claude', 'agent_session': fixture['session'], 'agent_status': fixture['status']}]}
elif args == ['workspace', 'list']:
    value = {'workspaces': [{'workspace_id': 'w1', 'cwd': fixture.get('cwd', '/repo with spaces')}]}
elif args[:2] == ['agent', 'get']:
    value = {'agent': {'pane_id': fixture.get('pane', 'p2'), 'agent': 'codex',
                       'agent_status': 'idle', 'interactive_ready': True}}
elif args[:2] == ['agent', 'read']:
    sys.stdout.buffer.write(fixture.get('screen', '> ').encode('utf-8') + b'\\n')
    sys.exit(0)
elif args[:2] == ['agent', 'prompt']:
    if fixture.get('rejection'):
        if fixture['rejection'] == 'agent_prompt_stalled':
            fixture['screen'] = '> ' + args[3]
            Path(os.environ['SWITCH_FIXTURE']).write_text(json.dumps(fixture))
        sys.exit(fixture['rejection'] + ' ' + args[3])
    print('agent send-keys p2 Enter')
    print('agent wait p2')
    sys.exit(0)
elif args[:2] == ['agent', 'send-keys']:
    fixture['screen'] = 'working'
    Path(os.environ['SWITCH_FIXTURE']).write_text(json.dumps(fixture))
    value = {}
elif args[:2] == ['tab', 'create']:
    value = {'root_pane': {'pane_id': 'p2'}}
else:
    value = {}
print(json.dumps({'result': value}))
''')
        launcher = self.root / 'herdr'
        command = ' '.join(shlex.quote(path.absolute().as_posix()) for path in (Path(sys.executable), fake))
        launcher.write_bytes(f'#!/bin/sh\nexec {command} "$@"\n'.encode('utf-8'))
        launcher.chmod(0o700)
        self.herdr = launcher
        if os.name == 'nt':
            self.herdr = self.root / 'herdr.cmd'
            self.herdr.write_text(f'@"{sys.executable}" "{fake}" %*\r\n')
        (self.root / 'bin' / 'model-route.py').write_text('''import json, os, sys
from pathlib import Path
fixture = json.loads(Path(os.environ['SWITCH_FIXTURE']).read_text())
model = fixture.get('model', 'test-model')
print(json.dumps({'kind': sys.argv[1], 'model': model, 'effort': 'high', 'argv': ['-m', model]}))
''')
        (self.root / 'bin' / 'model-preflight.py').write_text('''import json, os, sys
from pathlib import Path
fixture = json.loads(Path(os.environ['SWITCH_FIXTURE']).read_text())
payload = {'available': fixture['available'], 'reason': 'Provider limit'}
if 'quota' in fixture:
    payload['quota'] = fixture['quota']
print(json.dumps(payload))
sys.exit(0 if fixture['available'] else 3)
''')
        self.addCleanup(patch.stopall)
        patch.object(machine_limit, 'account_home', return_value=self.root).start()
        patch.object(switch, 'ROOT', self.root).start()
        patch.dict(os.environ, {'HERDR_REAL': launcher.as_posix(), 'SWITCH_FIXTURE': str(self.fixture), 'SWITCH_LOG': str(self.log)}).start()

    def run_cli(self, *args):
        from contextlib import redirect_stdout, redirect_stderr
        from io import StringIO
        stdout, stderr = StringIO(), StringIO()
        with patch.object(sys, 'argv', ['agent-switch', '--state-dir', str(self.state), '--herdr', str(self.herdr), *args]), redirect_stdout(stdout), redirect_stderr(stderr):
            code = switch.main()
        output = stdout.getvalue() if code == 0 else stderr.getvalue().removeprefix("lantern: agent start waiting: a CPU reading\n")
        return code, json.loads(output)

    def configure_offer(self):
        self.assertEqual(self.run_cli('configure', 'codex', '--kind', 'codex', '--model', 'test-model')[0], 0)
        code, offer = self.run_cli('offer', '--pane', 'p1', '--reason', 'Claude session limit reached')
        self.assertEqual(code, 0, offer)
        return offer

    def start(self, offer):
        return self.run_cli('start', '--pane', 'p1', '--token', offer['token'], '--route', 'codex', '--context-file', str(self.context))

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def change(self, **values):
        fixture = json.loads(self.fixture.read_text())
        fixture.update(values)
        self.fixture.write_text(json.dumps(fixture))

    def test_offer_reports_pane_limit_and_unknown_quota_without_starting(self):
        offer = self.configure_offer()
        self.assertEqual(offer['source']['pane_id'], 'p1')
        self.assertEqual(offer['limit_reason'], 'Claude session limit reached')
        self.assertEqual(offer['alternatives'][0]['quota'], 'unknown')
        self.assertFalse(any(command[:2] == ['agent', 'start'] for command in self.commands()))

    def test_agent_stopped_with_an_error_can_switch_provider(self):
        self.change(status='error')
        self.assertEqual(self.configure_offer()['source']['pane_id'], 'p1')

    def test_selected_route_gets_task_in_same_workspace_and_source_is_untouched(self):
        offer = self.configure_offer()

        switch.field.write_json(machine_limit.settings_path(), dict(agents=1, cpu_percent=50))
        with patch.object(machine_limit, 'counters', return_value=(0, 0)), \
                patch.object(machine_limit, 'time') as clock, self.assertRaises(KeyboardInterrupt):
            clock.time.return_value = 0
            clock.sleep.side_effect = KeyboardInterrupt
            self.start(offer)
        self.assertFalse(any(row[:2] == ['tab', 'create'] for row in self.commands()))
        switch.field.write_json(machine_limit.settings_path(), dict(slots=0, cpu_percent=50))
        code, value = self.start(offer)
        self.assertEqual(code, 0, value)
        commands = self.commands()
        create = next(row for row in commands if row[:2] == ['tab', 'create'])
        self.assertEqual(create[create.index('--workspace') + 1], 'w1')
        self.assertEqual(create[create.index('--cwd') + 1], '/repo with spaces')
        start = next(row for row in commands if row[:2] == ['agent', 'start'])
        self.assertEqual(start[start.index('--pane') + 1], 'p2')
        self.assertIn('test-model', start)
        prompt = next(row for row in commands if row[:2] == ['agent', 'prompt'])
        self.assertEqual(prompt[2], "p2")
        self.assertIn("--wait", prompt[4:])
        self.assertEqual(prompt[prompt.index("--until") + 1], "working")
        self.assertIn("Load the herdr skill", prompt[3])
        self.assertIn("herdr tab list --workspace", prompt[3])
        self.assertIn("--source recent-unwrapped --lines 120", prompt[3])
        self.assertIn("new tab", prompt[3])
        self.assertEqual(len([r for r in commands if r[:2] == ["agent", "prompt"]]), 1)
        self.assertTrue(any(r[:3] == ["agent", "read", "p2"] for r in commands[:commands.index(prompt)]))
        self.assertNotIn('\n', prompt[3])
        encoded = re.search(r'Context file path \(base64 UTF-8\): ([A-Za-z0-9+/=]+)$', prompt[3])
        self.assertIsNotNone(encoded, prompt[3])
        path = Path(base64.b64decode(encoded.group(1)).decode('utf-8'))
        self.assertEqual(path.parent, self.state.resolve())
        delivered = json.loads(path.read_text(encoding='utf-8'))['context']
        self.assertEqual(delivered.encode('utf-8'), self.context.read_bytes())
        if os.name != 'nt':
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(any('close' in row or 'stop' in row for row in commands))
        self.assertNotEqual(self.start(offer)[0], 0)

    def wrapper(self):
        # The wrapper searches PATH for a real Herdr if Git sh cannot execute the fixture.
        subprocess.run(['sh', '-c', 'test -x "$HERDR_REAL"'], check=True)
        return patch.object(self, 'herdr', ROOT / 'bin' / 'herdr')

    def test_switch_through_lantern_wrapper_waits_for_turn_start(self):
        self.change(screen='│ → ')
        with self.wrapper():
            code, result = self.start(self.configure_offer())
        self.assertEqual(code, 0, result)
        prompt, = [row for row in self.commands() if row[:2] == ['agent', 'prompt']]
        self.assertEqual(prompt[4:], ['--wait', '--until', 'working', '--until', 'idle',
                                     '--until', 'done', '--until', 'blocked', '--timeout', '30000'])

    def assert_no_replay(self, offer):
        self.assertNotEqual(self.start(offer)[0], 0)
        self.assertEqual(sum(row[:2] == ['agent', 'prompt'] for row in self.commands()), 1)
        self.assertFalse(any(row[:2] == ['agent', 'send-keys'] for row in self.commands()))

    def test_stalled_switch_preserves_rejection_without_replay(self):
        self.check_rejection('agent_prompt_stalled')

    def test_herdr_timeout_warns_against_repeating_the_prompt(self):
        self.check_rejection('timeout')

    def check_rejection(self, reason):
        self.change(rejection=reason)
        with self.wrapper():
            offer = self.configure_offer()
            code, result = self.start(offer)
            self.assertNotEqual(code, 0)
            self.assertEqual(result['replacement_pane'], 'p2')
            self.assertIn(reason + ' [redacted]', result['error'])
            self.assertIn('unconfirmed', result['error'])
            self.assertIn('inspect', result['error'].lower())
            self.assertIn('do not repeat', result['error'].lower())
            self.assertNotIn('Herdr workspace', result['error'])
            self.assertFalse(any(row[:2] == ['agent', 'wait'] for row in self.commands()))
            self.assert_no_replay(offer)

    def test_timeout_after_send_redacts_brief_and_keeps_offer_used(self):
        offer = self.configure_offer()
        run = subprocess.run

        def timeout_after_prompt(cmd, **kwargs):
            result = run(cmd, **kwargs)
            if 'prompt' in cmd:
                raise subprocess.TimeoutExpired(cmd, kwargs['timeout'])
            return result

        with patch.object(subprocess, 'run', timeout_after_prompt):
            code, result = self.start(offer)
        self.assertNotEqual(code, 0)
        self.assertEqual(result['replacement_pane'], 'p2')
        self.assertIn('timed out', result['error'])
        self.assertIn('unconfirmed', result['error'])
        self.assertNotIn('Herdr workspace', result['error'])
        self.assertNotIn('Complete issue 60', result['error'])
        self.assertNotIn(str(self.herdr), result['error'])
        self.assert_no_replay(offer)

    def test_wrong_pane_or_login_requires_inspection_without_replay(self):
        screens = (("other", "> "), ("p2", "Sign in to continue\n> "), ("p2", "│ → Confirm"),
                   ("p2", "Authentication method:\n> ChatGPT"), ("p2", "Choose login method\n> Browser"))
        for pane, screen in screens:
            with self.subTest(pane=pane):
                self.change(pane=pane, screen=screen)
                offer = self.configure_offer()
                code, result = self.start(offer)
                self.assertNotEqual(code, 0)
                self.assertEqual(result["replacement_pane"], "p2")
                self.assertNotEqual(self.start(offer)[0], 0)
        self.assertFalse(any(r[:2] == ["agent", "prompt"] for r in self.commands()))
        self.assertEqual(len([r for r in self.commands() if r[:2] == ["tab", "create"]]), len(screens))

    def test_login_directory_in_banner_is_not_a_picker(self):
        self.change(screen="Working in /tmp/login-service\n> ")
        self.assertEqual(self.start(self.configure_offer())[0], 0)

    def test_changed_work_location_invalidates_offer(self):
        offer = self.configure_offer()
        self.change(cwd="/different")
        self.assertNotEqual(self.start(offer)[0], 0)
        self.assertFalse(any(r[:2] == ["tab", "create"] for r in self.commands()))

    def test_unavailable_claude_route_does_not_invent_a_quota_measurement(self):
        self.assertEqual(self.run_cli('configure', 'claude', '--kind', 'claude', '--model', 'test-model')[0], 0)
        self.change(available=False)
        code, offer = self.run_cli('offer', '--pane', 'p1', '--reason', 'Original limit')
        self.assertEqual(code, 0, offer)
        self.assertFalse(offer['alternatives'][0]['available'])
        self.assertEqual(offer['alternatives'][0]['quota'], 'unknown')
        self.change(quota='unavailable')
        code, offer = self.run_cli('offer', '--pane', 'p1', '--reason', 'Original limit')
        self.assertEqual(code, 0, offer)
        self.assertEqual(offer['alternatives'][0]['quota'], 'unavailable')

    def test_route_changed_before_start_rejected_without_waiting(self):
        offer = self.configure_offer()
        self.assertEqual(self.run_cli('configure', 'codex', '--kind', 'codex', '--model', 'another')[0], 0)
        switch.field.write_json(machine_limit.settings_path(), dict(agents=1, cpu_percent=50))
        with patch.object(machine_limit, 'counters', return_value=(0, 0)), patch.object(machine_limit, 'time') as clock:
            clock.time.return_value = 0
            clock.sleep.side_effect = AssertionError('invalid route waited for a place')
            code, result = self.start(offer)
        self.assertNotEqual(code, 0)
        self.assertIn('unchanged', result['error'])

    def check_waiting_route(self, change, error):
        offer = self.configure_offer()
        before = len(self.commands())
        settings = machine_limit.settings_path()
        switch.field.write_json(settings, dict(agents=1, cpu_percent=50))

        def advance(seconds):
            if change == 'configure':
                code, result = self.run_cli('configure', 'codex', '--kind', 'codex', '--model', 'another')
                self.assertEqual(code, 0, result)
            else:
                self.change(**change)
            switch.field.write_json(settings, dict(slots=1, cpu_percent=50))

        with patch.object(machine_limit, 'counters', return_value=(0, 0)), patch.object(machine_limit, 'time') as clock:
            clock.time.return_value = 0
            clock.sleep.side_effect = advance
            code, value = self.start(offer)
        self.assertNotEqual(code, 0, value)
        self.assertIn(error, value['error'])
        self.assertFalse(any(row[:2] == ['tab', 'create'] for row in self.commands()[before:]))
        self.change(model='test-model', available=True)
        self.assertEqual(self.run_cli('configure', 'codex', '--kind', 'codex', '--model', 'test-model')[0], 0)
        self.assertEqual(self.start(offer)[0], 0)

    def test_catalog_change_requires_a_new_explicit_model_selection(self):
        for change, error in [('configure', 'unchanged'), ({'model': 'different-model'}, 'Resolved route changed'),
                              ({'available': False}, 'Provider limit')]:
            with self.subTest(change=change):
                self.check_waiting_route(change, error)

    def test_concurrent_start_does_not_create_another_tab(self):
        offer = self.configure_offer()
        lock = FileLock(self.state / 'switch.lock')
        self.assertTrue(lock.acquire())
        try:
            code, value = self.start(offer)
            self.assertNotEqual(code, 0, value)
            self.assertIn('active', value['error'])
        finally:
            lock.close()
        self.assertFalse(any(row[:2] == ['tab', 'create'] for row in self.commands()))
        self.assertEqual(self.start(offer)[0], 0)

    def test_limit_session_change_and_working_source_fail_before_tab_creation(self):
        for changed in ({'session': 'replacement'}, {'status': 'working'}, {'available': False}):
            with self.subTest(changed=changed):
                self.change(session='session-1', status='blocked', available=True)
                offer = self.configure_offer()
                self.change(**changed)
                code, value = self.start(offer)
                self.assertNotEqual(code, 0, value)
        self.assertFalse(any(row[:2] == ['tab', 'create'] for row in self.commands()))


if __name__ == '__main__':
    unittest.main()
