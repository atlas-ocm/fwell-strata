import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys

from . import paths
from .prepare import verify_prepared


def windows_probe(system=None, machine=None, version=None):
    system = system or platform.system()
    machine = machine or platform.machine()
    version = version or platform.version()
    status = 'OK' if system == 'Windows' and machine.lower() in ('amd64', 'x86_64') else 'FAIL'
    return [(status, f'Windows x64: {system} {version} {machine}')]


def cpu_probe(name=None, avx2=None):
    name = name or platform.processor() or os.environ.get('PROCESSOR_IDENTIFIER', 'unknown')
    if avx2 is None:
        try:
            avx2 = bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))
        except (AttributeError, OSError):
            avx2 = False
    return [('OK' if avx2 else 'FAIL', f'CPU: {name}; AVX2 {"available" if avx2 else "unavailable"}')]


def gpu_probe(run=subprocess.run):
    try:
        result = run(['nvidia-smi', '--query-gpu=name,driver_version,memory.total,memory.free', '--format=csv,noheader,nounits'], capture_output=True, text=True, errors='replace', check=True)
        rows = []
        for line in result.stdout.splitlines():
            name, driver, total, free = (v.strip() for v in line.split(','))
            warnings = []
            if name != 'NVIDIA GeForce GTX 1080 Ti':
                warnings.append('untested hardware')
            if int(free) < 9500:
                warnings.append('free VRAM below 9500 MiB')
            rows.append(('WARN' if warnings else 'OK', f'GPU: {name}; driver {driver}; total {total} MiB; free {free} MiB' + ('; ' + '; '.join(warnings) if warnings else '')))
        return rows or [('FAIL', 'No NVIDIA GPU reported')]
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return [('FAIL', f'nvidia-smi unavailable or failed: {exc}')]


def ram_probe(memory=None):
    if memory is None:
        class MemoryStatus(ctypes.Structure):
            _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong), ('total_phys', ctypes.c_ulonglong), ('avail_phys', ctypes.c_ulonglong), ('total_page', ctypes.c_ulonglong), ('avail_page', ctypes.c_ulonglong), ('total_virtual', ctypes.c_ulonglong), ('avail_virtual', ctypes.c_ulonglong), ('avail_extended', ctypes.c_ulonglong)]
        try:
            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                raise OSError('GlobalMemoryStatusEx failed')
            memory = (status.total_phys, status.avail_phys)
        except (AttributeError, OSError) as exc:
            return [('FAIL', f'RAM information unavailable: {exc}')]
    total, available = memory
    required = 21.8 * 1024**3
    text = f'RAM: total {total / 1024**3:.2f} GiB; available {available / 1024**3:.2f} GiB'
    if available < required:
        return [('WARN', text + f'; shortfall {(required - available) / 1024**3:.2f} GiB; close programs yourself')]
    return [('OK', text)]


def port_probe(connect=None, run=subprocess.run):
    if connect is None:
        def connect():
            with socket.socket() as sock:
                sock.settimeout(1)
                return sock.connect_ex(('127.0.0.1', 18141)) == 0
    try:
        if not connect():
            return [('OK', 'Port 127.0.0.1:18141 is available')]
        pid = None
        try:
            result = run(['netstat', '-ano', '-p', 'tcp'], capture_output=True, text=True, errors='replace', check=True)
            for line in result.stdout.splitlines():
                fields = line.split()
                if len(fields) >= 5 and fields[1].endswith(':18141') and fields[3].upper() == 'LISTENING':
                    pid = fields[-1]
                    break
        except (OSError, subprocess.SubprocessError):
            pass
        return [('WARN', 'Port 127.0.0.1:18141 is busy' + (f'; PID {pid}' if pid else ''))]
    except OSError as exc:
        return [('WARN', f'Port probe failed: {exc}')]


def engines_probe(root=None):
    root = Path(root or paths.ROOT)
    try:
        engines = json.loads((root / 'bin' / 'engines.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        return [('FAIL', f'Engine manifest: {exc}')]
    rows = []
    for name in ('default', 'hybrid'):
        entry = engines.get(name)
        if not entry:
            rows.append(('INFO' if name == 'hybrid' else 'FAIL', f'{name} engine missing'))
            continue
        try:
            p = root / 'bin' / entry['exe']
            if not p.is_file():
                rows.append(('INFO' if name == 'hybrid' else 'FAIL', f'{name} engine missing'))
            else:
                h = hashlib.sha256()
                with p.open('rb') as f:
                    for block in iter(lambda: f.read(1024 * 1024), b''):
                        h.update(block)
                rows.append(('OK' if h.hexdigest().lower() == entry['sha256'].lower() else 'FAIL', f'{name} engine hash'))
        except (OSError, KeyError, TypeError) as exc:
            rows.append(('FAIL', f'{name} engine: {exc}'))
    return rows


def dll_probe(root=None):
    root = Path(root or paths.ROOT)
    names = ('cudart64_12.dll', 'cublas64_12.dll', 'cublasLt64_12.dll', 'msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140_atomic_wait.dll')
    return [('OK' if (root / 'bin' / name).is_file() else 'FAIL', f'Runtime DLL {name}') for name in names]


def model_probe(directory=None):
    directory = directory or paths.data_dir()
    if directory and (Path(directory) / 'prepared.json').exists():
        problems = verify_prepared(directory)
        return [('FAIL', reason) for reason in problems] if problems else [('OK', 'Model prepared')]
    return [('INFO', 'not prepared yet, run Prepare-Model.cmd')]


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='replace')
    rows = []
    for probe in (windows_probe, cpu_probe, gpu_probe, ram_probe, port_probe, engines_probe, dll_probe, model_probe):
        rows.extend(probe())
    for status, message in rows:
        print(f'{status}: {message}')
    return int(any(status == 'FAIL' for status, _ in rows))


if __name__ == '__main__':
    from .console import hold_if_own_window
    try:
        sys.exit(main())
    finally:
        hold_if_own_window()
