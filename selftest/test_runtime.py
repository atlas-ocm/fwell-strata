import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import urllib.request

from fwell import runtime


FAKE_SERVER = r'''
import argparse, json, os, signal, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
p = argparse.ArgumentParser()
for option in ('engine', 'config', 'host', 'port'):
    p.add_argument('--' + option)
p.add_argument('--no-api-key', action='store_true')
p.add_argument('--offline', action='store_true')
a = p.parse_args()
config = json.load(open(a.config, encoding='utf-8'))
if os.environ.get('FAKE_EXIT'):
    open(config['log'], 'w').write('engine failure detail\n')
    print('server failure detail', flush=True)
    sys.exit(7)
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])
open(os.path.join(os.path.dirname(a.config), 'child.json'), 'w').write(json.dumps({'pid': child.pid, 'inherited': os.environ.get('STRATA_INHERITED')}))
signal.signal(signal.SIGBREAK, lambda *args: sys.exit(0))
started = time.monotonic()
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({'status': 'ok', 'loaded': time.monotonic() - started > .3}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
    def log_message(self, *args): pass
HTTPServer((a.host, int(a.port)), Handler).serve_forever()
'''


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class RuntimeTests(unittest.TestCase):
    def test_audit_memory_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'engine.log'
            unknown = {'expert_source': None, 'gpu_slots': None}
            self.assertEqual(runtime.memory_mode(log), unknown)
            for content, expected in [('', None), ('strata generate: experts via mmap\n', 'files'),
                    ('strata generate: not enough RAM for the expert arena\n', 'files'),
                    ('strata generate: expert arena: cudaHostRegister PORTABLE ok\n', 'ram'),
                    ('experts via mmap\nstrata generate: expert arena: cudaHostRegister\n', 'files')]:
                log.write_text(content, encoding='utf-8')
                self.assertEqual(runtime.memory_mode(log), {'expert_source': expected, 'gpu_slots': None})
            log.write_bytes(b'expert cache 12 slots\ninvalid \xff\nexpert cache 3660 slots\n')
            self.assertEqual(runtime.memory_mode(log), {'expert_source': None, 'gpu_slots': 3660})

    def test_audit_memory_start_warning(self):
        import contextlib
        import io
        from unittest.mock import patch
        from fwell import start
        warning = 'Warning: not enough free RAM. Part of the model is read from disk, so answers are slower. Close other programs and start again.'
        with patch.object(start, 'Server') as factory, contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()):
            server = factory.return_value.__enter__.return_value
            server.config = {'model_name': 'model'}
            server.url = 'http://localhost'
            server.memory = {'expert_source': 'files', 'gpu_slots': 42}
            server.process.poll.return_value = 1
            self.assertEqual(start.main([]), 3)
        lines = output.getvalue().splitlines()
        self.assertEqual(lines[lines.index('Ready: http://localhost/v1') + 1], warning)
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='fwell тест ')
        self.root = Path(self.temp.name)
        self.data = self.root / 'данные'
        self.data.mkdir()
        for directory in ('bin', 'profiles', 'python', 'terminal/serve'):
            (self.root / directory).mkdir(parents=True)
        source = Path(__file__).resolve().parents[1]
        for name in ('coding', 'bench-p3', 'hybrid'):
            shutil.copyfile(source / 'profiles' / (name + '.json'), self.root / 'profiles' / (name + '.json'))
        self.engines = {}
        for name in ('default', 'hybrid'):
            exe = self.root / 'bin' / (name + '.exe')
            exe.write_bytes(name.encode())
            self.engines[name] = {'exe': exe.name, 'sha256': digest(exe)}
        self.write_engines()
        (self.root / 'original trunk.gguf').write_bytes(b'trunk')
        outputs = {}
        for size in (32768, 98304):
            vocab = self.data / f'draft_vocab_{size}.bin'
            vocab.write_bytes(bytes(4 * size))
            outputs[vocab.name] = {'size': vocab.stat().st_size, 'sha256': digest(vocab)}
        (self.data / 'prepared.json').write_text(json.dumps({'inputs': {'trunk': {'path': str(self.root / 'original trunk.gguf')}}, 'outputs': outputs}), encoding='utf-8')
        (self.data / 'start.bin').write_bytes(b'original profile')
        (self.root / 'terminal/serve/server.py').write_text(FAKE_SERVER, encoding='utf-8')
        self.paths = types.ModuleType('fwell.paths')
        self.paths.ROOT = self.root
        self.paths.data_dir = lambda: self.data
        self.previous = sys.modules.get('fwell.paths')
        sys.modules['fwell.paths'] = self.paths
        import fwell
        self.previous_attr = getattr(fwell, 'paths', None)
        fwell.paths = self.paths
        if os.name == 'nt':
            shutil.copyfile(sys.executable, self.root / 'python/python.exe')
            dll = Path(sys.base_prefix) / f'python{sys.version_info.major}{sys.version_info.minor}.dll'
            shutil.copyfile(dll, self.root / 'python' / dll.name)
            (self.root / 'python' / f'python{sys.version_info.major}{sys.version_info.minor}._pth').write_text(str(Path(sys.base_prefix) / 'Lib') + '\n' + str(Path(sys.base_prefix) / 'DLLs') + '\n', encoding='utf-8')

    def tearDown(self):
        import fwell
        if self.previous is None:
            sys.modules.pop('fwell.paths', None)
        else:
            sys.modules['fwell.paths'] = self.previous
        if self.previous_attr is None:
            del fwell.paths
        else:
            fwell.paths = self.previous_attr
        self.temp.cleanup()

    def write_engines(self):
        (self.root / 'bin/engines.json').write_text(json.dumps(self.engines), encoding='utf-8')

    def port(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            return sock.getsockname()[1]

    def server(self, port=None):
        return runtime.Server('default', 'coding', self.root / 'run', port or self.port(), timeout=10)

    def test_audit_missing_model_precedes_startup(self):
        from unittest.mock import patch
        model = self.root / 'original trunk.gguf'
        model.unlink()
        with patch.object(runtime.subprocess, 'Popen') as process:
            with self.assertRaises(runtime.ServerError) as caught:
                self.server().__enter__()
        self.assertEqual(str(caught.exception), f'Model file is missing: {model}. Put it back or run Prepare-Model.cmd with its new folder')
        process.assert_not_called()
        self.assertFalse((self.root / 'run').exists())

    def test_audit_loading_interrupt(self):
        import contextlib
        import io
        from unittest.mock import patch
        from fwell import start
        with patch.object(start, 'Server') as server, contextlib.redirect_stderr(io.StringIO()) as output:
            server.return_value.__enter__.side_effect = KeyboardInterrupt
            self.assertEqual(start.main([]), 130)
        self.assertEqual(output.getvalue().strip(), 'Interrupted while loading')

    def test_audit_launchers_preserve_caller_directory(self):
        import re
        source = Path(__file__).resolve().parents[1]
        for launcher in (source / 'launchers').glob('*.cmd'):
            self.assertIsNone(re.search(r'(?im)^\s*(?:pushd|popd|cd|chdir)\b', launcher.read_text(encoding='utf-8')))
        if os.name != 'nt':
            from fwell import prepare
            from unittest.mock import patch
            import contextlib, io
            previous = Path.cwd()
            try:
                os.chdir(self.root)
                target = self.root / 'relative data'
                target.write_text('plain file')
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(prepare.prepare('source', 'relative data'), 2)
                self.assertIn(str(target), output.getvalue())
            finally:
                os.chdir(previous)
            return
        shutil.copytree(source / 'fwell', self.root / 'fwell', ignore=shutil.ignore_patterns('__pycache__'))
        pth = self.root / 'python' / f'python{sys.version_info.major}{sys.version_info.minor}._pth'
        with pth.open('a', encoding='utf-8') as stream:
            stream.write(str(self.root) + '\n')
        launcher = self.root / 'Prepare-Model.cmd'
        shutil.copyfile(source / 'launchers/Prepare-Model.cmd', launcher)
        caller = self.root / 'caller'
        caller.mkdir()
        (caller / 'relative data').write_text('plain file')
        result = subprocess.run([os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', r'..\Prepare-Model.cmd', 'source', '--data-dir', 'relative data'], cwd=caller, env=dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1'), capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=10)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(str(caller / 'relative data'), result.stdout)

    def test_profiles_and_rendering(self):
        coding = runtime.load_profile('coding', 'default')
        bench = runtime.load_profile('bench-p3', 'default')
        hybrid = runtime.load_profile('coding', 'hybrid')
        overlay = json.loads((self.root / 'profiles/hybrid.json').read_text(encoding='utf-8'))['env']
        self.assertEqual(hybrid, {**coding, 'env': {**coding['env'], **overlay}})
        for profile, context, vram, vocab, tail in ((coding, '262144', '384', '32768', ['--kv-grow']), (bench, '98304', '160', '98304', ['--kv-resident', '8192'])):
            config = runtime.render_config(profile, 'default', self.data, self.root / 'run', 1234)
            args = config['args']
            self.assertEqual(args[args.index('--max-context') + 1], context)
            self.assertEqual(args[args.index('--vram-reserve-mib') + 1], vram)
            self.assertEqual(args[args.index('--mtp-draft-vocab') + 1], str(self.data / f'draft_vocab_{vocab}.bin'))
            self.assertEqual(args[args.index('--ple-gguf') + 1], str(self.root / 'original trunk.gguf'))
            self.assertEqual(args[-len(tail):], tail)
            self.assertNotIn('${', json.dumps(config))
        coding['args'].append('${MISSING}')
        with self.assertRaisesRegex(runtime.ServerError, 'Unresolved token'):
            runtime.render_config(coding, 'default', self.data, self.root / 'run', 1234)
        self.assertEqual(runtime.build_command(self.root, self.root / 'config', 1234)[-5:], ['--host', '127.0.0.1', '--port', '1234', '--no-api-key', '--offline'][-5:])

    def test_unknown_and_missing_names(self):
        with self.assertRaisesRegex(runtime.ServerError, 'coding, bench-p3'):
            runtime.load_profile('other', 'default')
        with self.assertRaisesRegex(runtime.ServerError, 'default, hybrid'):
            runtime.load_profile('coding', 'other')
        del self.engines['hybrid']
        self.write_engines()
        with self.assertRaisesRegex(runtime.ServerError, 'not included'):
            runtime.load_profile('coding', 'hybrid')

    def test_validation(self):
        self.engines['default']['sha256'] = 'bad'
        self.write_engines()
        with self.assertRaisesRegex(runtime.ServerError, 'Engine.*SHA-256'):
            self.server().__enter__()
        self.engines['default']['sha256'] = digest(self.root / 'bin/default.exe')
        self.write_engines()
        vocab = self.data / 'draft_vocab_32768.bin'
        vocab.write_bytes(b'bad')
        with self.assertRaisesRegex(runtime.ServerError, 'incorrect size'):
            self.server().__enter__()
        vocab.write_bytes(b'x' * (4 * 32768))
        with self.assertRaisesRegex(runtime.ServerError, 'SHA-256 mismatch'):
            self.server().__enter__()

    def test_busy_port_is_untouched(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'alive')
            def log_message(self, *args): pass
        with http.server.HTTPServer(('127.0.0.1', 0), Handler) as owner:
            thread = threading.Thread(target=owner.serve_forever, daemon=True)
            thread.start()
            try:
                port = owner.server_port
                with self.assertRaisesRegex(runtime.ServerError, str(port)):
                    self.server(port).__enter__()
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/') as response:
                    self.assertEqual(response.read(), b'alive')
            finally:
                owner.shutdown()
                thread.join()

    @unittest.skipUnless(os.name == 'nt', 'Windows job objects required')
    def test_ready_and_stop(self):
        os.environ['STRATA_INHERITED'] = 'must disappear'
        self.addCleanup(os.environ.pop, 'STRATA_INHERITED', None)
        server = self.server()
        with server:
            details = json.loads((self.root / 'run/child.json').read_text())
            self.assertIsNone(details['inherited'])
            self.assertEqual((self.root / 'run/expert-profile.bin').read_bytes(), b'original profile')
            (self.root / 'run/expert-profile.bin').write_bytes(b'changed')
        self.assertEqual((self.data / 'start.bin').read_bytes(), b'original profile')
        self.assertTrue(runtime._port_free(server.port))
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x1000, False, details['pid'])
        if handle:
            code = wintypes.DWORD()
            kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            self.assertTrue(kernel.GetExitCodeProcess(handle, ctypes.byref(code)))
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle(handle)
            self.assertNotEqual(code.value, 259)

    @unittest.skipUnless(os.name == 'nt', 'Windows job objects required')
    def test_early_exit_reports_logs(self):
        os.environ['FAKE_EXIT'] = '1'
        self.addCleanup(os.environ.pop, 'FAKE_EXIT', None)
        with self.assertRaisesRegex(runtime.ServerError, '(?s)engine failure detail.*server failure detail'):
            self.server().__enter__()


if __name__ == '__main__':
    unittest.main()
