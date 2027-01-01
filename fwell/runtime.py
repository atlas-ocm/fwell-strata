import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request


class ServerError(Exception):
    pass


def memory_mode(log_path):
    result = {'expert_source': None, 'gpu_slots': None}
    try:
        with open(log_path, encoding='utf-8', errors='replace') as log:
            for line in log:
                if 'experts via mmap' in line or 'not enough RAM for the expert arena' in line:
                    result['expert_source'] = 'files'
                elif 'strata generate: expert arena: cudaHostRegister' in line and result['expert_source'] != 'files':
                    result['expert_source'] = 'ram'
                match = re.search(r'expert cache (\d+) slots', line)
                if match:
                    result['gpu_slots'] = int(match.group(1))
    except OSError:
        return {'expert_source': None, 'gpu_slots': None}
    return result


def _root():
    from fwell import paths
    return Path(paths.ROOT)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ServerError(f'Cannot read {path}: {exc}') from exc


def load_profile(name, engine):
    if name not in ('coding', 'bench-p3'):
        raise ServerError('Unknown profile; valid profiles: coding, bench-p3')
    if engine not in ('default', 'hybrid'):
        raise ServerError('Unknown engine; valid engines: default, hybrid')
    root = _root()
    engines = _read_json(root / 'bin' / 'engines.json')
    if engine not in engines:
        raise ServerError(f'Engine {engine} is not included in this package')
    profile = _read_json(root / 'profiles' / (name + '.json'))
    if engine == 'hybrid':
        overlay = _read_json(root / 'profiles' / 'hybrid.json')
        profile['env'] = {**profile.get('env', {}), **overlay.get('env', {}),
                          **profile.get('engine_env', {}).get(engine, {})}
    return profile


def render_config(profile, engine, data_dir, run_dir, port):
    root = _root().resolve()
    data_dir, run_dir = Path(data_dir).resolve(), Path(run_dir).resolve()
    prepared = _read_json(data_dir / 'prepared.json')
    engines = _read_json(root / 'bin' / 'engines.json')
    if engine not in ('default', 'hybrid'):
        raise ServerError('Unknown engine; valid engines: default, hybrid')
    if engine not in engines:
        raise ServerError(f'Engine {engine} is not included in this package')
    try:
        tokens = {'PACK': data_dir / 'pack', 'TRUNK': data_dir / 'trunk40.gguf',
                  'PLE': Path(prepared['inputs']['trunk']['path']), 'MTP': data_dir / 'mtp',
                  'VOCAB32K': data_dir / 'draft_vocab_32768.bin',
                  'VOCAB98K': data_dir / 'draft_vocab_98304.bin',
                  'EXPERT_PROFILE': run_dir / 'expert-profile.bin'}
    except (KeyError, TypeError) as exc:
        raise ServerError('Invalid prepared.json; run Prepare-Model.cmd') from exc
    def replace(value):
        if isinstance(value, str):
            value = re.sub(r'\$\{([^}]+)\}', lambda m: str(tokens.get(m.group(1), m.group(0))), value)
            if '${' in value:
                raise ServerError(f'Unresolved token in {value}')
            return value
        if isinstance(value, list):
            return [replace(v) for v in value]
        if isinstance(value, dict):
            return {k: replace(v) for k, v in value.items()}
        return value
    return replace({'exe': str(root / 'bin' / engines[engine]['exe']),
        'args': profile['args'], 'cwd': str(root), 'tokenizer': str(data_dir / 'pack' / 'tokenizer'),
        'model_name': 'qwen4-35b-a3b-iq4_xs', 'log': str(run_dir / 'engine.log'),
        'lib_dirs': [str(root / 'bin')], 'port': port, 'cuda': 12, 'gpu': 0,
        'gpus_asked': True, 'reasoning_close_retry': True, 'env': profile.get('env', {}),
        'drafting': 'mtp', 'user_args': profile.get('user_args', []), 'host': '127.0.0.1'})


# Tests may inject an interpreter without depending on environment variables.
PYTHON_EXECUTABLE = None


def build_command(root, config_path, port, python_executable=None):
    """Use the packaged Python unless an explicit interpreter hook is supplied."""
    root = Path(root)
    return [str(python_executable or PYTHON_EXECUTABLE or root / 'python' / 'python.exe'), str(root / 'terminal' / 'serve' / 'server.py'),
            '--engine', 'strata', '--config', str(config_path), '--host', '127.0.0.1',
            '--port', str(port), '--no-api-key', '--offline']


def _sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _port_free(port):
    with socket.socket() as sock:
        try:
            if os.name == 'nt':
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False


