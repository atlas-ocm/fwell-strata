import argparse
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import uuid
import zipfile


def matches(path, pattern):
    """Match globs without letting a single * cross directories."""
    parts, patterns = path.split('/'), pattern.split('/')
    def visit(i, j):
        if i == len(patterns):
            return j == len(parts)
        if patterns[i] == '**':
            return any(visit(i + 1, k) for k in range(j, len(parts) + 1))
        return (j < len(parts) and fnmatch.fnmatchcase(parts[j], patterns[i])
                and visit(i + 1, j + 1))
    return visit(0, 0)


def file_version(path):
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    api = ctypes.windll.version
    size = api.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not api.GetFileVersionInfoW(str(path), 0, size, data):
        raise OSError('Cannot read DLL version: ' + path.name)
    value = ctypes.c_void_p()
    length = wintypes.UINT()
    if not api.VerQueryValueW(data, '\\', ctypes.byref(value), ctypes.byref(length)):
        raise OSError('Cannot query DLL version: ' + path.name)
    fields = ctypes.cast(value, ctypes.POINTER(wintypes.DWORD))
    return '{}.{}.{}.{}'.format(fields[2] >> 16, fields[2] & 65535,
                               fields[3] >> 16, fields[3] & 65535)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def digest_stream(stream):
    h = hashlib.sha256()
    with stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def git(repo, *args):
    output = subprocess.check_output(['git', '--no-optional-locks', '-C', str(repo), *args]).decode('utf-8')
    return output if '-z' in args else output.rstrip('\r\n')


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8', newline='\n')


def excluded(path):
    p = PurePosixPath(path)
    if any(x in ('tests', '__pycache__') for x in p.parts):
        return True
    if path.startswith('terminal/serve/') and ('fixtures' in p.parts or p.name.startswith('test_') and p.suffix == '.py'):
        return True
    if path.startswith('terminal/tools/') and p.name.startswith('test_') and p.suffix == '.py':
        return True
    return path.startswith('terminal/data/') and p.suffix.lower() == '.bin'


