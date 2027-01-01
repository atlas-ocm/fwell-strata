import hashlib
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
import uuid
import venv
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('fwell_package', ROOT / 'packaging/package.py')
package = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(package)
CUDA = ('cudart64_12.dll', 'cublas64_12.dll', 'cublasLt64_12.dll')
CRT = ('msvcp140.dll', 'msvcp140_atomic_wait.dll', 'vcruntime140.dll', 'vcruntime140_1.dll')
MODULES = {'Check': 'check', 'Prepare-Model': 'prepare', 'Start': 'start',
           'Bench': 'bench', 'Verify-Results': 'results'}


@contextmanager
def temporary_directory(prefix):
    # Use inherited workspace permissions; Python's Windows mode=0700 temp
    # directories cannot be reopened by a restricted execution token.
    path = ROOT / (prefix + uuid.uuid4().hex)
    path.mkdir()
    try:
        yield path
    finally:
        if path.resolve().parent != ROOT.resolve() or path.is_symlink():
            raise ValueError('Temporary directory escaped workspace')
        def writable_retry(function, name, error):
            os.chmod(name, 0o777)
            function(name)
        shutil.rmtree(path, onexc=writable_retry)


class RepositoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        fixture = cls('runTest')
        fixture.initialize()
        cls.fixture = fixture
        cls.addClassCleanup(fixture.doCleanups)

    def setUp(self):
        self.temp = temporary_directory('fwell case ')
        self.base = self.temp.__enter__()
        self.addCleanup(self.temp.__exit__, None, None, None)
        shutil.copytree(self.fixture.base, self.base, dirs_exist_ok=True)
        self.repo = self.base / 'repository with spaces'
        for name in ('cuda', 'crt', 'wheels', 'licenses'):
            setattr(self, name, self.base / name)
        self.embed = self.base / 'python-3.12-embed.zip'
        self.wheel = self.wheels / 'example-1.0-py3-none-any.whl'
        self.paths = self.fixture.paths
        self.excluded = self.fixture.excluded

    def initialize(self):
        self.temp = temporary_directory('fwell build ')
        self.base = self.temp.__enter__()
        self.addCleanup(self.temp.__exit__, None, None, None)
        self.repo = self.base / 'repository with spaces'
        self.repo.mkdir()
        self.paths = [
            'fwell/__init__.py', 'profiles/coding.json', 'models.lock.json',
            *('launchers/' + name + '.cmd' for name in MODULES),
            'terminal/serve/server.py', 'terminal/strata_control/control.py',
            'terminal/strata_cli/cli.py', 'terminal/tools/convert.py',
            'terminal/ref/ref.txt', 'terminal/setup.py', 'terminal/requirements.txt',
            'terminal/data/tokenizer.json', 'engine/third_party/strata-gguf-py/gguf.py',
            'engine/third_party/example/LICENSE.txt', 'engine/third_party/example/NOTICE',
            'notices/notice.txt', 'LICENSES/license.txt', 'LICENSE', 'README.md',
            'UPSTREAM.md', 'THIRD_PARTY_NOTICES.md', 'docs/QUICKSTART.md', 'docs/BENCHMARKS.md',
            'patches/hybrid/0001-up32.patch', 'docs/BUILD.md']
        for name in self.paths:
            self.put(name, b'{}\n' if name.endswith('.json') else b'fixture\n')
        self.excluded = ['terminal/serve/test_server.py', 'terminal/serve/fixtures/data.txt',
                         'terminal/serve/tests/hidden.py', 'terminal/tools/test_tool.py',
                         'terminal/data/weights.bin', 'terminal/ref/__pycache__/x.pyc',
                         'fwell/nested/not_allowed.py']
        for name in self.excluded:
            self.put(name, b'excluded')
        self.put('packaging/allowlist.json', (ROOT / 'packaging/allowlist.json').read_bytes())
        self.put('Build.ps1', (ROOT / 'Build.ps1').read_bytes())
        self.git('init', '-q')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'core.autocrlf', 'false')
        self.commit()
        self.cuda = self.base / 'cuda'
        self.crt = self.base / 'crt'
        self.wheels = self.base / 'wheels'
        self.licenses = self.base / 'licenses'
        for folder in (self.cuda, self.crt, self.wheels, self.licenses):
            folder.mkdir()
        for name in CUDA:
            (self.cuda / name).write_bytes(b'fake CUDA DLL')
        for name in CRT:
            (self.crt / name).write_bytes(b'fake CRT DLL')
        (self.cuda / 'not-shipped.dll').write_bytes(b'not shipped')
        (self.licenses / 'python.txt').write_bytes(b'Python license')
        self.embed = self.base / 'python-3.12-embed.zip'
        self.zip(self.embed, {'python.exe': b'fake python', 'python312.zip': b'fake library',
                              'python312._pth': b'old contents'})
        self.wheel = self.wheels / 'example-1.0-py3-none-any.whl'
        self.zip(self.wheel, {'example/__init__.py': b'# library', 'tests/test_x.py': b'excluded',
                              'example/__pycache__/x.pyc': b'excluded'})
        for variant in ('default', 'hybrid'):
            exe = self.base / (variant + '.exe')
            exe.write_bytes(b'fake engine ' + variant.encode())
            info = {'variant': variant, 'commit': self.git('rev-parse', 'HEAD'),
                    'tree': self.git('rev-parse', 'HEAD^{tree}'), 'exe_sha256': package.digest(exe)}
            (self.base / (variant + '.json')).write_text(json.dumps(info), encoding='utf-8')

    def put(self, name, data):
        target = self.repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args],
                                       stderr=subprocess.STDOUT).decode().strip()

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'fixture')

    @staticmethod
    def zip(path, entries):
        with zipfile.ZipFile(path, 'w') as archive:
            for name, data in entries.items():
                archive.writestr(name, data)

    def run_package(self, out='output', hybrid=True, extra=(), success=True):
        args = [sys.executable, '-B', str(ROOT / 'packaging/package.py'),
                '--repo', str(self.repo), '--version', 'v0.1.0-alpha',
                '--default-exe', str(self.base / 'default.exe'),
                '--default-info', str(self.base / 'default.json'),
                '--cuda-bin', str(self.cuda), '--crt-dir', str(self.crt),
                '--python-embed', str(self.embed), '--wheels', str(self.wheels),
                '--licenses', str(self.licenses), '--out', str(self.base / out)]
        if hybrid:
            args += ['--hybrid-exe', str(self.base / 'hybrid.exe'),
                     '--hybrid-info', str(self.base / 'hybrid.json')]
        result = subprocess.run(args + list(extra), capture_output=True, text=True,
                                encoding='utf-8', errors='replace')
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def archive(self, out='output'):
        return self.base / out / 'fwell-strata-v0.1.0-alpha-windows-x64-sm61.zip'

    def modify_info(self, variant, **values):
        path = self.base / (variant + '.json')
        info = json.loads(path.read_text())
        info.update(values)
        path.write_text(json.dumps(info), encoding='utf-8')


