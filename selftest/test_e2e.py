"""Exercise bench against real child servers, with no GPU or model dependency."""
import contextlib
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fwell import bench, longctx, machine, paths, results, runtime, tasks


# This script runs through runtime.Server and the real SSE client in a child process.
SERVER = r'''
import argparse
import json
from pathlib import Path
import os
import re
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
p = argparse.ArgumentParser()
p.add_argument('--config')
p.add_argument('--port', type=int)
a, _ = p.parse_known_args()
config = json.loads(Path(a.config).read_text(encoding='utf-8'))
root = Path(config['cwd'])
folder = Path(a.config).parent
assert (folder / 'expert-profile.bin').read_bytes() == b'fresh start'
(folder / 'expert-profile.bin').write_bytes(b'used profile')
(folder / 'engine.log').write_text('engine started', encoding='utf-8')
(folder / 'pid.json').write_text(json.dumps(os.getpid()))
answers = json.loads((root / 'answers.json').read_text(encoding='utf-8'))
cache = set()
def count(messages, tools):
    return sum(len(m.get('content') or '') for m in messages) + len(tools) * 20
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        body = json.dumps({'status': 'ok', 'loaded': True, 'max_context': 262144}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        messages = data['messages']
        tools = data.get('tools', [])
        tokens = count(messages, tools) + len(data.get('system', ''))
        if self.path.endswith('count_tokens'):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({'input_tokens': tokens}).encode())
            return
        mode = (root / 'behavior.txt').read_text()
        text = messages[-1].get('content') or ''
        archive = next((m['content'] for m in messages if 'Inventory archive:' in (m.get('content') or '')), None)
        calls = []
        if archive:
            ids = re.search(r'The start object is ([^.]+)\. The middle object is ([^.]+)\. The end object is ([^.]+)\.', archive).groups()
            values = {k: re.search(r'OBJECT ' + re.escape(k) + r' VALUE (\S+)', archive).group(1) for k in ids}
            tool_messages = [m for m in messages if m['role'] == 'tool']
            if not tool_messages and messages[-1]['content'] == archive and mode != 'no-tools':
                calls = [{'index': 0, 'id': 'call-1', 'type': 'function', 'function': {'name': 'lookup_status', 'arguments': json.dumps({'object_id': ids[0]})}}]
                text = ''
            else:
                answer = dict(zip(('start','middle','end'), (values[k] for k in ids)))
                if tool_messages:
                    answer['status'] = json.loads(tool_messages[0]['content'])['status']
                text = json.dumps(answer)
            if mode == 'truncated': tokens -= 100
        elif 'fixed word READY' in text:
            assert data['max_tokens'] == 512
            text = 'READY'
        elif text.startswith('Say RESET'):
            text = 'RESET'
        else:
            text = answers.get(text, 'AA BB' if text == 'P5' else 'ok')
        key = json.dumps(messages, sort_keys=True)
        reused = tokens - 1 if key in cache else 0
        cache.add(key)
        delta = {'tool_calls': calls} if calls else {'content': text}
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        if mode == 'stream-error':
            self.wfile.write(b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\ndata: {"error":{"message":"server audit failure"}}\n\ndata: [DONE]\n\n')
            self.wfile.flush()
            return
        time.sleep(.001)
        self.wfile.write(('data: ' + json.dumps({'choices': [{'delta': delta}]}) + '\n\n').encode())
        self.wfile.flush()
        time.sleep(.002)
        tail = {'choices': [{'delta': {}, 'finish_reason': 'tool_calls' if calls else ('length' if text == 'RESET' else 'stop')}],
                'usage': {'prompt_tokens': tokens, 'completion_tokens': 2},
                'timings': {'cache_n': reused, 'prompt_n': tokens-reused, 'prompt_ms': 1,
                            'predicted_n': 2, 'predicted_ms': 2, 'draft_n': 2, 'draft_n_accepted': 1}}
        self.wfile.write(('data: ' + json.dumps(tail) + '\n\ndata: [DONE]\n\n').encode())
        self.wfile.flush()
HTTPServer(('127.0.0.1', a.port), Handler).serve_forever()
'''


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class InputChecksTests(unittest.TestCase):
    def test_answer_formats(self):
        for task in tasks.TASKS:
            self.assertTrue(task['checker'](' \n```python\n' + task['good'] + '\n```\n '), task['id'])
            for answer in task.get('more_good', []):
                self.assertTrue(task['checker'](answer), answer)
            for answer in task.get('more_bad', []):
                self.assertFalse(task['checker'](answer), answer)
        clamp = next(task for task in tasks.TASKS if task['id'] == 'clamp')['checker']
        self.assertTrue(clamp('def clamp_sum(a: int, b: int) -> int:\n    """Clamp the sum."""\n    if b+a < 0: return 0\n    if b+a > 10: return 10\n    return b+a'))
        self.assertFalse(clamp('import os\ndef clamp_sum(a,b): return max(0,min(10,a+b))'))

    def test_counter_budget_and_hash_progress(self):
        calls = []
        def counter(messages, tools):
            calls.append(len(messages[0]['content']))
            return len(messages[0]['content'].split()) + 20 * len(tools)
        case = longctx.make_case(22, count_tokens=counter)
        self.assertLessEqual(len(calls), 12)
        self.assertGreaterEqual(case['prompt_tokens'], 128824)
        self.assertLessEqual(case['prompt_tokens'], 129024)
        for ident in case['object_ids']:
            self.assertEqual(case['archive'].count(ident), 1)
        from fwell import prepare
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'hash.bin'
            path.write_bytes(b'x' * (25 * 1024 * 1024))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(prepare.digest(path, True), digest(path))
            self.assertLessEqual(len(output.getvalue().splitlines()), 20)
            self.assertNotIn('\r', output.getvalue())


