"""Command line benchmark orchestration."""
import argparse
import hashlib
import importlib.util
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import client, machine

ITEMS = {'P1': 'P1_tiny_decode', 'P2': 'P2_small_code', 'P3-first': 'P3_medium_4k', 'P4': 'P4_large_16k', 'P5': 'P5_huge_52k_needle', 'P3-primer': 'P3_medium_4k'}
QUICK_STEPS = ['P1', 'P3-first', 'warm0', 'warm1', 'warm2']
FULL_STEPS = ['P1', 'P2', 'P3-first', 'P4', 'P5', 'P3-primer', 'warm0', 'warm1', 'warm2', 'warm3', 'warm4']


def plan(mode, engine='default', hybrid=True, only_default=False):
    order = (['A', 'B', 'B', 'A'] if hybrid and not only_default else ['A', 'A']) if mode == 'full' else (['B'] if engine == 'hybrid' else ['A'])
    if mode == 'long':
        from .tasks import TASKS
        steps = ['seed%s-%s' % (seed, turn) for seed in (11, 22, 33) for turn in ('reset', 'turn1', 'turn2')] + ['short-after-long'] + ['task-' + task['id'] for task in TASKS]
    else:
        steps = FULL_STEPS if mode == 'full' else QUICK_STEPS
    return [{'process': i, 'position': i, 'profile': letter, 'steps': list(steps)} for i, letter in enumerate(order)]


def sanitize_config(value, root, data):
    if isinstance(value, dict):
        return {k: sanitize_config(v, root, data) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_config(v, root, data) for v in value]
    if isinstance(value, str):
        for path, replacement in sorted(((str(root), '<ROOT>'), (str(data), '<DATA>')), key=lambda p: len(p[0]), reverse=True):
            if path:
                value = value.replace(path, replacement).replace(path.replace('\\', '/'), replacement)
        return value
    return value


