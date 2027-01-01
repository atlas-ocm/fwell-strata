import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def data_dir():
    try:
        return Path(json.loads((ROOT / 'user' / 'settings.json').read_text(encoding='utf-8'))['data_dir'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def set_data_dir(path):
    target = ROOT / 'user' / 'settings.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.json.tmp')
    tmp.write_text(json.dumps({'data_dir': str(Path(path).resolve())}, indent=2) + '\n', encoding='utf-8', newline='\n')
    os.replace(tmp, target)


def results_dir():
    return ROOT / 'results'
