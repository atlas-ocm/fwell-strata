import hashlib
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fwell import bench, client, longctx, machine, tasks


class Handler(BaseHTTPRequestHandler):
    reply = b''
    status = 200
    def log_message(self, *args):
        pass
    def do_POST(self):
        self.rfile.read(int(self.headers['Content-Length']))
        self.send_response(self.status)
        self.end_headers()
        try:
            for b in self.reply:
                self.wfile.write(bytes([b]))
                self.wfile.flush()
        except (OSError, ConnectionError):
            pass


class ClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = 'http://127.0.0.1:%d' % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def test_stream(self):
        chunks = [
            {'choices': [{'delta': {'role': 'assistant'}}]},
            {'choices': [{'delta': {'reasoning_content': 'думка'}}]},
            {'choices': [{'delta': {'content': 'текст', 'tool_calls': [{'index': 0, 'id': 'c', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{"x":'}}]}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '1}'}}]}, 'finish_reason': 'tool_calls'}], 'usage': {'prompt_tokens': 7, 'completion_tokens': 3}, 'timings': {'cache_n': 2, 'prompt_n': 5, 'predicted_ms': 4}},
        ]
        Handler.status = 200
        Handler.reply = b''.join(('data: ' + json.dumps(c, ensure_ascii=False) + '\n\n').encode() for c in chunks) + b'data: [DONE]\n\n'
        response = client.stream_chat(self.url, {'messages': []})
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(response['text'], 'текст')
        self.assertEqual(response['reasoning'], 'думка')
        self.assertLessEqual(response['first_generated_ns'], response['first_visible_ns'])
        self.assertEqual(response['tool_calls'][0]['function']['arguments'], '{"x":1}')
        self.assertEqual((response['prompt_tokens'], response['reused_tokens'], response['fresh_tokens']), (7, 2, 5))
        self.assertEqual(response['engine_decode_ms'], 4)
        self.assertTrue(response['done'])
        cancelled = client.cancel_after_first(self.url, {'messages': []})
        self.assertEqual(cancelled['status'], 'ok')
        self.assertEqual(cancelled['reasoning'], 'думка')
        self.assertIsNone(cancelled['first_visible_ns'])

    def test_audit_stream_error_and_cancel(self):
        Handler.status = 200
        Handler.reply = b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\ndata: {"error":{"message":"engine ran out of memory"}}\n\ndata: [DONE]\n\n'
        for request in (client.stream_chat, client.cancel_after_first):
            with self.subTest(request=request.__name__):
                result = request(self.url, {})
                self.assertEqual(result['status'], 'error')
                self.assertEqual(result['error'], 'engine ran out of memory')
                self.assertTrue(result['done'])

    def test_errors(self):
        Handler.status, Handler.reply = 200, b'data: {"choices":[]}\n\n'
        result = client.stream_chat(self.url, {})
        self.assertEqual(result['status'], 'error')
        self.assertIn('[DONE]', result['error'])
        self.assertIsNotNone(result['stream_end_ns'])
        Handler.status, Handler.reply = 500, b'error'
        result = client.stream_chat(self.url, {})
        self.assertIn('500', result['error'])
        self.assertIsNone(result['prompt_tokens'])
        Handler.status = 200


class BenchmarkTests(unittest.TestCase):
    def test_audit_codepage_facts(self):
        import sys
        from unittest.mock import patch
        real_run = machine.subprocess.run
        def run(command, **kwargs):
            if command[0] != 'powercfg':
                raise OSError('unavailable')
            program = "import sys; sys.stdout.buffer.write(b'GUID: 1  (\\x91\\xa1 Plan)\\r\\n')"
            return real_run([sys.executable, '-X', 'utf8=0', '-c', program], encoding='utf-8', **kwargs)
        with patch.object(machine.os, 'name', 'nt'), patch.object(machine.subprocess, 'run', side_effect=run):
            self.assertTrue(machine.facts()['power_scheme'].endswith(' Plan'))

    def test_audit_long_instruction(self):
        counter = lambda messages, tools: len(messages[0]['content'].split()) + len(tools) * 20
        case = longctx.make_case(11, 3000, counter)
        message = case['messages'][-1]['content']
        self.assertTrue(message.endswith('The start object is %s. The middle object is %s. The end object is %s.' % tuple(case['object_ids'])))
        self.assertIn('exactly once', message)
        self.assertIn('VALUE-0A1B2C3D', message)
        self.assertNotIn('respectively', message)
        self.assertNotIn('VALUE-0A1B2C3D', case['values'].values())

    def test_audit_memory_request_records(self):
        from contextlib import nullcontext, redirect_stdout
        from io import StringIO
        from types import SimpleNamespace
        from unittest.mock import patch
        from fwell import paths, results, runtime
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / 'data'
            data.mkdir()
            (data / 'prepared.json').write_text('{}')
            (root / 'bin').mkdir()
            (root / 'bin' / 'engines.json').write_text(json.dumps({'default': {'sha256': 'a' * 64}}))
            (root / 'models.lock.json').write_text(json.dumps({'inputs': []}))
            server = SimpleNamespace(url='http://unused', config={}, engine_sha256='a' * 64)
            item = {'messages': [], 'max_tokens': 1}
            response = {'text': 'ok', 'status': 'ok'}
            for memory in (None, {'expert_source': 'files', 'gpu_slots': 3660}):
                if memory is not None:
                    server.memory = memory
                destination = root / ('run-files' if memory else 'run-unknown')
                with patch.object(paths, 'ROOT', root), patch.object(paths, 'data_dir', return_value=data), \
                        patch.object(runtime, 'Server', return_value=nullcontext(server)), \
                        patch.object(bench, 'load_prompts', return_value={v: item for v in bench.ITEMS.values()}), \
                        patch.object(client, 'stream_chat', return_value=response), \
                        patch.object(machine, 'gpu_busy', return_value=None), patch.object(machine, 'facts', return_value={}), \
                        patch.object(machine, 'Sampler', return_value=nullcontext()), \
                        patch.object(results, 'validate_run', return_value=[]), patch.object(results, 'summarize', return_value={}), \
                        patch.object(results, 'render_markdown', return_value=''), redirect_stdout(StringIO()):
                    bench.run('quick', out=destination)
                records = [json.loads(line) for line in (destination / 'requests.jsonl').read_text(encoding='utf-8').splitlines()]
                self.assertTrue(records)
                self.assertTrue(all((r['expert_source'], r['gpu_slots']) == ((memory or {}).get('expert_source'), (memory or {}).get('gpu_slots')) for r in records))

    def test_audit_not_prepared_message(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        from fwell import paths
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / 'data'
            data.mkdir()
            results = Path(tmp) / 'results'
            for value in (None, data):
                with self.subTest(data=value), patch.object(paths, 'data_dir', return_value=value), \
                        patch.object(paths, 'results_dir', return_value=results), redirect_stderr(StringIO()) as stderr:
                    self.assertEqual(bench.main(['quick']), 1)
                    self.assertEqual(stderr.getvalue(), 'Benchmark incomplete: Model is not prepared; run Prepare-Model.cmd\n')
                    self.assertFalse(results.exists())

    def test_audit_json_types_and_clamp_interpreter(self):
        checks = {t['id']: t['checker'] for t in tasks.TASKS}
        self.assertFalse(checks['schema']('{"name":"bolt","count":3.0}'))
        self.assertTrue(checks['schema']('{"name":"bolt","count":3}'))
        self.assertFalse(tasks._json({'x': [1]})('{"x":[true]}'))
        self.assertFalse(checks['transform']('[2.0,4,6]'))
        self.assertTrue(checks['unit_price']('{"unit_price":4.0}'))
        self.assertFalse(checks['unit_price']('{"unit_price":true}'))
        clamp = checks['clamp']
        for answer in next(t for t in tasks.TASKS if t['id'] == 'clamp')['more_good']:
            self.assertTrue(clamp(answer), answer)
        self.assertTrue(clamp('def clamp_sum(a,b):\n    total = a+b\n    if not (total >= 0): return 0\n    if total > 10 and total != 10: return 10\n    return total'))
        self.assertTrue(clamp('def clamp_sum(a,b): return (a+b < 0 and 0) or (10 if a+b > 10 else max(0,a+b))'))
        self.assertTrue(clamp('def clamp_sum(a,b):\n    total = a - -b\n    return max(0,min(10,total))'))
        self.assertFalse(clamp('def clamp_sum(a,b):\n    total = a-b\n    return max(0,min(10,total))'))
        self.assertFalse(clamp('def clamp_sum(a,b):\n    import os\n    return max(0,min(10,a+b))'))

    def test_audit_long_count_system_and_token_limits(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import io
        posted, sent = [], []
        server = SimpleNamespace(url='http://unused', pid=1, process=SimpleNamespace(poll=lambda: None))
        def counter(request, **kwargs):
            value = json.loads(request.data)
            posted.append(value)
            return io.BytesIO(json.dumps({'input_tokens': len(value['messages'][0]['content'].split()) + 100}).encode())
        def stream(url, payload, timeout):
            sent.append(payload)
            return {'text': 'READY', 'tool_calls': [], 'prompt_tokens': 3000, 'fresh_tokens': 3000, 'reused_tokens': 0}
        with patch('urllib.request.urlopen', side_effect=counter), patch.object(client, 'stream_chat', side_effect=stream):
            list(bench._long_requests(server, target_tokens=3000))
        self.assertTrue(posted)
        self.assertTrue(all(p['system'] == longctx.SYSTEM for p in posted))
        self.assertNotIn('strict', longctx.TOOL['function'])
        self.assertTrue(all(p['max_tokens'] == 16 for p in sent if p['messages'][0]['content'].startswith('Say RESET')))
        self.assertEqual(next(p['max_tokens'] for p in sent if 'fixed word READY' in p['messages'][0]['content']), 512)
        first = next(p for p in sent if p.get('tools'))
        self.assertEqual(first['messages'][0], {'role': 'system', 'content': posted[0]['system']})

    def test_plans(self):
        plan = bench.plan('full')
        self.assertEqual([p['profile'] for p in plan], ['A', 'B', 'B', 'A'])
        self.assertEqual(sum(len(p['steps']) for p in plan), 44)
        self.assertEqual([p['profile'] for p in bench.plan('full', only_default=True)], ['A', 'A'])
        self.assertEqual(bench.plan('quick')[0]['steps'], bench.QUICK_STEPS)

    def test_script_hash_and_sanitizing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'run_5prompt_bench.py'
            marker = Path(tmp) / 'imported'
            path.write_text('open(%r, "w").close()\n' % str(marker), encoding='utf-8')
            with self.assertRaises(ValueError):
                bench.load_prompts(tmp, {'inputs': [{'id': 'bench_p1p5', 'sha256': '0' * 64}]})
            self.assertFalse(marker.exists())
        self.assertEqual(bench.sanitize_config({'x': 'C:/root/data/file'}, 'C:/root', 'C:/root/data'), {'x': '<DATA>/file'})
        self.assertEqual(bench.needle_checks({'needles': ['AA', 'BB']}, {'text': '', 'reasoning': 'AA BB'}), {'needle1_visible': False, 'needle2_visible': False, 'needles_any': True})

    def test_generator_and_tasks(self):
        counter = lambda messages, tools: len(messages[0]['content'].split()) + len(tools) * 20
        case = longctx.make_case(11, 3000, counter)
        self.assertEqual(case, longctx.make_case(11, 3000, counter))
        self.assertLessEqual(case['prompt_tokens'], 3000)
        self.assertGreaterEqual(case['prompt_tokens'], 2800)
        for object_id, fraction in zip(case['object_ids'], (.05, .5, .95)):
            self.assertAlmostEqual(case['archive'].index('OBJECT ' + object_id + ' VALUE') / len(case['archive']), fraction, delta=.03)
        for task in tasks.TASKS:
            self.assertTrue(task['checker'](task['good']), task['id'])
            self.assertFalse(task['checker'](task['bad']), task['id'])
        self.assertFalse({'hostname', 'username', 'serial', 'path'} & set(machine.facts()))


if __name__ == '__main__':
    unittest.main()