class PackagingTests(RepositoryTest):
    def test_audit_package_terminal_data(self):
        excluded = ('terminal/data/extra.gguf', 'terminal/data/draft_vocab.bin',
                    'terminal/data/sub/text.txt')
        for name in excluded:
            self.put(name, b'excluded')
        self.commit()
        for variant in ('default', 'hybrid'):
            self.modify_info(variant, commit=self.git('rev-parse', 'HEAD'))
        self.run_package()
        with zipfile.ZipFile(self.archive()) as archive:
            self.assertIn('terminal/data/tokenizer.json', archive.namelist())
            for name in excluded:
                self.assertNotIn(name, archive.namelist())

    def test_audit_package_license_crlf(self):
        (self.licenses / 'license.txt').write_bytes(b'fixture\r\n')
        self.run_package()
        with zipfile.ZipFile(self.archive()) as archive:
            self.assertEqual(archive.read('LICENSES/license.txt'), b'fixture\n')
            self.assertEqual(archive.read('LICENSES/python.txt'), b'Python license')

    def test_audit_package_license_collision(self):
        (self.licenses / 'license.txt').write_bytes(b'different\n')
        self.assertIn('License collision', self.run_package(success=False).stderr)

    def test_audit_archive_line_endings(self):
        self.put('.gitattributes', b'*.cmd text eol=crlf\n*.py text eol=lf\n')
        self.commit()
        for variant in ('default', 'hybrid'):
            self.modify_info(variant, commit=self.git('rev-parse', 'HEAD'), tree=self.git('rev-parse', 'HEAD^{tree}'))
        self.git('config', 'core.autocrlf', 'false')
        self.run_package('lf')
        self.git('config', 'core.autocrlf', 'true')
        self.run_package('crlf')
        self.assertEqual(self.archive('lf').read_bytes(), self.archive('crlf').read_bytes())
        with zipfile.ZipFile(self.archive('lf')) as archive:
            self.assertEqual(archive.read('fwell/__init__.py'), b'fixture\n')
            self.assertEqual(archive.read('Check.cmd'), b'fixture\r\n')

    def test_audit_reject_selected_gitlink_and_symlink(self):
        self.git('config', 'core.symlinks', 'false')
        for mode in ('120000', '160000'):
            obj = self.git('rev-parse', 'HEAD') if mode == '160000' else self.git('hash-object', '-w', 'README.md')
            self.git('update-index', '--add', '--cacheinfo', mode, obj, 'fwell/link.py')
            self.git('commit', '-qm', 'special entry')
            if mode == '120000':
                self.put('fwell/link.py', (self.repo / 'README.md').read_bytes())
            else:
                (self.repo / 'fwell/link.py').mkdir()
            result = self.run_package('special' + mode, success=False)
            self.assertIn('Not a regular repository file', result.stderr)
            if mode == '120000':
                (self.repo / 'fwell/link.py').unlink()
            else:
                (self.repo / 'fwell/link.py').rmdir()
            self.git('update-index', '--force-remove', 'fwell/link.py')
            self.git('commit', '-qm', 'remove entry')

    def test_audit_tokens(self):
        path = self.base / 'tokens'
        path.mkdir()
        sample = path / 'sample'
        for prefix in ('sk-' + 'proj-', 'sk-' + 'ant-'):
            for encoding in ('ascii', 'utf-16le'):
                sample.write_bytes((prefix + 'a' * 20).encode(encoding))
                with self.assertRaisesRegex(ValueError, 'access token'):
                    package.scan(path, [], [])
        for prefix in ('task-', 'disk-'):
            sample.write_bytes((prefix + 'a' * 24).encode())
            package.scan(path, [], [])

    def test_audit_imported_dlls(self):
        self.modify_info('default', imported_dlls=['KERNEL32.DLL', 'API-MS-WIN-test.dll', CUDA[0].upper()])
        self.run_package('dll-ok')
        self.modify_info('hybrid', imported_dlls=['Missing.dll'])
        self.assertIn('Missing runtime DLL: Missing.dll', self.run_package('dll-bad', success=False).stderr)

    def test_exact_contents_manifest_and_metadata(self):
        self.run_package()
        with zipfile.ZipFile(self.archive()) as archive:
            expected = {Path(p).name if p.startswith('launchers/') else p for p in self.paths}
            expected.update('bin/' + n for n in CUDA + CRT)
            expected.update({'bin/strata-default.exe', 'bin/strata-hybrid.exe', 'bin/engines.json',
                             'python/python.exe', 'python/python312.zip', 'python/python312._pth',
                             'python/Lib/site-packages/example/__init__.py', 'LICENSES/python.txt',
                             'BUILD-ID.json', 'MANIFEST.sha256'})
            self.assertEqual(set(archive.namelist()), expected)
            self.assertEqual(archive.namelist(), sorted(expected))
            for entry in archive.infolist():
                self.assertEqual(entry.date_time, (2026, 1, 1, 0, 0, 0))
                self.assertEqual(entry.compress_type, zipfile.ZIP_DEFLATED)
            manifest = archive.read('MANIFEST.sha256').decode().splitlines()
            self.assertEqual([line.split('  ', 1)[1] for line in manifest],
                             sorted(expected - {'MANIFEST.sha256'}))
            for line in manifest:
                sha, name = line.split('  ', 1)
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), sha)
            self.assertEqual(archive.read('python/python312._pth'),
                             b'python312.zip\n.\nLib\\site-packages\n..\n')
            engines = json.loads(archive.read('bin/engines.json'))
            self.assertEqual(set(engines), {'default', 'hybrid'})
            internal = json.loads(archive.read('BUILD-ID.json'))
        external = json.loads((self.base / 'output/build-info.json').read_text())
        self.assertEqual(external.pop('package')['sha256'], package.digest(self.archive()))
        self.assertEqual(external, internal)
        self.assertEqual(internal['profiles'], ['coding'])
        self.assertEqual(set(internal['dlls']), set(CUDA + CRT))

    def test_deterministic_zip(self):
        self.run_package('one')
        self.run_package('two')
        self.assertEqual(self.archive('one').read_bytes(), self.archive('two').read_bytes())

    def test_unmatched_pattern(self):
        path = self.repo / 'packaging/allowlist.json'
        allow = json.loads(path.read_text())
        allow['patterns'].append('missing/**')
        path.write_text(json.dumps(allow), encoding='utf-8')
        self.commit()
        result = self.run_package(success=False)
        self.assertIn('Unmatched allowlist pattern', result.stderr)

    def test_ignored_untracked_file_is_not_shipped(self):
        (self.repo / '.git/info/exclude').write_text('fwell/untracked.py\n', encoding='utf-8')
        self.put('fwell/untracked.py', b'untracked')
        self.run_package()
        with zipfile.ZipFile(self.archive()) as archive:
            self.assertNotIn('fwell/untracked.py', archive.namelist())

    def test_dirty_head_refused(self):
        self.put('README.md', b'dirty')
        self.assertIn('dirty', self.run_package(success=False).stderr)
        self.assertFalse((self.base / 'output').exists())

    def test_untracked_dirty_refused(self):
        self.put('fwell/untracked.py', b'untracked')
        self.assertIn('dirty', self.run_package(success=False).stderr)

    def test_wrong_exe_hash(self):
        (self.base / 'default.exe').write_bytes(b'changed')
        self.assertIn('metadata mismatch', self.run_package(success=False).stderr)

    def test_commit_mismatch(self):
        self.modify_info('hybrid', commit='0' * 40)
        self.assertIn('metadata mismatch', self.run_package(success=False).stderr)

    def test_default_only(self):
        self.run_package(hybrid=False)
        with zipfile.ZipFile(self.archive()) as archive:
            self.assertNotIn('bin/strata-hybrid.exe', archive.namelist())
            self.assertEqual(set(json.loads(archive.read('bin/engines.json'))), {'default'})
            self.assertEqual(set(json.loads(archive.read('BUILD-ID.json'))['variants']), {'default'})

    def test_missing_dll(self):
        (self.cuda / CUDA[0]).unlink()
        self.run_package(success=False)

    def test_forbidden_ascii_and_utf16(self):
        for index, encoding in enumerate(('ascii', 'utf-16le')):
            self.zip(self.wheel, {'example/config.txt': 'SECRET machine'.encode(encoding)})
            result = self.run_package('forbidden' + str(index), extra=('--forbid', 'secret'), success=False)
            self.assertIn('Forbidden content', result.stderr)

    def test_default_scan_patterns(self):
        for index, value in enumerate(('C:\\Users\\Someone\\file', 'ghp_' + 'a' * 20,
                                       'github_pat_' + 'A' * 20, 'hf_' + '9' * 20,
                                       'sk-' + 'b' * 20, '-----BEGIN RSA PRIVATE KEY-----')):
            path = self.base / ('scan' + str(index))
            path.mkdir()
            (path / 'config.txt').write_bytes(value.encode('utf-16le'))
            with self.assertRaisesRegex(ValueError, 'Forbidden content'):
                package.scan(path, [], [])

    def test_chunk_boundary_and_vendor_rules(self):
        for encoding in ('ascii', 'utf-16le'):
            path = self.base / ('border-' + encoding)
            path.mkdir()
            (path / 'sample').write_bytes(b'x' * (8 * 1024 * 1024 - 3) + 'secret'.encode(encoding))
            with self.assertRaisesRegex(ValueError, 'secret'):
                package.scan(path, ['secret'], [])
        (self.cuda / CUDA[0]).write_bytes(b'ghp_' + b'a' * 20)
        result = self.run_package('vendor')
        self.assertIn('vendor files', result.stdout)
        (self.cuda / CUDA[0]).write_bytes(b'forbidden-value')
        self.assertIn('forbidden-value', self.run_package('vendor-forbid', extra=('--forbid', 'forbidden-value'), success=False).stderr)
        self.put('README.md', b'ghp_' + b'a' * 20)
        self.commit()
        for variant in ('default', 'hybrid'):
            self.modify_info(variant, commit=self.git('rev-parse', 'HEAD'))
        self.assertIn('access token', self.run_package('repo-token', success=False).stderr)

    def test_compress_level(self):
        self.run_package(extra=('--compress-level', '1', '--compress-level', '3'))
        info = json.loads((self.base / 'output/build-info.json').read_text())
        self.assertEqual(info['compress_level'], 3)

    def test_private_filenames_refused(self):
        for index, name in enumerate(('.env', '.git', '.claude', 'debug.pdb', 'model.gguf')):
            self.zip(self.wheel, {'example/' + name: b'x'})
            self.assertIn('filename', self.run_package('name' + str(index), success=False).stderr)

    def test_zip_slip_refused(self):
        for index, name in enumerate(('../escape.txt', '/absolute.txt', 'C:/escape.txt',
                                     '..\\escape.txt')):
            self.zip(self.embed, {name: b'escape'})
            self.assertIn('Unsafe ZIP', self.run_package('slip' + str(index), success=False).stderr)
        self.assertFalse((self.base / 'escape.txt').exists())

    def test_exact_third_party_exception(self):
        path = self.base / 'exception'
        path.mkdir()
        (path / 'config.txt').write_bytes(b'ghp_' + b'a' * 20)
        exceptions = [{'path': 'config.txt', 'pattern': 'access token',
                       'reason': 'Synthetic documentation example'}]
        from contextlib import redirect_stdout
        from io import StringIO
        output = StringIO()
        with redirect_stdout(output):
            package.scan(path, [], exceptions, {'config.txt'})
        self.assertIn('Accepted:', output.getvalue())
        (path / 'config.txt').rename(path / 'other.txt')
        with self.assertRaises(ValueError):
            package.scan(path, [], exceptions, {'other.txt'})


@unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell is required')
class BuildTests(RepositoryTest):
    def powershell(self, *args):
        return subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', *args],
                              capture_output=True, text=True, errors='replace')

    def test_audit_private_identifiers(self):
        script = ("$t=$null;$e=$null;$a=[System.Management.Automation.Language.Parser]::ParseFile($env:FWELL_TEST_SCRIPT,[ref]$t,[ref]$e);"
                  "$f=$a.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Test-PrivateIdentifiers'},$true);"
                  "Invoke-Expression $f.Extent.Text;"
                  "foreach($s in @('cudaPeekAtLastError','C:\\Users\\Atlas\\x','/Atlas/')) {"
                  "foreach($enc in @([Text.Encoding]::ASCII,[Text.Encoding]::Unicode)) {"
                  "[int](Test-PrivateIdentifiers ($enc.GetBytes($s)) @() @('Atlas')) }}")
        env = dict(os.environ, FWELL_TEST_SCRIPT=str(self.repo / 'Build.ps1'))
        result = subprocess.run(['powershell.exe', '-NoProfile', '-Command', script],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ['0', '0', '1', '1', '1', '1'])

    def test_audit_check_tools(self):
        program_files = os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')
        vswhere = Path(program_files) / 'Microsoft Visual Studio/Installer/vswhere.exe'
        cuda = Path(os.environ.get('CUDA_PATH', r'C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.8'))
        if not vswhere.is_file() or not (cuda / 'bin/nvcc.exe').is_file() or not all(shutil.which(x) for x in ('cmake', 'ninja')):
            self.skipTest('Visual Studio, CUDA, CMake or Ninja is missing')
        work = self.base / 'unused work'
        self.put('README.md', b'dirty')
        result = self.powershell('-File', str(self.repo / 'Build.ps1'), '-CheckTools', '-WorkRoot', str(work))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)['SDK'])
        self.assertFalse(work.exists())

    def test_audit_archive_options(self):
        result = self.powershell('-File', str(self.repo / 'Build.ps1'), '-DryRun')
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [c['args'] for v in json.loads(result.stdout)['variants'] for c in v['commands']
                    if c['program'] == 'git' and 'archive' in c['args']]
        self.assertEqual(len(commands), 3)
        for args in commands:
            self.assertIn('core.autocrlf=false', args)
            self.assertIn('core.eol=lf', args)

    def test_parses_in_windows_powershell(self):
        env = dict(os.environ, FWELL_TEST_SCRIPT=str(self.repo / 'Build.ps1'))
        result = subprocess.run(['powershell.exe', '-NoProfile', '-Command',
                                 '$t=$null; $e=$null; '
                                 '[void][System.Management.Automation.Language.Parser]::ParseFile('
                                 '$env:FWELL_TEST_SCRIPT,[ref]$t,[ref]$e); '
                                 'if ($e.Count) { $e | Out-String | Write-Output; exit 1 }'],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_dry_run_options_and_patches(self):
        work = self.base / 'neutral work'
        cuda = self.base / 'cuda toolkit'
        result = self.powershell('-File', str(self.repo / 'Build.ps1'), '-DryRun',
                                 '-WorkRoot', str(work), '-CudaRoot', str(cuda))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual([v['variant'] for v in plan['variants']], ['default', 'hybrid'])
        expected = {'CMAKE_BUILD_TYPE': 'Release', 'STRATA_ENABLE_CUDA': 'ON',
                    'CMAKE_CUDA_ARCHITECTURES': '61', 'STRATA_EXPERIMENTAL_SM60': 'ON',
                    'STRATA_GEOMETRY': 'q4_lite', 'STRATA_BUILD_TESTS': 'OFF',
                    'CMAKE_CUDA_COMPILER': str(cuda / 'bin/nvcc.exe'),
                    'CUDAToolkit_ROOT': str(cuda),
                    'CMAKE_EXE_LINKER_FLAGS': '/PDBALTPATH:%_PDB% /Brepro'}
        self.assertEqual(plan['variants'][0]['patches'], [])
        self.assertEqual(plan['variants'][1]['patches'],
                         ['patches/hybrid/0001-up32.patch', 'patches/hybrid/0002-zero-copy-combine.patch'])
        for variant in plan['variants']:
            self.assertEqual(variant['options'], expected)
            configure = next(c['args'] for c in variant['commands']
                             if c['program'] == 'cmake' and c['args'][0] == '-S')
            self.assertEqual(configure, ['-S', str(Path(variant['src']) / 'engine'), '-B',
                                         variant['build'], '-G', 'Ninja'] +
                             ['-D' + k + '=' + v for k, v in expected.items()])
            builds = [c['args'] for c in variant['commands'] if c['program'] == 'cmake'
                      and c['args'][0] == '--build']
            self.assertEqual(builds, [['--build', variant['build'], '--target', 'strata', '-j', '6']])
        self.assertFalse(work.exists())
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_dirty_tree_refused_and_override_recorded(self):
        self.put('README.md', b'dirty')
        args = ('-File', str(self.repo / 'Build.ps1'), '-DryRun')
        result = self.powershell(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('dirty', result.stderr)
        result = self.powershell(*args, '-AllowDirty')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)['dirty'])
        self.assertTrue(json.loads(result.stdout)['allow_dirty'])