@unittest.skipUnless(os.name == 'nt', 'Real runtime requires Windows job objects')
class EndToEndTests(unittest.TestCase):
    def test_audit_bench_integration(self):
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix='fwell space Кириллица ') as temporary:
            root = Path(temporary)
            original_root = Path(paths.ROOT)
            shutil.copytree(original_root / 'fwell', root / 'fwell', ignore=shutil.ignore_patterns('__pycache__'))
            shutil.copytree(original_root / 'profiles', root / 'profiles')
            (root / 'bin').mkdir()
            engines = {}
            for name in ('default', 'hybrid'):
                exe = root / 'bin' / (name + '.exe')
                exe.write_bytes(name.encode())
                engines[name] = {'exe': exe.name, 'sha256': digest(exe)}
            def write_json(path, value):
                path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
            write_json(root / 'bin/engines.json', engines)
            data = root / 'prepared data'
            data.mkdir()
            (data / 'pack/tokenizer').mkdir(parents=True)
            (data / 'mtp').mkdir()
            (data / 'trunk40.gguf').write_bytes(b'trunk')
            (data / 'start.bin').write_bytes(b'fresh start')
            outputs = {}
            for size in (32768, 98304):
                vocab = data / ('draft_vocab_%s.bin' % size)
                vocab.write_bytes(b'\0' * (4 * size))
                outputs[vocab.name] = {'size': vocab.stat().st_size, 'sha256': digest(vocab)}
            write_json(data / 'prepared.json', {'schema': 1, 'inputs': {'trunk': {'path': str(data / 'trunk40.gguf')}}, 'outputs': outputs, 'steps': []})
            items = []
            for short, ident in list(bench.ITEMS.items())[:5]:
                items.append({'id': ident, 'messages': [{'role': 'user', 'content': short.split('-')[0]}], 'max_tokens': 16, 'needles': ['AA', 'BB']})
            prompt_script = data / 'run_5prompt_bench.py'
            prompt_script.write_text('def build_prompts(method):\n    return ' + repr(items) + '\n', encoding='utf-8')
            write_json(root / 'models.lock.json', {'schema': 1, 'inputs': [{'id': 'bench_p1p5', 'sha256': digest(prompt_script)}], 'derived': []})
            (root / 'user').mkdir()
            write_json(root / 'user/settings.json', {'data_dir': str(data)})
            (root / 'terminal/serve').mkdir(parents=True)
            (root / 'terminal/serve/server.py').write_text(SERVER, encoding='utf-8')
            write_json(root / 'answers.json', {task['prompt']: task['good'] for task in tasks.TASKS})
            (root / 'behavior.txt').write_text('good')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            runs = []
            def launch(name, *arguments):
                destination = root / name
                output = io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    status = bench.main([*arguments, '--port', str(port), '--out', str(destination)])
                self.assertEqual(status, 0, output.getvalue())
                self.assertEqual(results.validate_run(destination), [], output.getvalue())
                self.assertTrue(runtime._port_free(port))
                runs.append(destination)
                return destination, json.loads((destination / 'run.json').read_text()), output.getvalue()
            # Explicit runtime interpreter hook preserves the real Server lifecycle.
            with patch.object(paths, 'ROOT', root), patch.object(runtime, 'PYTHON_EXECUTABLE', sys.executable), patch.object(machine, 'facts', return_value={}), patch.object(machine, '_nvidia', side_effect=OSError('no GPU')), patch.object(longctx, 'DEFAULT_TARGET', 3000):
                for engine, label in (('default', 'A'), ('hybrid', 'B')):
                    directory, meta, output = launch('quick-' + engine, 'quick', engine)
                    self.assertEqual(meta['profiles'], {label: engine})
                    self.assertEqual(set(meta['engines']), {engine})
                    self.assertNotIn('comparison', results.summarize(directory))
                full, meta, _ = launch('full', 'full')
                records = [json.loads(line) for line in (full / 'requests.jsonl').read_text().splitlines()]
                self.assertEqual(len(records), 44)
                self.assertIn('comparison', results.summarize(full))
                self.assertTrue(all(r['reused_tokens'] > 0 for r in records if r['step'].startswith('warm')))
                for n in range(4):
                    folder = full / ('process-%s' % n)
                    for name in ('engine.log', 'server.log', 'expert-profile.bin'):
                        self.assertTrue((folder / name).is_file())
                self.assertEqual((data / 'start.bin').read_bytes(), b'fresh start')
                directory, meta, _ = launch('only-default', 'full', '--only', 'default')
                self.assertEqual(len((directory / 'requests.jsonl').read_text().splitlines()), 22)
                self.assertNotIn('B', (directory / 'run.json').read_text())
                self.assertNotIn('B', (directory / 'summary.md').read_text().replace('Benchmark', ''))
                self.assertNotIn('comparison', results.summarize(directory))
                write_json(root / 'bin/engines.json', {'default': engines['default']})
                directory, meta, _ = launch('missing-hybrid', 'full')
                self.assertEqual(meta['profiles'], {'A': 'default'})
                self.assertEqual([p['profile'] for p in bench.plan('full', hybrid=False)], ['A', 'A'])
                write_json(root / 'bin/engines.json', engines)
                for behavior in ('good', 'no-tools', 'truncated'):
                    (root / 'behavior.txt').write_text(behavior)
                    directory, meta, output = launch('long-' + behavior, 'long')
                    self.assertIn('128K check: ' + ('PASSED' if behavior == 'good' else 'NOT PASSED'), output)
                    self.assertEqual(meta['machine']['max_context'], 262144)
                    self.assertEqual(meta['method_id'], 'fwell-long-v1')
                    records = [json.loads(line) for line in (directory / 'requests.jsonl').read_text().splitlines()]
                    self.assertEqual([r['step'] for r in records], bench.plan('long')[0]['steps'])
                    self.assertTrue(all(r['phase'] == 'other' and r['repeat'] is None for r in records))
                    if behavior == 'good':
                        self.assertTrue(all(all(r['checks'].values()) for r in records))
                    elif behavior == 'no-tools':
                        self.assertTrue(all(not r['checks']['tool_call_native'] for r in records if r['step'].endswith('turn1')))
                    else:
                        self.assertTrue(all(not r['checks']['not_truncated'] for r in records if r['step'].endswith('turn1')))
                (root / 'behavior.txt').write_text('stream-error')
                destination = root / 'stream-error'
                output = io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    status = bench.main(['quick', '--port', str(port), '--out', str(destination)])
                self.assertEqual(status, 1)
                self.assertIn('P1 failed: server audit failure', output.getvalue())
                self.assertEqual(len((destination / 'requests.jsonl').read_text().splitlines()), 1)
                self.assertFalse((destination / 'checksums.json').exists())
                self.assertTrue(runtime._port_free(port))
                runs.append(destination)
                (root / 'behavior.txt').write_text('good')
                for stage, target in (('loading', 'fwell.runtime.urllib.request.urlopen'), ('request', 'fwell.client.stream_chat')):
                    destination = root / ('interrupted-' + stage)
                    output = io.StringIO()
                    with patch(target, side_effect=KeyboardInterrupt), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                        status = bench.main(['quick', '--port', str(port), '--out', str(destination)])
                    self.assertEqual(status, 1)
                    self.assertIn('Benchmark incomplete', output.getvalue())
                    self.assertFalse((destination / 'checksums.json').exists())
                    self.assertTrue(runtime._port_free(port))
                    runs.append(destination)
            command = [sys.executable, '-m', 'fwell.results', str(full)]
            report = subprocess.run(command, cwd=root, capture_output=True, timeout=10)
            self.assertEqual(report.returncode, 0, report.stdout.decode(errors='replace'))
            records = [json.loads(line) for line in (full / 'requests.jsonl').read_text().splitlines()]
            records[0]['prompt_tokens'] += 1
            (full / 'requests.jsonl').write_text('\n'.join(json.dumps(r) for r in records) + '\n', encoding='utf-8')
            self.assertEqual(subprocess.run(command, cwd=root, capture_output=True, timeout=10).returncode, 1)
            self.assertTrue(runtime._port_free(port))
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            for run in runs:
                for pid_file in run.glob('process-*/pid.json'):
                    handle = kernel.OpenProcess(0x1000, False, json.loads(pid_file.read_text()))
                    if handle:
                        try:
                            code = wintypes.DWORD()
                            self.assertTrue(kernel.GetExitCodeProcess(handle, ctypes.byref(code)))
                            self.assertNotEqual(code.value, 259)
                        finally:
                            kernel.CloseHandle(handle)
        self.assertLess(time.monotonic() - started, 60)


if __name__ == '__main__':
    unittest.main()