def _environment(root):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('STRATA_', 'FW_', 'PYTHON'))}
    system = Path(os.environ.get('SystemRoot', r'C:\Windows'))
    env['PATH'] = os.pathsep.join(map(str, (root / 'bin', system / 'System32', system, system / 'System32' / 'Wbem', system / 'System32' / 'WindowsPowerShell' / 'v1.0')))
    env['PYTHONUTF8'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


class _Job:
    def __init__(self):
        if os.name != 'nt':
            raise ServerError('Windows is required')
        from ctypes import wintypes
        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(x, ctypes.c_uint64) for x in ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount', 'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]
        class BASIC(ctypes.Structure):
            _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64), ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t), ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD), ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD), ('SchedulingClass', wintypes.DWORD)]
        class EXTENDED(ctypes.Structure):
            _fields_ = [('BasicLimitInformation', BASIC), ('IoInfo', IO_COUNTERS), ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t), ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = EXTENDED()
        limits.BasicLimitInformation.LimitFlags = 0x2000
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())

    def assign(self, process):
        if not self.kernel.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(process._handle))):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    def terminate_and_wait(self):
        class ACCOUNTING(ctypes.Structure):
            _fields_ = [('TotalUserTime', ctypes.c_int64), ('TotalKernelTime', ctypes.c_int64),
                        ('ThisPeriodTotalUserTime', ctypes.c_int64), ('ThisPeriodTotalKernelTime', ctypes.c_int64),
                        ('TotalPageFaultCount', wintypes.DWORD), ('TotalProcesses', wintypes.DWORD),
                        ('ActiveProcesses', wintypes.DWORD), ('TotalTerminatedProcesses', wintypes.DWORD)]
        if not self.kernel.TerminateJobObject(self.handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())
        deadline = time.monotonic() + 30
        while True:
            info = ACCOUNTING()
            if not self.kernel.QueryInformationJobObject(self.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if not info.ActiveProcesses:
                return
            if time.monotonic() >= deadline:
                raise ServerError('Timed out waiting for job processes to exit')
            time.sleep(0.1)


class Server:
    def __init__(self, engine, profile, run_dir, port, timeout=600):
        self.engine, self.profile, self.run_dir, self.port = engine, profile, Path(run_dir), port
        self.timeout = timeout
        self.url = f'http://127.0.0.1:{port}'
        self.process = self.job = self.log = None
        self.pid = None
        self.config = None
        self.engine_sha256 = None
        self.memory = None

    def __enter__(self):
        from fwell import paths
        try:
            data = paths.data_dir()
            if data is None or not (Path(data) / 'prepared.json').is_file():
                raise ServerError('Model is not prepared; run Prepare-Model.cmd')
            data = Path(data)
            prepared = _read_json(data / 'prepared.json')
            try:
                model = prepared['inputs']['trunk']['path']
            except (KeyError, TypeError) as exc:
                raise ServerError('Invalid prepared.json; run Prepare-Model.cmd') from exc
            if not Path(model).is_file():
                from .prepare import missing_model_message
                raise ServerError(missing_model_message(model))
            profile = load_profile(self.profile, self.engine)
            self.config = render_config(profile, self.engine, data, self.run_dir, self.port)
            engines = _read_json(_root() / 'bin' / 'engines.json')
            self.engine_sha256 = _sha(self.config['exe'])
            if self.engine_sha256.lower() != engines[self.engine]['sha256'].lower():
                raise ServerError(f'Engine {self.engine} SHA-256 mismatch')
            prepared = _read_json(data / 'prepared.json')
            args = self.config['args']
            vocab = Path(args[args.index('--mtp-draft-vocab') + 1])
            sizes = {'draft_vocab_32768.bin': 4 * 32768, 'draft_vocab_98304.bin': 4 * 98304}
            if vocab.name not in sizes:
                raise ServerError(f'Unknown draft vocabulary {vocab}')
            size = sizes[vocab.name]
            record = prepared.get('outputs', {}).get(vocab.name) or prepared.get('inputs', {}).get(vocab.stem)
            if vocab.stat().st_size != size:
                raise ServerError(f'Draft vocabulary {vocab} has incorrect size')
            if not record or _sha(vocab).lower() != record.get('sha256', '').lower():
                raise ServerError(f'Draft vocabulary {vocab} SHA-256 mismatch')
            if not _port_free(self.port):
                raise ServerError(f'Port {self.port} is already in use')
            self.run_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(data / 'start.bin', self.run_dir / 'expert-profile.bin')
            config_path = self.run_dir / 'server-config.json'
            config_path.write_text(json.dumps(self.config, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
            self.log = open(self.run_dir / 'server.log', 'w', encoding='utf-8', errors='replace')
            self.job = _Job()
            self.process = subprocess.Popen(build_command(_root().resolve(), config_path.resolve(), self.port), cwd=str(_root()), env=_environment(_root().resolve()), stdout=self.log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
            self.pid = self.process.pid
            try:
                self.job.assign(self.process)
            except Exception:
                self.process.kill()
                raise
            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise ServerError(f'Server exited ({self.process.returncode}) before readiness.\n{self._logs()}')
                try:
                    with urllib.request.urlopen(self.url + '/health', timeout=1) as response:
                        health = json.load(response)
                    if health.get('status') == 'ok' and health.get('loaded') is True:
                        self.health = health
                        self.memory = memory_mode(self.run_dir / 'engine.log')
                        return self
                except (OSError, ValueError, urllib.error.URLError):
                    pass
                time.sleep(0.2)
            raise ServerError(f'Server readiness timed out after {self.timeout} seconds.\n{self._logs()}')
        except BaseException as exc:
            self.stop()
            if not isinstance(exc, Exception):
                raise
            if isinstance(exc, ServerError):
                raise
            raise ServerError(str(exc)) from exc

    def _logs(self):
        parts = []
        for name in ('engine.log', 'server.log'):
            try:
                lines = (self.run_dir / name).read_text(encoding='utf-8', errors='replace').splitlines()
                parts.append(name + ':\n' + '\n'.join(lines[-25:]))
            except OSError:
                pass
        return '\n'.join(parts)

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.send_signal(signal.CTRL_BREAK_EVENT)
                self.process.wait(timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if self.job:
            try:
                self.job.terminate_and_wait()
            finally:
                self.job.close()
                self.job = None
        elif self.process is not None and self.process.poll() is None:
            self.process.kill()
        if self.process is not None:
            self.process.wait()
            deadline = time.monotonic() + 30
            while not _port_free(self.port) and time.monotonic() < deadline:
                time.sleep(0.1)
            if not _port_free(self.port):
                raise ServerError(f'Port {self.port} did not become free')
        if self.log:
            self.log.close()
            self.log = None

    def __exit__(self, exc_type, exc, tb):
        self.stop()
