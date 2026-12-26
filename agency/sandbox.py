"""Linux Bubblewrap runner. Fails closed: never executes code on the host."""
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import signal
import subprocess
import tempfile
import time

LIMIT = 65536


def json_equal(left, right):
    """JSON semantics: true is not 1; numeric 1 and 1.0 are equivalent."""
    if isinstance(left, bool) or isinstance(right, bool) or left is None or right is None:
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    return type(left) is type(right) and left == right


def strict_json(text):
    def reject(value):
        raise ValueError(f'Invalid JSON constant: {value}')
    return json.loads(text, parse_constant=reject)


BOOTSTRAP = '''import os, resource, runpy, sys
resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
resource.setrlimit(resource.RLIMIT_AS, (268435456, 268435456))
resource.setrlimit(resource.RLIMIT_FSIZE, (1048576, 1048576))
resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
resource.setrlimit(resource.RLIMIT_NPROC, (32, 32))
sys.argv = ["main.py"] + sys.argv[1:]
runpy.run_path("/app/main.py", run_name="__main__")
'''


def safe_fixture(path):
    item = PurePosixPath(path)
    if (not path or item.is_absolute() or '..' in item.parts or '\\' in path
            or '\x00' in path or item.parts[0] in {'main.py', '_runner.py'}):
        raise ValueError(f'Invalid fixture path: {path!r}')
    return item


class Sandbox:
    def __init__(self, timeout=6):
        self.timeout = timeout

    def command(self, folder, args):
        if not shutil.which('bwrap'):
            raise RuntimeError('Bubblewrap (bwrap) is required for isolated execution on Linux.')
        cmd = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session',
               '--cap-drop', 'ALL', '--clearenv', '--setenv', 'PATH', '/usr/bin',
               '--setenv', 'LANG', 'C.UTF-8', '--setenv', 'PYTHONIOENCODING', 'utf-8']
        for path in ['/usr', '/lib', '/lib64']:
            if Path(path).exists():
                cmd.extend(['--ro-bind', path, path])
        cmd += ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
                '--ro-bind', str(folder), '/app', '--chdir', '/app',
                '/usr/bin/python3', '-I', '-B', '/app/_runner.py', *args]
        return cmd

    def execute(self, code, test, cancel=None):
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix='ai-team-') as name:
            root = Path(name)
            app = root / 'app'
            app.mkdir()
            (app / 'main.py').write_text(code, encoding='utf-8')
            (app / '_runner.py').write_text(BOOTSTRAP, encoding='utf-8')
            seen = set()
            for fixture in test['files']:
                relative = safe_fixture(fixture['path'])
                if str(relative) in seen:
                    raise ValueError('Duplicate fixture path')
                seen.add(str(relative))
                target = app / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(fixture['content'], encoding='utf-8')
            (root / 'stdin').write_text(test['stdin'], encoding='utf-8')
            timed_out = cancelled = False
            with (root / 'stdin').open('rb') as inp, (root / 'stdout').open('wb') as out, (root / 'stderr').open('wb') as err:
                proc = subprocess.Popen(self.command(app, test['args']), stdin=inp, stdout=out,
                                        stderr=err, start_new_session=True)
                while proc.poll() is None:
                    cancelled = bool(cancel and cancel.is_set())
                    timed_out = time.monotonic() - started > self.timeout
                    if cancelled or timed_out:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        proc.wait()
                        break
                    time.sleep(0.03)
            stdout = (root / 'stdout').read_bytes()[:LIMIT].decode('utf-8', errors='replace')
            stderr = (root / 'stderr').read_bytes()[:LIMIT].decode('utf-8', errors='replace')
            truncated = any((root / p).stat().st_size > LIMIT for p in ['stdout', 'stderr'])
            if stderr.startswith('bwrap:'):
                raise RuntimeError('Isolation is unavailable: ' + stderr.strip())
            try:
                same = (json_equal(strict_json(stdout), strict_json(test['expected_stdout']))
                        if test['comparison'] == 'json'
                        else stdout.rstrip('\r\n') == test['expected_stdout'].rstrip('\r\n'))
            except (ValueError, TypeError):
                same = False
            passed = (not timed_out and not cancelled and not truncated and same
                      and proc.returncode == test['expected_exit']
                      and stderr.rstrip('\r\n') == test['expected_stderr'].rstrip('\r\n'))
            return {'id': test['id'], 'passed': passed, 'stdout': stdout, 'stderr': stderr,
                    'exit_code': proc.returncode, 'timeout': timed_out, 'cancelled': cancelled,
                    'output_truncated': truncated, 'seconds': round(time.monotonic() - started, 3),
                    'input': test}

    def preflight(self):
        test = {'id': 'sandbox', 'stdin': '', 'args': [], 'files': [], 'comparison': 'exact',
                'expected_stdout': 'ready', 'expected_stderr': '', 'expected_exit': 0}
        result = self.execute('print("ready")', test)
        if not result['passed']:
            raise RuntimeError('Isolated Python failed: ' + result['stderr'])
        return result
