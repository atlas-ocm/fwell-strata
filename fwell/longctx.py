"""Deterministic synthetic long-context benchmark inputs."""
import json
import random

WINDOW = 131072
DEFAULT_TARGET = WINDOW - 512 - 512 - 1024
SYSTEM = 'You look up inventory records. Step 1: call lookup_status exactly once, only for the start object. Step 2: after the tool result, do not call any tool and answer with exactly one JSON object {"start": "...", "middle": "...", "end": "...", "status": "..."}. The fields start, middle and end are the values written in the archive for the start, middle and end object, for example VALUE-0A1B2C3D. The field status is the status returned by the tool.'
TOOL = {'type': 'function', 'function': {'name': 'lookup_status', 'description': 'Look up the status of an inventory object.', 'parameters': {'type': 'object', 'properties': {'object_id': {'type': 'string'}}, 'required': ['object_id'], 'additionalProperties': False}}}


def case_facts(seed):
    rng = random.Random(seed)
    ids = ['OBJ-%08X-%s' % (rng.getrandbits(32), suffix) for suffix in ('START', 'MIDDLE', 'END')]
    values = ['VALUE-%08X' % rng.getrandbits(32) for _ in ids]
    status = 'STATUS-%08X' % rng.getrandbits(32)
    return {'object_ids': ids, 'values': dict(zip(ids, values)), 'statuses': {ids[0]: status}, 'status': status}


def make_case(seed, target_tokens=DEFAULT_TARGET, count_tokens=None, use_tool=True):
    if count_tokens is None:
        raise ValueError('count_tokens is required')
    facts = case_facts(seed)
    ids = facts['object_ids']
    values = [facts['values'][ident] for ident in ids]
    tools = [TOOL] if use_tool else []
    limit = min(target_tokens, DEFAULT_TARGET)
    def build(n):
        records = ['Inventory archive: synthetic records.']
        locations = [int(n * fraction) for fraction in (.05, .50, .95)]
        for i in range(n + 1):
            for j, location in enumerate(locations):
                if i == location:
                    records.append('OBJECT %s VALUE %s' % (ids[j], values[j]))
            if i < n:
                # Change a character inside the identifier; never append to a real ID.
                ident = ids[i % 3]
                alternate = '0' if ident[5] != '0' else '1'
                fake = ident[:5] + alternate + ident[6:]
                records.append('OBJECT %s VALUE FILL-%08X inventory record %08X' % (fake, i, (i * 2654435761) & 0xffffffff))
        archive = '\n'.join(records)
        question = SYSTEM + '\nThe start object is %s. The middle object is %s. The end object is %s.' % tuple(ids)
        return archive, [{'role': 'user', 'content': archive + '\n' + question}]
    def measure(n):
        archive, messages = build(n)
        return archive, messages, count_tokens(messages, tools)
    # Two small counts estimate tokens per record before tokenizing the large text.
    low, high = 0, None
    base = measure(0)[2]
    slope = (measure(16)[2] - base) / 16
    if slope <= 0:
        raise ValueError('token counter does not grow with input')
    n = max(0, int((limit - base) / slope))
    for _ in range(10):
        archive, messages, tokens = measure(n)
        if limit - 200 <= tokens <= limit:
            return {'seed': seed, 'archive': archive, 'messages': messages, 'tools': tools, 'prompt_tokens': tokens, **facts}
        if tokens > limit:
            high = n
        else:
            low = n
        estimate = n + int((limit - tokens) / slope)
        if high is not None:
            estimate = max(low + 1, min(high - 1, estimate))
        else:
            estimate = max(n + 1, estimate)
        if estimate == n:
            estimate += -1 if tokens > limit else 1
        n = estimate
    raise ValueError('unable to reach token target within 12 counts')


def first_checks(case, first, counted_tokens):
    calls = first.get('tool_calls') or []
    schema = bool(calls)
    argument = bool(calls)
    for call in calls:
        try:
            function = call['function']
            args = json.loads(function['arguments'])
            valid = function.get('name') == 'lookup_status' and isinstance(args, dict) and set(args) == {'object_id'} and isinstance(args['object_id'], str)
            schema = schema and valid
            argument = argument and valid and args['object_id'] == case['object_ids'][0]
        except (KeyError, TypeError, ValueError):
            schema = argument = False
    prompt, fresh, reused = (first.get(k) for k in ('prompt_tokens', 'fresh_tokens', 'reused_tokens'))
    return {'tool_call_native': bool(calls), 'tool_schema_valid': bool(schema), 'tool_argument_ok': bool(argument),
            'not_truncated': all(type(n) is int for n in (prompt, fresh, reused)) and abs(prompt - counted_tokens) <= 64 and fresh + reused == prompt,
            'cold': type(reused) is int and reused <= 4096}


def check_case(case, first, final, counted_tokens):
    from .tasks import bare
    try:
        answer = json.loads(bare(final.get('text', '')))
        valid = isinstance(answer, dict) and set(answer) == {'start', 'middle', 'end', 'status'}
        if not valid:
            answer = {}
    except (ValueError, TypeError):
        answer, valid = {}, False
    ids = case['object_ids']
    checks = first_checks(case, first, counted_tokens)
    checks.update(json_valid=valid, start_ok=answer.get('start') == case['values'][ids[0]], middle_ok=answer.get('middle') == case['values'][ids[1]], end_ok=answer.get('end') == case['values'][ids[2]], tool_result_used=answer.get('status') == case['status'])
    checks['passed'] = all(checks.values())
    return checks
