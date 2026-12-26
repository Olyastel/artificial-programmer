import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from agency.contracts import SCHEMAS, parse_response, validate_plan
from agency.engine import Orchestrator, default_config
from agency.sandbox import Sandbox, safe_fixture, json_equal


def case(name='T1', category='normal', expected='ok'):
    return {'id': name, 'category': category, 'purpose': 'Check output', 'requirement_ids': ['R1'],
            'stdin': '', 'args': [], 'files': [], 'comparison': 'exact', 'expected_stdout': expected,
            'expected_stderr': '', 'expected_exit': 0}


SPEC = {'title': 'Print ok', 'requirements': [{'id': 'R1', 'description': 'Print ok'}],
        'input_format': 'none', 'output_format': 'ok', 'error_behavior': 'none', 'assumptions': []}
PLAN = {'tests': [case('T1'), case('T2', 'boundary'), case('T3', 'error')]}
YES = {'approved': True, 'summary': 'OK', 'issues': []}
NO = {'approved': False, 'summary': 'Needs fix', 'issues': ['Print ok, not wrong']}
PREDICTION = {'predictions': [{'test_id': t['id'], 'predicted_outcome': 'ok'} for t in PLAN['tests']]}


class ScriptedProvider:
    """Explicit test double for routing tests; never used by the desktop application."""
    def __init__(self, replies):
        self.replies = iter(replies)

    def complete(self, settings, messages, schema):
        if len(messages) != 2 or [x['role'] for x in messages] != ['system', 'user']:
            raise AssertionError('Shared history')
        return json.dumps(next(self.replies)), {}


class ContractTests(unittest.TestCase):
    def test_json_types_do_not_confuse_boolean_and_number(self):
        self.assertFalse(json_equal({'n': True}, {'n': 1}))
        self.assertTrue(json_equal({'n': 1.0}, {'n': 1}))

    def test_string_boolean_rejected(self):
        with self.assertRaises(ValueError):
            parse_response('{"approved":"false","summary":"","issues":[]}', SCHEMAS['reviewer'])

    def test_empty_plan_rejected(self):
        with self.assertRaises(ValueError):
            parse_response('{"tests":[]}', SCHEMAS['planner'])

    def test_requirements_coverage(self):
        bad = json.loads(json.dumps(PLAN))
        bad['tests'][0]['requirement_ids'] = ['invented']
        with self.assertRaises(ValueError):
            validate_plan(bad, SPEC)

    def test_fixture_paths(self):
        for path in ['../secret', '/home/a', 'main.py', '_runner.py/x', 'a\\b']:
            with self.assertRaises(ValueError):
                safe_fixture(path)


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.runner = Sandbox(timeout=1)

    def test_real_execution(self):
        self.assertTrue(self.runner.execute('print("ok")', case())['passed'])

    def test_missing_isolation_fails_closed(self):
        with patch('agency.sandbox.shutil.which', return_value=None):
            with self.assertRaises(RuntimeError):
                self.runner.execute('print("ok")', case())

    def test_timeout(self):
        result = self.runner.execute('while True: pass', case())
        self.assertTrue(result['timeout'])
        self.assertFalse(result['passed'])

    def test_environment_and_home_are_hidden(self):
        code = 'import os\nprint(os.path.exists("/home") or "SECRET_TOKEN" in os.environ)'
        self.assertTrue(self.runner.execute(code, case(expected='False'))['passed'])

    def test_network_is_isolated(self):
        code = ('import socket\ns=socket.socket()\ns.settimeout(0.2)\n'
                'try:\n s.connect(("127.0.0.1",11434)); print("connected")\n'
                'except OSError:\n print("blocked")')
        self.assertTrue(self.runner.execute(code, case(expected='blocked'))['passed'])

    def test_stderr_and_exit_count(self):
        result = self.runner.execute('import sys\nprint("ok")\nsys.exit(1)', case())
        self.assertFalse(result['passed'])

    def test_readonly_fixture(self):
        test = case(expected='hello')
        test['files'] = [{'path': 'input/data.txt', 'content': 'hello'}]
        self.assertTrue(self.runner.execute('print(open("input/data.txt").read())', test)['passed'])


