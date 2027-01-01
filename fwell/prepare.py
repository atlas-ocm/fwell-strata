import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from . import paths


def digest(path, progress=False):
    h = hashlib.sha256()
    size = path.stat().st_size
    done = 0
    last_bucket = 0
    with path.open('rb') as f:
        while True:
            block = f.read(1024 * 1024)
            if not block:
                break
            h.update(block)
            done += len(block)
            bucket = done * 20 // size
            if progress and bucket > last_bucket:
                print(f'Hashing {path.name}: {done * 100 // size}%', end='\r' if sys.stdout.isatty() else '\n', flush=True)
                last_bucket = bucket
    if progress and sys.stdout.isatty():
        print()
    return h.hexdigest()


def build_vocab(base_ids, vocab_dict, count):
    ids = set(base_ids)
    if len(ids) != len(base_ids) or len(ids) > count:
        raise ValueError('invalid base vocabulary')
    for token, value in sorted(vocab_dict.items(), key=lambda item: item[1]):
        if len(ids) >= count:
            break
        if token.replace('\u0120', ' ').replace('\u010a', '\n').replace('\u0109', '\t').isascii():
            ids.add(value)
    if len(ids) != count:
        raise ValueError('not enough ASCII vocabulary entries')
    return sorted(ids)


def validate_vocab(path, count, vocab_size):
    try:
        raw = Path(path).read_bytes()
        if len(raw) != 4 * count:
            return False
        ids = list(struct.unpack(f'<{count}i', raw))
        return ids == sorted(set(ids)) and all(0 <= i < vocab_size for i in ids)
    except (OSError, ValueError, struct.error):
        return False


def missing_model_message(path):
    return f'Model file is missing: {path}. Put it back or run Prepare-Model.cmd with its new folder'


def verify_prepared(data_dir, full=False, inputs=None):
    root = Path(data_dir)
    try:
        record = json.loads((root / 'prepared.json').read_text(encoding='utf-8-sig'))
        if record['schema'] != 1 or not isinstance(record['outputs'], dict) or not record['outputs'] or not isinstance(record['steps'], list):
            return ['invalid prepared.json']
        trunk = (inputs or record['inputs'])['trunk']
        if not Path(trunk['path']).is_absolute() or not isinstance(trunk['sha256'], str) or len(trunk['sha256']) != 64:
            return ['invalid prepared.json']
        if not Path(trunk['path']).is_file():
            return [missing_model_message(trunk['path'])]
        stat = Path(trunk['path']).stat()
        errors = []
        if stat.st_size != trunk['size'] or stat.st_mtime_ns != trunk['mtime_ns']:
            errors.append('trunk changed')
        for name, info in record['outputs'].items():
            if not isinstance(name, str) or not isinstance(info['size'], int) or info['size'] < 0 or not isinstance(info['sha256'], str) or len(info['sha256']) != 64:
                return ['invalid prepared.json']
            p = (root / name).resolve()
            if not p.is_relative_to(root.resolve()) or not p.is_file():
                errors.append(f'{name}: missing or invalid path')
            elif p.stat().st_size != info['size']:
                errors.append(f'{name}: wrong size')
            elif (full or info['size'] < 1024 * 1024) and digest(p) != info['sha256']:
                errors.append(f'{name}: wrong hash')
        return errors
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ['invalid prepared.json or missing trunk']


def find_input(folder, name):
    direct = folder / name
    if direct.is_file():
        return direct
    for child in sorted(folder.iterdir()):
        if child.is_dir() and (child / name).is_file():
            return child / name
    return None


def check_file(path, entry, progress=False):
    size = path.stat().st_size
    if size != entry['size']:
        print(f"{entry['file']}: expected size {entry['size']}, actual {size}")
        return False
    actual = digest(path, progress)
    if actual.lower() != entry['sha256'].lower():
        print(f"{entry['file']}: expected SHA-256 {entry['sha256']}, actual {actual}")
        return False
    return True


def download(entry, destination, allow_http=False):
    url = entry['url']
    if urllib.parse.urlparse(url).scheme not in (('https', 'http') if allow_http else ('https',)):
        raise ValueError('download URL must use HTTPS')
    class SafeRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if urllib.parse.urlparse(newurl).scheme not in (('https', 'http') if allow_http else ('https',)):
                raise ValueError('download redirect must use HTTPS')
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    part = destination.with_name(destination.name + '.part')
    created = False
    try:
        with urllib.request.build_opener(SafeRedirect()).open(url) as response, part.open('wb') as out:
            created = True
            if urllib.parse.urlparse(response.geturl()).scheme not in (('https', 'http') if allow_http else ('https',)):
                raise ValueError('download redirect must use HTTPS')
            shutil.copyfileobj(response, out)
        if not check_file(part, entry):
            return False
        os.replace(part, destination)
        return True
    finally:
        if created and part.exists():
            part.unlink()


