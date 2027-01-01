import contextlib
import _thread
import functools
import hashlib
import http.server
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest import mock

from fwell import check, paths, prepare


class CheckCodepageTests(unittest.TestCase):
    def test_audit_codepage_check(self):
        from types import SimpleNamespace
        calls = []
        def run(command, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(stdout='')
        check.gpu_probe(run=run)
        check.port_probe(connect=lambda: True, run=run)
        self.assertEqual(len(calls), 2)
        for kwargs in calls:
            self.assertEqual(kwargs.get('errors'), 'replace')


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='test space ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'корень space'
        self.source = self.root / 'source'
        self.target = self.root / 'model'
        self.source.mkdir(parents=True)
        self.tools = self.root / 'terminal' / 'tools'
        self.tools.mkdir(parents=True)
        self.patch = mock.patch.object(paths, 'ROOT', self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.entries = []
        for key, name, content in [('trunk', 'trunk.gguf', b'trunk'), ('mtp', 'mtp.gguf', b'mtp'),
                                   ('draft_vocab_32768', 'draft_vocab_32768.bin', struct.pack('<2i', 0, 1)),
                                   ('bench_p1p5', 'run_5prompt_bench.py', b'benchmark')]:
            (self.source / name).write_bytes(content)
            self.entries.append({'id': key, 'file': name, 'size': len(content), 'sha256': hashlib.sha256(content).hexdigest(), 'url': 'https://example.org/' + name, 'license': 'test'})
        self.write_lock()
        scripts = {
            'qwen4_split_gguf.py': "from pathlib import Path\nimport sys\nPath(sys.argv[sys.argv.index('--out')+1]).write_bytes(b'split')\n",
            'iq_pack.py': "from pathlib import Path\nimport sys,json\np=Path(sys.argv[sys.argv.index('--out')+1])/'tokenizer'\np.mkdir(parents=True)\n(p/'vocab.json').write_text(json.dumps({'t'+str(i):i for i in range(98304)}),encoding='utf-8')\n",
            'make_profile.py': "from pathlib import Path\nimport sys\nPath(sys.argv[sys.argv.index('--out')+1]).write_bytes(b'profile')\n",
            'qwen4_mtp_rt.py': "from pathlib import Path\nimport sys\np=Path(sys.argv[sys.argv.index('--out')+1])\np.mkdir()\n(p/'data').write_bytes(b'mtp')\n",
        }
        for name, script in scripts.items():
            (self.tools / name).write_text(script, encoding='utf-8')

    def write_lock(self, derived=None):
        (self.root / 'models.lock.json').write_text(json.dumps({'schema': 1, 'inputs': self.entries, 'derived': derived or []}), encoding='utf-8')

    def run_prepare(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = prepare.prepare(self.source, self.target, yes_download=True, free_space=kwargs.pop('free_space', lambda p: 10**12), **kwargs)
        return code, output.getvalue()

    def test_audit_index_crlf_normalized(self):
        content = b'first\nsecond\n'
        self.write_lock([{'path': 'mtp/dense.txt', 'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()}])
        with (self.tools / 'qwen4_mtp_rt.py').open('a', encoding='utf-8') as script:
            script.write("(p/'dense.txt').write_bytes(b'first\\r\\nsecond\\r\\n')\n")
        self.assertEqual(self.run_prepare()[0], 0)
        self.assertEqual((self.target / 'mtp/dense.txt').read_bytes(), content)
        record = json.loads((self.target / 'prepared.json').read_text())
        self.assertEqual(record['outputs']['mtp/dense.txt'], {'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()})
        code, output = self.run_prepare()
        self.assertEqual(code, 0)
        self.assertIn('Already prepared and verified', output)

    def test_audit_index_different_words_fail(self):
        content = b'first\nsecond\n'
        self.write_lock([{'path': 'mtp/dense.txt', 'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()}])
        with (self.tools / 'qwen4_mtp_rt.py').open('a', encoding='utf-8') as script:
            script.write("(p/'dense.txt').write_bytes(b'first\\r\\nchange\\r\\n')\n")
        code, output = self.run_prepare()
        self.assertEqual(code, 6)
        self.assertIn('Derived file mismatch: mtp/dense.txt', output)

    def test_audit_index_binary_unchanged(self):
        content = b'first\r\nsecond\r\n'
        self.write_lock([{'path': 'mtp/data.bin', 'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()}])
        with (self.tools / 'qwen4_mtp_rt.py').open('a', encoding='utf-8') as script:
            script.write("(p/'data.bin').write_bytes(b'first\\r\\nsecond\\r\\n')\n")
        self.assertEqual(self.run_prepare()[0], 0)
        self.assertEqual((self.target / 'mtp/data.bin').read_bytes(), content)

    def test_audit_missing_root_and_early_space_probe(self):
        calls = []
        def absent(path):
            calls.append(path)
            self.assertLess(len(calls), 100, 'probe did not stop at root')
            return False
        with mock.patch.object(Path, 'exists', absent), mock.patch.object(prepare, 'digest') as hashing:
            code, output = self.run_prepare()
        self.assertEqual(code, 2)
        self.assertIn('Data directory drive or path does not exist: ' + str(self.target), output)
        hashing.assert_not_called()
        with mock.patch.object(prepare, 'digest') as hashing:
            self.assertEqual(self.run_prepare(free_space=lambda p: 0)[0], 4)
        hashing.assert_not_called()

    def test_audit_verified_rerun_restores_setting(self):
        self.assertEqual(self.run_prepare()[0], 0)
        (self.root / 'user/settings.json').unlink()
        code, output = self.run_prepare()
        self.assertEqual(code, 0)
        self.assertIn('Already prepared and verified', output)
        self.assertEqual(paths.data_dir(), self.target)

    def test_audit_partial_cleanup_before_space_and_invalid_target(self):
        partial = self.target / '.partial'
        partial.mkdir(parents=True)
        (partial / 'leftover').write_bytes(b'old')
        nested = self.target / 'keep/.partial'
        nested.mkdir(parents=True)
        def space(probe):
            self.assertFalse(partial.exists())
            self.assertTrue(nested.exists())
            return 0
        self.assertEqual(self.run_prepare(free_space=space)[0], 4)
        other = self.root / 'plain file'
        other.write_text('keep')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(prepare.prepare(self.source, other), 2)
        self.assertIn('not a folder', output.getvalue())
        with mock.patch.object(Path, 'mkdir', side_effect=PermissionError('cannot create')):
            code, output = self.run_prepare()
        self.assertEqual(code, 2)
        self.assertIn('cannot create', output)

        with mock.patch.object(Path, 'resolve', side_effect=PermissionError('cannot resolve target')):
            code, output = self.run_prepare()
        self.assertEqual(code, 2)
        self.assertIn('cannot resolve target', output)

    def test_audit_model_folder_update_without_conversion(self):
        self.assertEqual(self.run_prepare()[0], 0)
        before = json.loads((self.target / 'prepared.json').read_text())
        moved = self.root / 'moved source'
        self.source.rename(moved)
        self.source = moved
        with mock.patch.object(prepare.subprocess, 'Popen', side_effect=AssertionError('conversion started')):
            code, output = self.run_prepare()
        self.assertEqual(code, 0)
        self.assertIn('Model folder updated', output)
        after = json.loads((self.target / 'prepared.json').read_text())
        self.assertEqual(after['outputs'], before['outputs'])
        self.assertEqual(after['steps'], before['steps'])
        for key in ('trunk', 'mtp'):
            self.assertEqual(Path(after['inputs'][key]['path']).parent, moved)
        self.assertEqual(prepare.verify_prepared(self.target, True), [])
        self.assertEqual(paths.data_dir(), self.target)

    def test_audit_space_same_folder(self):
        self.assertEqual(self.run_prepare()[0], 0)
        code, output = self.run_prepare(free_space=lambda p: 0)
        self.assertEqual(code, 0)
        self.assertIn('Already prepared and verified', output)

    def test_audit_space_moved_folder(self):
        self.assertEqual(self.run_prepare()[0], 0)
        moved = self.root / 'moved source'
        self.source.rename(moved)
        self.source = moved
        code, output = self.run_prepare(free_space=lambda p: 0)
        self.assertEqual(code, 0)
        self.assertIn('Model folder updated', output)
        record = json.loads((self.target / 'prepared.json').read_text())
        for key in ('trunk', 'mtp'):
            self.assertEqual(Path(record['inputs'][key]['path']).parent, moved)

    def test_audit_space_unprepared_does_not_hash(self):
        with mock.patch.object(prepare, 'digest') as hashing:
            code, output = self.run_prepare(free_space=lambda p: 0)
        self.assertEqual(code, 4)
        self.assertIn('Insufficient disk space', output)
        hashing.assert_not_called()

    def test_audit_space_damaged_output_preserves_record(self):
        self.assertEqual(self.run_prepare()[0], 0)
        record_path = self.target / 'prepared.json'
        before = record_path.read_bytes()
        record = json.loads(before)
        (self.target / next(iter(record['outputs']))).write_bytes(b'damaged')
        code, output = self.run_prepare(free_space=lambda p: 0)
        self.assertEqual(code, 4)
        self.assertIn('Insufficient disk space', output)
        self.assertEqual(record_path.read_bytes(), before)

    def test_audit_check_missing_model_and_invalid_preparation(self):
        self.assertEqual(self.run_prepare()[0], 0)
        trunk = self.source / 'trunk.gguf'
        trunk.unlink()
        self.assertEqual(check.model_probe(self.target), [('FAIL', prepare.missing_model_message(trunk))])
        (self.target / 'prepared.json').write_text('{}')
        self.assertEqual(check.model_probe(self.target)[0][0], 'FAIL')
        (self.target / 'prepared.json').unlink()
        self.assertEqual(check.model_probe(self.target), [('INFO', 'not prepared yet, run Prepare-Model.cmd')])

    @unittest.skipUnless(os.name == 'nt', 'Windows junctions')
    def test_audit_partial_junction_does_not_delete_destination(self):
        import subprocess
        self.target.mkdir()
        outside = self.root / 'keep'
        outside.mkdir()
        marker = outside / 'marker'
        marker.write_text('keep')
        partial = self.target / '.partial'
        result = subprocess.run([os.environ.get('COMSPEC', 'cmd.exe'), '/c', 'mklink', '/J', str(partial), str(outside)], capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.run_prepare(free_space=lambda p: 0)[0], 4)
        self.assertEqual(marker.read_text(), 'keep')
        self.assertFalse(partial.exists())

    def test_missing_size_and_hash(self):
        p = self.source / 'trunk.gguf'
        p.unlink()
        code, out = self.run_prepare()
        self.assertEqual(code, 2)
        self.assertIn('trunk.gguf', out)
        self.assertIn('https://example.org/trunk.gguf', out)
        p.write_bytes(b'bad')
        self.assertEqual(self.run_prepare()[0], 3)
        p.write_bytes(b'wrong')
        self.assertEqual(self.run_prepare()[0], 3)
        self.assertFalse(self.target.exists())

    def test_disk_and_failing_step(self):
        self.assertEqual(self.run_prepare(free_space=lambda p: 0)[0], 4)
        (self.tools / 'qwen4_split_gguf.py').write_text("print('failure detail')\nraise SystemExit(7)\n")
        code, out = self.run_prepare()
        self.assertEqual(code, 5)
        self.assertIn('failure detail', out)
        self.assertIn('exit code 7', out)
        self.assertIn('failure detail', (self.target / 'prepare.log').read_text())

    def test_interrupt_terminates_sleeping_child(self):
        (self.tools / 'qwen4_split_gguf.py').write_text("import time\ntime.sleep(0.5)\nprint('awake', flush=True)\ntime.sleep(30)\n")
        timer = threading.Timer(0.2, _thread.interrupt_main)
        timer.start()
        try:
            self.assertEqual(self.run_prepare()[0], 130)
        finally:
            timer.cancel()
            timer.join()
        self.assertEqual((self.source / 'trunk.gguf').read_bytes(), b'trunk')
        self.assertFalse((self.target / 'prepared.json').exists())

    def test_success_noop_and_leftover(self):
        before = {p.name: p.read_bytes() for p in self.source.iterdir()}
        (self.target / '.partial').mkdir(parents=True)
        (self.target / '.partial' / 'old').write_text('old')
        old_cwd = Path.cwd()
        try:
            os.chdir(self.root)
            self.assertEqual(self.run_prepare()[0], 0)
        finally:
            os.chdir(old_cwd)
        self.assertFalse((self.target / '.partial').exists())
        self.assertEqual(prepare.verify_prepared(self.target, True), [])
        stamp = (self.target / 'prepared.json').stat().st_mtime_ns
        self.assertIn('Already prepared', self.run_prepare()[1])
        self.assertEqual(stamp, (self.target / 'prepared.json').stat().st_mtime_ns)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.source.iterdir()})
        (self.source / 'trunk.gguf').write_bytes(b'other')
        self.assertTrue(prepare.verify_prepared(self.target))

    def test_bad_download(self):
        (self.source / 'run_5prompt_bench.py').unlink()
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(self.source))
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        (self.source / 'bad').write_bytes(b'bad')
        self.entries[-1]['url'] = f'http://127.0.0.1:{server.server_port}/bad'
        self.write_lock()
        self.assertEqual(self.run_prepare(allow_http=True)[0], 3)
        self.assertFalse((self.target / '.partial' / 'run_5prompt_bench.py.part').exists())

    def test_vocab_and_derived_mismatch(self):
        p = self.root / 'vocab.bin'
        p.write_bytes(struct.pack('<2i', 1, 1))
        self.assertFalse(prepare.validate_vocab(p, 2, 4))
        self.assertFalse(prepare.validate_vocab(p, 3, 4))
        self.assertEqual(prepare.build_vocab([0], {'Ġa': 1, 'é': 2, 'x': 3}, 3), [0, 1, 3])
        self.write_lock([{'path': 'start.bin', 'sha256': '0' * 64, 'size': None}])
        self.assertEqual(self.run_prepare()[0], 6)
        self.assertFalse((self.target / 'prepared.json').exists())

    def test_check_probes(self):
        self.assertEqual(check.windows_probe('Windows', 'AMD64', '10')[0][0], 'OK')
        self.assertEqual(check.cpu_probe('CPU', True)[0][0], 'OK')
        self.assertEqual(check.ram_probe((32 * 1024**3, 20 * 1024**3))[0][0], 'WARN')
        result = type('Result', (), {'stdout': 'Other GPU, 1, 11000, 9000\n'})()
        self.assertIn('untested hardware', check.gpu_probe(lambda *a, **k: result)[0][1])
        self.assertEqual(check.port_probe(lambda: False)[0][0], 'OK')
        self.assertEqual(check.engines_probe(self.root)[0][0], 'FAIL')
        self.assertTrue(all(row[0] == 'FAIL' for row in check.dll_probe(self.root)))
        self.assertEqual(check.model_probe(self.target)[0][0], 'INFO')


if __name__ == '__main__':
    unittest.main()
