"""Anonymous machine facts and best-effort GPU sampling."""
import ctypes
import json
import os
import platform
import subprocess
import threading
import time


def _nvidia(fields):
    proc = subprocess.run(['nvidia-smi', '--query-gpu=' + ','.join(fields), '--format=csv,noheader,nounits'], capture_output=True, text=True, errors='replace', timeout=5, check=True)
    return [x.strip() for x in proc.stdout.splitlines()[0].split(',')]


def _memory():
    class Status(ctypes.Structure):
        _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong), ('total', ctypes.c_ulonglong), ('available', ctypes.c_ulonglong), ('total_page', ctypes.c_ulonglong), ('available_page', ctypes.c_ulonglong), ('total_virtual', ctypes.c_ulonglong), ('available_virtual', ctypes.c_ulonglong), ('extended', ctypes.c_ulonglong)]
    try:
        value = Status()
        value.length = ctypes.sizeof(value)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(value)):
            return value.total, value.available
    except (AttributeError, OSError):
        pass
    return None, None


def facts():
    total, available = _memory()
    result = {'cpu_name': platform.processor() or None, 'logical_cores': os.cpu_count(), 'physical_cores': None, 'ram_total': total, 'ram_available': available, 'gpu_name': None, 'vram_total': None, 'vram_used': None, 'driver': None, 'driver_model': None, 'pcie_link': None, 'clocks': None, 'windows_build': platform.version() if os.name == 'nt' else None, 'power_scheme': None}
    if os.name == 'nt':
        try:
            raw = subprocess.run(['powershell', '-NoProfile', '-Command', '(Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores) | ConvertTo-Json -Compress'], capture_output=True, text=True, errors='replace', timeout=10, check=True).stdout
            cpus = json.loads(raw)
            cpus = cpus if isinstance(cpus, list) else [cpus]
            result['cpu_name'] = cpus[0].get('Name')
            result['physical_cores'] = sum(int(cpu['NumberOfCores']) for cpu in cpus)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError):
            pass
        try:
            import re
            output = subprocess.run(['powercfg', '/getactivescheme'], capture_output=True, text=True, errors='replace', timeout=5, check=True).stdout
            match = re.search(r'\(([^()]*)\)\s*$', output.strip())
            result['power_scheme'] = match.group(1) if match else None
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        values = _nvidia(['name', 'memory.total', 'memory.used', 'driver_version', 'driver_model.current', 'pcie.link.gen.current', 'pcie.link.width.current', 'clocks.current.graphics', 'clocks.current.memory'])
        result.update(gpu_name=values[0], vram_total=values[1], vram_used=values[2], driver=values[3], driver_model=values[4], pcie_link=values[5:7], clocks=values[7:9])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass
    return result


def gpu_busy():
    try:
        return float(_nvidia(['utilization.gpu'])[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


class Sampler:
    def __init__(self, path):
        self.path = path
        self.stop_event = threading.Event()
        self.thread = None

    def __enter__(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop_event.set()
        self.thread.join()

    def _run(self):
        with open(self.path, 'w', encoding='utf-8', newline='\n') as output:
            while not self.stop_event.is_set():
                row = {'before_ns': time.perf_counter_ns()}
                try:
                    row['gpu'] = _nvidia(['memory.used', 'utilization.gpu', 'clocks.current.graphics', 'clocks.current.memory', 'temperature.gpu', 'power.draw'])
                    row['ram_available'] = _memory()[1]
                    row['gap'] = False
                except (OSError, subprocess.SubprocessError, ValueError, IndexError):
                    row['gap'] = True
                row['after_ns'] = time.perf_counter_ns()
                output.write(json.dumps(row) + '\n')
                output.flush()
                self.stop_event.wait(1)