class WorkflowTests(unittest.TestCase):
    def test_cancelled_run_has_report_and_no_accepted_code(self):
        with tempfile.TemporaryDirectory() as name:
            cancel = threading.Event()
            cancel.set()
            result = Orchestrator(default_config(), name, cancel=cancel, provider=ScriptedProvider([])).run('Print ok')
            self.assertEqual(result['status'], 'cancelled')
            folder = Path(result['folder'])
            self.assertTrue((folder / 'report.md').exists())
            self.assertFalse((folder / 'accepted').exists())

    def run_flow(self, replies, limit=3):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        config = default_config()
        config['max_versions'] = limit
        engine = Orchestrator(config, self.temp.name, provider=ScriptedProvider(replies))
        result = engine.run('Print ok')
        return result, Path(result['folder'])

    def test_reviewer_repair_then_accept(self):
        replies = [SPEC, {'code': 'print("wrong")'}, NO, {'code': 'print("ok")'}, YES,
                   PLAN, PREDICTION, YES, YES]
        result, folder = self.run_flow(replies)
        self.assertEqual(result['status'], 'accepted')
        self.assertEqual(result['versions'], 2)
        self.assertEqual((folder / 'accepted/main.py').read_text(), 'print("ok")')
        for path in (folder / 'calls').glob('*.json'):
            record = json.loads(path.read_text())
            self.assertEqual(len(record['input']), 2)
            if record['stage'] == 'reviewer':
                self.assertEqual(record['artifact_keys'], ['code', 'specification'])
            if record['stage'] == 'tester_assess':
                supplied = json.loads(record['input'][1]['content'])['artifacts']
                self.assertNotIn('input', supplied['test_results'][0])
                self.assertIn('stdin', supplied['plan']['tests'][0])
        disk_results = json.loads((folder / 'accepted/test_results.json').read_text())
        self.assertIn('input', disk_results[0])

    def test_failed_tests_override_false_model_approval(self):
        replies = [SPEC, {'code': 'print("wrong")'}, YES, PLAN, PREDICTION, YES,
                   {'code': 'print("ok")'}, YES, PREDICTION, YES, YES]
        result, folder = self.run_flow(replies)
        self.assertEqual(result['status'], 'accepted')
        self.assertEqual(result['versions'], 2)
        first = json.loads((folder / 'versions/v01/test_results.json').read_text())
        self.assertTrue(all(not t['passed'] for t in first))

    def test_iteration_limit_never_exports_draft(self):
        replies = [SPEC, {'code': 'print("wrong")'}, NO]
        result, folder = self.run_flow(replies, limit=1)
        self.assertEqual(result['status'], 'iteration_limit')
        self.assertFalse((folder / 'accepted').exists())

    def test_invalid_json_contract_stops_honestly(self):
        result, folder = self.run_flow([{}, {}])
        self.assertEqual(result['status'], 'error')
        self.assertFalse((folder / 'accepted').exists())

    def test_contract_retry_gets_own_previous_answer(self):
        bad_plan = json.loads(json.dumps(PLAN))
        for test in bad_plan['tests']:
            test['requirement_ids'] = ['R9']
        replies = [SPEC, {'code': 'print("ok")'}, YES, bad_plan, PLAN, PREDICTION, YES, YES]
        result, folder = self.run_flow(replies)
        self.assertEqual(result['status'], 'accepted')
        records = [json.loads(p.read_text()) for p in (folder / 'calls').glob('*_planner.json')]
        repaired = next(r for r in records if r['attempt'] == 2)
        self.assertIn('your_previous_response', repaired['input'][1]['content'])
        self.assertIn('R9', repaired['input'][1]['content'])
        self.assertEqual(repaired['artifact_keys'], ['specification'])


if __name__ == '__main__':
    unittest.main()