def prepare(source_folder, data_dir=None, yes_download=False, free_space=None, allow_http=False):
    try:
        source = Path(source_folder).resolve()
        target = Path(data_dir or paths.ROOT / 'user' / 'model').resolve()
        if target == source or target.is_relative_to(source):
            print('Data directory must not be inside the source folder')
            return 2
        probe = target
        while not probe.exists():
            if probe.parent == probe:
                print(f'Data directory drive or path does not exist: {target}')
                return 2
            probe = probe.parent
        if not probe.is_dir():
            print(f'Data directory is not a folder: {probe}')
            return 2
        partial = target / '.partial'
        if partial.is_symlink():
            partial.unlink()
        elif partial.exists():
            if getattr(partial.lstat(), 'st_file_attributes', 0) & 0x400:
                partial.rmdir()
            elif partial.is_dir():
                shutil.rmtree(partial)
            else:
                print(f'Partial path is not a folder: {partial}')
                return 2
        lock = json.loads((paths.ROOT / 'models.lock.json').read_text(encoding='utf-8-sig'))
        entries = {x['id']: x for x in lock['inputs']}
        need = int(entries['trunk']['size'] * 0.65 + 2 * 1024**3)
        def insufficient_space():
            available = (free_space or (lambda p: shutil.disk_usage(p).free))(probe)
            if available < need:
                print(f'Insufficient disk space: need {need} bytes, available {available} bytes')
                return True
            return False
        recorded = None
        try:
            recorded = json.loads((target / 'prepared.json').read_text(encoding='utf-8-sig'))
            for key in ('trunk', 'mtp'):
                Path(recorded['inputs'][key]['path'])
                if not isinstance(recorded['inputs'][key]['sha256'], str):
                    raise ValueError('invalid input hash')
        except (OSError, ValueError, KeyError, TypeError):
            recorded = None
        same_folder = recorded and all(find_input(source, entries[k]['file']) == Path(recorded['inputs'][k]['path']) for k in ('trunk', 'mtp'))
        if same_folder and not verify_prepared(target, full=True):
            paths.set_data_dir(target)
            print('Already prepared and verified')
            return 0
        if not recorded and insufficient_space():
            return 4
        inputs = {}
        for key in ('trunk', 'mtp'):
            entry = entries[key]
            found = find_input(source, entry['file'])
            if found is None:
                print(f"Missing {entry['file']}: size {entry['size']}; {entry['url']}")
                return 2
            if not check_file(found, entry, True):
                return 3
            inputs[key] = found.resolve()
        if recorded:
            updated = {key: {'path': str(p), 'size': p.stat().st_size,
                            'mtime_ns': p.stat().st_mtime_ns, 'sha256': entries[key]['sha256']}
                       for key, p in inputs.items()}
            if all(recorded['inputs'][k]['sha256'].lower() == entries[k]['sha256'].lower() for k in updated) and not verify_prepared(target, full=True, inputs=updated):
                recorded['inputs'].update(updated)
                tmp = target / 'prepared.json.tmp'
                tmp.write_text(json.dumps(recorded, indent=2) + '\n', encoding='utf-8', newline='\n')
                os.replace(tmp, target / 'prepared.json')
                paths.set_data_dir(target)
                print('Model folder updated')
                return 0
        if recorded and insufficient_space():
            return 4
        target.mkdir(parents=True, exist_ok=True)
        partial.mkdir()
        for key in ('draft_vocab_32768', 'bench_p1p5'):
            entry = entries[key]
            found = find_input(source, entry['file'])
            candidates = [p for p in (found, target / entry['file']) if p is not None and p.is_file()]
            found = next((p for p in candidates if p.stat().st_size == entry['size'] and digest(p) == entry['sha256'].lower()), None)
            dest = partial / entry['file']
            if found:
                shutil.copyfile(found, dest)
            else:
                print(f"Download {entry['url']} size {entry['size']} licence {entry.get('license', '')}")
                if not yes_download:
                    try:
                        approved = input('Download? [y/N] ').strip().lower()
                    except EOFError:
                        print('No console input; rerun with --yes-download')
                        return 2
                    if approved not in ('y', 'yes'):
                        return 2
                if not download(entry, dest, allow_http):
                    return 3
            inputs[key] = dest
        tools = paths.ROOT / 'terminal' / 'tools'
        steps = [
            ('split', ['qwen4_split_gguf.py', '--gguf', str(inputs['trunk']), '--out', str(partial / 'trunk40.gguf')]),
            ('pack', ['iq_pack.py', '--gguf', str(partial / 'trunk40.gguf'), '--out', str(partial / 'pack'), '--compat-bf16']),
            ('profile', ['make_profile.py', '--no-base', '--n-layer', '40', '--n-expert', '256', '--out', str(partial / 'start.bin')]),
            ('mtp', ['qwen4_mtp_rt.py', '--gguf', str(inputs['mtp']), '--out', str(partial / 'mtp'), '--experts', 'iq4_nl']),
        ]
        records = []
        with (target / 'prepare.log').open('a', encoding='utf-8', errors='replace', newline='\n') as log:
            for name, args in steps:
                argv = [sys.executable, str(tools / args[0]), *args[1:]]
                started = time.monotonic()
                process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
                lines = []
                try:
                    for line in process.stdout:
                        print(line, end='', flush=True)
                        log.write(line)
                        log.flush()
                        lines.append(line.rstrip())
                        lines = lines[-20:]
                    code = process.wait()
                except KeyboardInterrupt:
                    process.terminate()
                    process.wait()
                    raise
                finally:
                    process.stdout.close()
                records.append({'id': name, 'argv': argv, 'seconds': time.monotonic() - started})
                if code:
                    print(f'Step {name} failed with exit code {code}:\n' + '\n'.join(lines))
                    return 5
        try:
            base = inputs['draft_vocab_32768'].read_bytes()
            vocab = json.loads((partial / 'pack' / 'tokenizer' / 'vocab.json').read_text(encoding='utf-8-sig'))
            ids = build_vocab(list(struct.unpack(f'<{len(base)//4}i', base)), vocab, 98304)
        except (OSError, ValueError, TypeError, struct.error) as exc:
            print(f'Invalid derived vocabulary: {exc}')
            return 6
        (partial / 'draft_vocab_98304.bin').write_bytes(struct.pack(f'<{len(ids)}i', *ids))
        if not validate_vocab(partial / 'draft_vocab_98304.bin', 98304, max(vocab.values()) + 1):
            print('Invalid derived vocabulary')
            return 6
        for entry in lock['derived']:
            p = partial / entry['path']
            if entry['path'].endswith('.txt') and p.is_file():
                content = p.read_bytes()
                normalized = content.replace(b'\r\n', b'\n')
                if normalized != content:
                    p.write_bytes(normalized)
        for entry in lock['derived']:
            p = partial / entry['path']
            if not p.is_file() or (entry.get('size') is not None and p.stat().st_size != entry['size']) or (entry.get('sha256') and digest(p) != entry['sha256'].lower()):
                print(f"Derived file mismatch: {entry['path']}")
                return 6
        output_files = [p for p in partial.rglob('*') if p.is_file()]
        outputs = {p.relative_to(partial).as_posix(): {'size': p.stat().st_size, 'sha256': digest(p)} for p in output_files}
        input_records = {}
        for key, p in inputs.items():
            actual_path = p if key in ('trunk', 'mtp') else target / entries[key]['file']
            stat = p.stat()
            input_records[key] = {'path': str(actual_path), 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns, 'sha256': entries[key]['sha256']}
        record = {'schema': 1, 'inputs': input_records, 'outputs': outputs, 'steps': records}
        backup = partial / '_backup'
        backup.mkdir()
        moved = []
        try:
            for item in list(partial.iterdir()):
                if item == backup:
                    continue
                dest = target / item.name
                old = backup / item.name
                if dest.exists():
                    os.replace(dest, old)
                try:
                    os.replace(item, dest)
                except BaseException:
                    if old.exists():
                        os.replace(old, dest)
                    raise
                moved.append((dest, old))
            tmp = partial / 'prepared.json'
            tmp.write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8', newline='\n')
            os.replace(tmp, target / 'prepared.json')
        except BaseException:
            for dest, old in reversed(moved):
                if dest.is_dir():
                    shutil.rmtree(dest)
                elif dest.exists():
                    dest.unlink()
                if old.exists():
                    os.replace(old, dest)
            raise
        shutil.rmtree(partial)
        paths.set_data_dir(target)
        print('Preparation complete')
        return 0
    except KeyboardInterrupt:
        print('Preparation interrupted')
        return 130
    except (OSError, ValueError, KeyError, TypeError, struct.error) as exc:
        print(f'Preparation error: {exc}')
        return 2


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='replace')
    parser = argparse.ArgumentParser()
    parser.add_argument('source_folder')
    parser.add_argument('--data-dir')
    parser.add_argument('--yes-download', action='store_true')
    args = parser.parse_args()
    return prepare(args.source_folder, args.data_dir, args.yes_download)


if __name__ == '__main__':
    from .console import hold_if_own_window
    try:
        sys.exit(main())
    finally:
        hold_if_own_window()
