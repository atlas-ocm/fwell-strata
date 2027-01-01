import argparse
from datetime import datetime
from pathlib import Path
import sys
import time

from fwell.runtime import Server, ServerError


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('engine', nargs='?', choices=('default', 'hybrid'), default='default')
    parser.add_argument('--port', type=int, default=18141)
    parser.add_argument('--profile', choices=('coding', 'bench-p3'), default='coding')
    args = parser.parse_args(argv)
    from fwell import paths
    run_dir = Path(paths.ROOT) / 'user' / 'runs' / (datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '-' + args.engine)
    try:
        with Server(args.engine, args.profile, run_dir, args.port) as server:
            print('Engine:', args.engine, flush=True)
            print('Profile:', args.profile, flush=True)
            print('Model:', server.config['model_name'], flush=True)
            print('Address:', server.url, flush=True)
            print('Ready:', server.url + '/v1', flush=True)
            if (getattr(server, 'memory', None) or {}).get('expert_source') == 'files':
                print('Warning: not enough free RAM. Part of the model is read from disk, so answers are slower. Close other programs and start again.', flush=True)
            print('Press Ctrl+C to stop', flush=True)
            try:
                while server.process.poll() is None:
                    time.sleep(0.2)
            except KeyboardInterrupt:
                return 0
            print(f'Server exited unexpectedly ({server.process.returncode}).', file=sys.stderr)
            return 3
    except KeyboardInterrupt:
        print('Interrupted while loading', file=sys.stderr)
        return 130
    except ServerError as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    from .console import hold_if_own_window
    try:
        sys.exit(main())
    finally:
        hold_if_own_window()
