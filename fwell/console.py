"""Keep a console opened for a double-clicked launcher readable."""
import ctypes
import os
import sys


def hold_if_own_window():
    if os.name != 'nt' or not sys.stdin.isatty() or not sys.stdout.isatty():
        return
    try:
        processes = (ctypes.c_ulong * 3)()
        count = ctypes.windll.kernel32.GetConsoleProcessList(processes, len(processes))
    except (AttributeError, OSError):
        return
    if 0 < count <= 2:
        print('Press Enter to close this window', flush=True)
        try:
            input()
        except (EOFError, KeyboardInterrupt):
            pass