def load_prompts(data_dir, lock):
    entry = next(item for item in lock['inputs'] if item['id'] == 'bench_p1p5')
    path = Path(data_dir) / 'run_5prompt_bench.py'
    if hashlib.sha256(path.read_bytes()).hexdigest().lower() != entry['sha256'].lower():
        raise ValueError('benchmark prompt script SHA-256 mismatch')
    spec = importlib.util.spec_from_file_location('_fwell_verified_prompts', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build_prompts('bench-v1')


def payload(item):
    return {'model': 'qwen4-35b-a3b-iq4_xs', 'messages': item['messages'], 'max_tokens': item['max_tokens'], 'temperature': 0.0, 'top_p': 1.0, 'seed': 42, 'stream': True, 'stream_options': {'include_usage': True}, 'cache_prompt': False, 'chat_template_kwargs': {'enable_thinking': False}}


def needle_checks(item, response):
    needles = item['needles']
    if isinstance(needles, dict):
        needles = list(needles.values())
    visible = response.get('text', '')
    combined = visible + response.get('reasoning', '')
    return {'needle1_visible': needles[0] in visible, 'needle2_visible': needles[1] in visible, 'needles_any': all(n in combined for n in needles)}


def _write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')


def _long_payload(messages, max_tokens=512, tools=None):
    value = {'model': 'qwen4-35b-a3b-iq4_xs', 'messages': messages,
             'max_tokens': max_tokens, 'temperature': 0.0, 'top_p': 1.0,
             'seed': 42, 'stream': True, 'stream_options': {'include_usage': True},
             'reasoning_effort': 'low'}
    if tools:
        value['tools'] = tools
    return value


def _long_requests(server, count_tokens=None, target_tokens=None):
    from . import longctx, tasks
    import urllib.request
    def counter(messages, tools):
        body = {'model': 'qwen4-35b-a3b-iq4_xs', 'max_tokens': 512,
                'messages': messages, 'system': longctx.SYSTEM, 'tools': [{'name': t['function']['name'],
                    'description': t['function']['description'],
                    'input_schema': t['function']['parameters']} for t in tools],
                'output_config': {'effort': 'low'}}
        request = urllib.request.Request(server.url + '/v1/messages/count_tokens',
            data=json.dumps(body).encode('utf-8'), headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=3600) as response:
            return json.load(response)['input_tokens']
    def send(messages, max_tokens=512, tools=None):
        return client.stream_chat(server.url, _long_payload(messages, max_tokens, tools), 3600)
    pid = server.pid
    for seed in (11, 22, 33):
        prefix = 'seed%s-' % seed
        yield prefix + 'reset', send([{'role': 'user', 'content': 'Say RESET, a word unrelated to inventory.'}], 16), {}
        case = longctx.make_case(seed, longctx.DEFAULT_TARGET if target_tokens is None else target_tokens, count_tokens or counter)
        messages = [{'role': 'system', 'content': longctx.SYSTEM}, *case['messages']]
        first = send(messages, tools=case['tools'])
        yield prefix + 'turn1', first, longctx.first_checks(case, first, case['prompt_tokens'])
        calls = first.get('tool_calls') or []
        if calls:
            messages.append({'role': 'assistant', 'content': first.get('text') or None, 'tool_calls': calls})
            for call in calls:
                try:
                    args = json.loads(call['function']['arguments'])
                    status = case['statuses'].get(args.get('object_id')) if isinstance(args, dict) else None
                except (KeyError, TypeError, ValueError):
                    status = None
                result = {'status': status} if status is not None else {'error': 'not found'}
                messages.append({'role': 'tool', 'tool_call_id': call.get('id', ''), 'content': json.dumps(result)})
        else:
            messages.append({'role': 'user', 'content': 'Answer with exactly one JSON object with start, middle and end values, without a status.'})
        final = send(messages, tools=case['tools'])
        yield prefix + 'turn2', final, longctx.check_case(case, first, final, case['prompt_tokens'])
    response = send([{'role': 'user', 'content': 'Reply with exactly the fixed word READY.'}], 512)
    yield 'short-after-long', response, {'short_after_long_ok': tasks.bare(response.get('text', '')) == 'READY', 'same_pid': server.pid == pid and server.process.poll() is None}
    for task in tasks.TASKS:
        response = send([{'role': 'user', 'content': task['prompt']}])
        yield 'task-' + task['id'], response, {'correct': task['checker'](response.get('text', ''))}


def run(mode, engine='default', only_default=False, port=18141, out=None, count_tokens=None, target_tokens=None):
    from . import paths, runtime, results
    root, data = Path(paths.ROOT), paths.data_dir()
    if data is None or not (Path(data) / 'prepared.json').is_file():
        raise ValueError('Model is not prepared; run Prepare-Model.cmd')
    lock = json.loads((root / 'models.lock.json').read_text(encoding='utf-8'))
    engines = json.loads((root / 'bin' / 'engines.json').read_text(encoding='utf-8'))
    if engine not in engines:
        raise ValueError('engine is not installed: ' + engine)
    prompts = load_prompts(data, lock) if mode != 'long' else {}
    if isinstance(prompts, list):
        prompts = {item['id']: item for item in prompts}
    planned = plan(mode, engine, 'hybrid' in engines, only_default)
    profiles = {key: name for key, name in (('A', 'default'), ('B', 'hybrid')) if any(p['profile'] == key for p in planned)}
    engines = {name: engines[name] for name in profiles.values()}
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    run_dir = Path(out) if out else paths.results_dir() / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / 'responses').mkdir()
    utilization = machine.gpu_busy()
    if utilization is not None and utilization > 20:
        print('Warning: GPU utilization is %s%% (exceeds 20%%).' % utilization)
    metadata = {'schema': 1, 'run_id': run_id, 'mode': mode, 'method_id': 'fwell-long-v1' if mode == 'long' else 'p1p5-v1', 'order': [p['profile'] for p in planned], 'profiles': profiles, 'engines': engines, 'inputs': {x['id']: x.get('sha256') for x in lock['inputs']}, 'machine': machine.facts(), 'planned': planned, 'clock': {'source': 'perf_counter_ns', 'resolution_ns': int(max(1, round(time.get_clock_info('perf_counter').resolution * 1e9)))}}
    _write(run_dir / 'run.json', metadata)
    seed_checks = {}
    with machine.Sampler(run_dir / 'machine.jsonl'), open(run_dir / 'requests.jsonl', 'w', encoding='utf-8', newline='\n') as log:
        for process in planned:
            process_dir = run_dir / ('process-%s' % process['process'])
            with runtime.Server(profiles[process['profile']], 'coding' if mode == 'long' else 'bench-p3', process_dir, port) as server:
                metadata['machine']['max_context'] = getattr(server, 'health', {}).get('max_context')
                _write(run_dir / 'run.json', metadata)
                _write(run_dir / ('config-%s.json' % process['process']), sanitize_config(server.config, root, data))
                def normal_requests():
                    for step in process['steps']:
                        item = prompts[ITEMS.get(step, 'P3_medium_4k')]
                        response = client.stream_chat(server.url, payload(item), 3600 if step in ('P4', 'P5') else 600)
                        yield step, response, needle_checks(item, response) if step == 'P5' else {}
                requests = _long_requests(server, count_tokens, target_tokens) if mode == 'long' else normal_requests()
                for step, response, checks in requests:
                    _write(run_dir / 'responses' / ('%s-%s.json' % (process['process'], step)), response)
                    record = dict(response)
                    text = record.pop('text', '')
                    record.pop('reasoning', None)
                    record.pop('tool_calls', None)
                    memory = getattr(server, 'memory', None) or {}
                    record.update(expert_source=memory.get('expert_source'), gpu_slots=memory.get('gpu_slots'))
                    record.update(schema=1, run_id=run_id, process=process['process'], position=process['position'], profile=process['profile'], engine_sha256=server.engine_sha256, step=step, phase='other' if mode == 'long' else ('warm' if step.startswith('warm') else ('primer' if step == 'P3-primer' else 'cold')), repeat=int(step[4:]) if step.startswith('warm') else None, checks=checks, output_sha256=hashlib.sha256(text.encode('utf-8')).hexdigest())
                    log.write(json.dumps(record, ensure_ascii=False) + '\n')
                    log.flush()
                    if step.endswith('-turn2'):
                        seed_checks[step] = checks
                    if response['status'] != 'ok':
                        raise RuntimeError('%s failed: %s' % (step, response['error']))
    problems = results.validate_run(run_dir, check_hashes=False)
    if problems:
        raise RuntimeError('run validation failed: ' + '; '.join(problems))
    markdown = results.render_markdown(results.summarize(run_dir))
    (run_dir / 'summary.md').write_text(markdown, encoding='utf-8', newline='\n')
    print(markdown)
    if mode == 'long':
        failed = ['%s: %s' % (step, ', '.join(k for k,v in checks.items() if not v)) for step, checks in seed_checks.items() if not checks['passed']]
        print('128K check: ' + ('NOT PASSED; ' + '; '.join(failed) if failed else 'PASSED'))
    try:
        names = ['run.json', 'requests.jsonl'] + ['responses/' + path.name for path in sorted((run_dir / 'responses').glob('*.json'))]
        _write(run_dir / 'checksums.json', {name: hashlib.sha256((run_dir / name).read_bytes()).hexdigest() for name in names})
    except KeyboardInterrupt:
        (run_dir / 'checksums.json').unlink(missing_ok=True)
        raise
    return run_dir


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['quick', 'full', 'long'])
    parser.add_argument('engine', nargs='?', choices=['default', 'hybrid'], default='default')
    parser.add_argument('--only', choices=['default'])
    parser.add_argument('--port', type=int, default=18141)
    parser.add_argument('--out')
    args = parser.parse_args(argv)
    try:
        run(args.mode, args.engine, args.only == 'default', args.port, args.out)
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        print('Benchmark incomplete: %s' % (str(exc) or 'interrupted'), file=sys.stderr)
        return 1


if __name__ == '__main__':
    from .console import hold_if_own_window
    try:
        sys.exit(main())
    finally:
        hold_if_own_window()