class LauncherTests(unittest.TestCase):
    def test_ascii_crlf_and_invocation(self):
        for name, module in MODULES.items():
            data = (ROOT / 'launchers' / (name + '.cmd')).read_bytes()
            data.decode('ascii')
            self.assertNotIn(b'\n', data.replace(b'\r\n', b''))
            self.assertIn(('"%~dp0python\\python.exe" -m fwell.' + module + ' %*').encode(), data)

    @unittest.skipUnless(os.name == 'nt', 'cmd.exe is required')
    def test_launchers_with_spaces_and_exit_code(self):
        with temporary_directory('fwell launcher ') as temp:
            root = Path(temp) / 'package with spaces'
            root.mkdir()
            for name in MODULES:
                shutil.copyfile(ROOT / 'launchers' / (name + '.cmd'), root / (name + '.cmd'))
            def run(name, *args):
                command = '""' + str(root / (name + '.cmd')) + '"'
                command += ''.join(' "' + arg + '"' for arg in args) + '"'
                return subprocess.run(os.environ.get('COMSPEC', 'cmd.exe') + ' /d /s /c ' + command,
                                      cwd=temp, capture_output=True, text=True)
            for name in MODULES:
                result = run(name)
                self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
                self.assertIn('Portable Python is missing', result.stdout)
            venv.EnvBuilder(with_pip=False).create(root / 'python')
            shutil.copyfile(root / 'python/Scripts/python.exe', root / 'python/python.exe')
            (root / 'fwell').mkdir()
            (root / 'fwell/__init__.py').write_text('', encoding='ascii')
            (temp / 'relative argument.txt').write_text('fixture', encoding='ascii')
            (root / 'relative argument.txt').write_text('wrong folder', encoding='ascii')
            for name, module in MODULES.items():
                (root / 'fwell' / (module + '.py')).write_text(
                    'import pathlib, sys\n'
                    'assert sys.argv[1:] == ["relative argument.txt"]\n'
                    'assert pathlib.Path(sys.argv[1]).read_text() == "fixture"\n'
                    'sys.exit(37)\n', encoding='ascii')
                result = run(name, 'relative argument.txt')
                self.assertEqual(result.returncode, 37, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