def extract(archive, dest, wheel=False):
    extracted = set()
    with zipfile.ZipFile(archive) as z:
        for item in z.infolist():
            name = item.filename.replace('\\', '/')
            parts = PurePosixPath(name).parts
            if (name.startswith('/') or ':' in name or '..' in parts
                    or any(p.endswith((' ', '.')) for p in parts)
                    or (item.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError('Unsafe ZIP entry: ' + item.filename)
            if item.is_dir() or (wheel and any(p in ('tests', '__pycache__') for p in parts)):
                continue
            target = dest.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(item) as src, target.open('wb') as out:
                shutil.copyfileobj(src, out)
            extracted.add(target)
    return extracted


def scan(root, forbids, exceptions, third_party=(), vendor_files=()):
    generic = [r'[a-z]:[\\/]users[\\/](?!(?:public|<[^>]+>)(?:[\\/\s\x00]|$))[^\\/\s\x00]+',
               r'(?:(?:ghp_|github_pat_|hf_)[a-z0-9]{20,}|(?<![a-z0-9])sk-[a-z0-9_-]{20,})',
               r'-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----']
    rules = [('user profile', generic[0]), ('access token', generic[1]),
             ('private key', generic[2])]
    # UTF-16LE is scanned by removing zero bytes from each byte alignment in
    # each bounded chunk; ASCII is searched directly.
    compiled = [(label, re.compile(pattern.encode('ascii'), re.I)) for label, pattern in rules]
    explicit = [(s, re.compile(re.escape(s.encode('utf-8')), re.I),
                 re.compile(re.escape(s.encode('utf-16le')), re.I)) for s in forbids]
    overlap = max([4096] + [len(s.encode('utf-8')) for s in forbids] +
                  [len(s.encode('utf-16le')) for s in forbids])
    errors = []
    counts = [0, 0]
    for p in sorted(root.rglob('*')):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        vendor = rel in vendor_files
        counts[vendor] += 1
        hits = set()
        if any(s.lower() in ('.env', '.git', '.claude') for s in p.relative_to(root).parts) or p.suffix.lower() in ('.pdb', '.gguf'):
            hits.add('filename')
        with p.open('rb') as f:
            tail = b''
            while True:
                chunk = f.read(8 * 1024 * 1024)
                if not chunk:
                    break
                data = tail + chunk
                if not vendor:
                    # Replace non-ASCII UTF-16 code units with a sentinel, so
                    # unrelated characters cannot join into a false match.
                    for label, regex in compiled:
                        if regex.search(data):
                            hits.add(label)
                    for offset in (0, 1):
                        decoded = data[offset:len(data) - ((len(data) - offset) % 2)].decode('utf-16le', errors='replace').encode('ascii', errors='replace')
                        for label, regex in compiled:
                            if regex.search(decoded):
                                hits.add(label)
                for label, ascii_regex, utf16_regex in explicit:
                    if ascii_regex.search(data) or utf16_regex.search(data):
                        hits.add(label)
                tail = data[-overlap:]
        for hit in sorted(hits):
            allowed = next((x for x in exceptions if x.get('path') == rel and x.get('pattern') == hit and x.get('reason')), None)
            if allowed and rel in third_party:
                print('Accepted: {}: {} ({})'.format(rel, hit, allowed['reason']))
            else:
                errors.append('{}: {}'.format(rel, hit))
    print('Scanned {} files with all rules; {} vendor files with explicit and filename rules'.format(*counts))
    if errors:
        raise ValueError('Forbidden content: ' + '; '.join(errors))


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='replace')
        sys.stderr.reconfigure(errors='replace')
    parser = argparse.ArgumentParser()
    for name in ('repo', 'version', 'default-exe', 'default-info', 'cuda-bin', 'crt-dir', 'python-embed', 'wheels', 'licenses', 'out'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--hybrid-exe')
    parser.add_argument('--hybrid-info')
    parser.add_argument('--forbid', action='append', default=[])
    parser.add_argument('--compress-level', type=int, choices=range(10), default=6)
    a = parser.parse_args()
    if bool(a.hybrid_exe) != bool(a.hybrid_info):
        raise ValueError('Both hybrid inputs are required')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', a.version):
        raise ValueError('Invalid version')
    repo = Path(a.repo).resolve()
    if Path(git(repo, 'rev-parse', '--show-toplevel')).resolve() != repo:
        raise ValueError('--repo must be the root of a git checkout')
    if git(repo, 'status', '--porcelain'):
        raise ValueError('Repository is dirty')
    commit, tree = git(repo, 'rev-parse', 'HEAD'), git(repo, 'rev-parse', 'HEAD^{tree}')
    allow = json.loads(git(repo, 'show', commit + ':packaging/allowlist.json'))
    entries = git(repo, 'ls-tree', '-r', '-z', '--full-tree', commit).split('\0')
    tracked = {}
    for entry in filter(None, entries):
        metadata, path = entry.split('\t', 1)
        tracked[path] = metadata.split(' ', 1)[0]
    selected = set()
    for pattern in allow['patterns']:
        found = [s for s in tracked if matches(s, pattern) and not excluded(s)]
        if not found:
            raise ValueError('Unmatched allowlist pattern: ' + pattern)
        selected.update(found)
    for s in selected:
        if tracked[s] not in ('100644', '100755'):
            raise ValueError('Not a regular repository file: ' + s)
    root = Path(a.out).resolve() / 'stage' / ('fwell-strata-' + a.version)
    root.mkdir(parents=True, exist_ok=False)
    temp = root.parent / ('source-' + uuid.uuid4().hex)
    temp.mkdir()
    archive = temp / 'source.zip'
    try:
        with archive.open('wb') as output:
            subprocess.run(['git', '-C', str(repo), '-c', 'core.autocrlf=false',
                            '-c', 'core.eol=lf', 'archive', '--format=zip', commit],
                           stdout=output, check=True)
        with zipfile.ZipFile(archive) as source:
            for s in sorted(selected):
                target = root / (PurePosixPath(s).name if s.startswith('launchers/') else s)
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(s) as src, target.open('wb') as dest:
                    shutil.copyfileobj(src, dest)
    finally:
        if archive.exists():
            archive.unlink()
        temp.rmdir()
    infos, engines = {}, {}
    for variant in ('default', 'hybrid'):
        exe, info = getattr(a, variant + '_exe'), getattr(a, variant + '_info')
        if not exe:
            continue
        info = json.loads(Path(info).read_text(encoding='utf-8-sig'))
        h = digest(Path(exe))
        if info.get('commit') != commit or info.get('variant') != variant or info.get('exe_sha256') != h:
            raise ValueError('Engine metadata mismatch: ' + variant)
        name = 'strata-' + variant + '.exe'
        (root / 'bin').mkdir(exist_ok=True)
        shutil.copyfile(exe, root / 'bin' / name)
        engines[variant] = {'exe': name, 'sha256': h}
        infos[variant] = info
    write_json(root / 'bin/engines.json', engines)
    dlls = {}
    vendor_files = set()
    for directory, names in ((a.cuda_bin, ('cudart64_12.dll', 'cublas64_12.dll', 'cublasLt64_12.dll')), (a.crt_dir, ('msvcp140.dll', 'msvcp140_atomic_wait.dll', 'vcruntime140.dll', 'vcruntime140_1.dll'))):
        for name in names:
            src = Path(directory) / name
            shutil.copyfile(src, root / 'bin' / name)
            vendor_files.add('bin/' + name)
            dlls[name] = {'sha256': digest(src), 'version': file_version(src)}
    system_dlls = set(('kernel32 user32 advapi32 ws2_32 shell32 ole32 oleaut32 ntdll bcrypt '
                       'crypt32 psapi dbghelp setupapi gdi32 winmm shlwapi version iphlpapi '
                       'mswsock userenv powrprof nvcuda cfgmgr32 secur32 rpcrt4 ucrtbase synchronization').split())
    packaged_dlls = {p.name.lower() for p in (root / 'bin').iterdir() if p.is_file()}
    for info in infos.values():
        for name in info.get('imported_dlls', []):
            lower = name.lower()
            if (lower not in packaged_dlls and not lower.startswith(('api-ms-win-', 'ext-ms-'))
                    and not (lower.endswith('.dll') and lower[:-4] in system_dlls)):
                raise ValueError('Missing runtime DLL: ' + name)
    vendor_files.update(p.relative_to(root).as_posix() for p in extract(Path(a.python_embed), root / 'python'))
    wheels = sorted(Path(a.wheels).glob('*.whl'))
    for wheel in wheels:
        vendor_files.update(p.relative_to(root).as_posix() for p in extract(wheel, root / 'python/Lib/site-packages', True))
    vendor_files.discard('python/python312._pth')
    (root / 'python/python312._pth').write_bytes(b'python312.zip\n.\nLib\\site-packages\n..\n')
    license_dir = Path(a.licenses)
    if not license_dir.is_dir():
        raise ValueError('Licenses directory missing')
    for src in sorted(license_dir.rglob('*')):
        if src.is_file():
            target = root / 'LICENSES' / src.relative_to(license_dir)
            if target.exists():
                if target.read_bytes().replace(b'\r\n', b'\n') != src.read_bytes().replace(b'\r\n', b'\n'):
                    raise ValueError('License collision: ' + str(target))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
    build = {'compress_level': a.compress_level, 'tag': a.version, 'commit': commit, 'tree': tree, 'variants': infos, 'dlls': dlls,
             'python': {'name': Path(a.python_embed).name, 'sha256': digest(Path(a.python_embed))},
             'wheels': [{'name': w.name, 'sha256': digest(w)} for w in wheels],
             'profiles': sorted(p.stem for p in (root / 'profiles').glob('*.json'))}
    write_json(root / 'BUILD-ID.json', build)
    files = sorted((p for p in root.rglob('*') if p.is_file()),
                   key=lambda p: p.relative_to(root).as_posix())
    manifest = ''.join('{}  {}\n'.format(digest(p), p.relative_to(root).as_posix()) for p in files)
    (root / 'MANIFEST.sha256').write_text(manifest, encoding='utf-8', newline='\n')
    third_party = {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()
                   and (p.relative_to(root).as_posix().startswith(('python/', 'engine/third_party/'))
                        or p.parent == root / 'bin' and p.suffix.lower() == '.dll')}
    third_party.update('LICENSES/' + p.relative_to(license_dir).as_posix()
                       for p in license_dir.rglob('*') if p.is_file())
    scan(root, a.forbid, allow.get('exceptions', []), third_party, vendor_files)
    zip_path = Path(a.out).resolve() / ('fwell-strata-' + a.version + '-windows-x64-sm61.zip')
    with zipfile.ZipFile(zip_path, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=a.compress_level) as z:
        for p in sorted((p for p in root.rglob('*') if p.is_file()),
                        key=lambda p: p.relative_to(root).as_posix()):
            zi = zipfile.ZipInfo(p.relative_to(root).as_posix(), (2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o100644 << 16
            zi._compresslevel = a.compress_level
            with p.open('rb') as src, z.open(zi, 'w', force_zip64=True) as dest:
                shutil.copyfileobj(src, dest, 1024 * 1024)
    with zipfile.ZipFile(zip_path) as z:
        expected = dict(line.split('  ', 1)[::-1] for line in manifest.splitlines())
        if set(z.namelist()) != set(expected) | {'MANIFEST.sha256'} or digest_stream(z.open('MANIFEST.sha256')) != hashlib.sha256(manifest.encode()).hexdigest():
            raise ValueError('ZIP manifest mismatch')
        for name, h in expected.items():
            if digest_stream(z.open(name)) != h:
                raise ValueError('ZIP hash mismatch: ' + name)
    build['package'] = {'name': zip_path.name, 'size': zip_path.stat().st_size, 'sha256': digest(zip_path)}
    write_json(Path(a.out) / 'build-info.json', build)
    print(zip_path)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile) as e:
        print('Error: {}'.format(e), file=sys.stderr)
        sys.exit(1)
