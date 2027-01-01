"""Streaming OpenAI-compatible chat client."""
import hashlib
import http.client
import json
import time
from urllib.parse import urlsplit


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _request(url, payload, timeout, cancel=False):
    body = _json(payload)
    result = dict(request_sha256=hashlib.sha256(body).hexdigest(),
                  prompt_sha256=hashlib.sha256(_json({'messages': payload.get('messages', []), 'tools': payload.get('tools', [])})).hexdigest(),
                  send_ns=None, first_generated_ns=None, first_visible_ns=None, stream_end_ns=None,
                  text='', reasoning='', tool_calls=[], usage=None, timings=None, finish_reason=None,
                  done=False, status='error', error=None)
    parts = urlsplit(url)
    conn = (http.client.HTTPSConnection if parts.scheme == 'https' else http.client.HTTPConnection)(parts.hostname, parts.port, timeout=timeout)
    path = parts.path.rstrip('/')
    if not path.endswith('/chat/completions'):
        path += '/v1/chat/completions'
    if parts.query:
        path += '?' + parts.query
    calls = {}
    try:
        result['send_ns'] = time.perf_counter_ns()
        conn.request('POST', path, body=body, headers={'Content-Type': 'application/json', 'Accept': 'text/event-stream'})
        response = conn.getresponse()
        if response.status != 200:
            result['error'] = 'HTTP %s %s' % (response.status, response.reason)
            raise http.client.HTTPException(result['error'])
        data = []
        def event(lines):
            content = '\n'.join(lines)
            if content.strip() == '[DONE]':
                result['done'] = True
                return False
            if not content:
                return False
            chunk = json.loads(content)
            if 'error' in chunk:
                error = chunk['error']
                result['error'] = str(error.get('message', error) if isinstance(error, dict) else error)
                return False
            if chunk.get('usage') is not None:
                result['usage'] = chunk['usage']
            if chunk.get('timings') is not None:
                result['timings'] = chunk['timings']
            generated = False
            for choice in chunk.get('choices', []):
                delta = choice.get('delta') or {}
                text = delta.get('content') or ''
                reasoning = delta.get('reasoning_content') or ''
                tool = delta.get('tool_calls') or []
                now = time.perf_counter_ns() if text or reasoning or tool else None
                if now is not None and result['first_generated_ns'] is None:
                    result['first_generated_ns'] = now
                if text and result['first_visible_ns'] is None:
                    result['first_visible_ns'] = now
                generated |= now is not None
                result['text'] += text
                result['reasoning'] += reasoning
                for item in tool:
                    index = item.get('index', 0)
                    target = calls.setdefault(index, {'index': index, 'id': '', 'type': '', 'function': {'name': '', 'arguments': ''}})
                    for key in ('id', 'type'):
                        if item.get(key):
                            target[key] += item[key]
                    for key in ('name', 'arguments'):
                        target['function'][key] += (item.get('function') or {}).get(key) or ''
                if choice.get('finish_reason') is not None:
                    result['finish_reason'] = choice['finish_reason']
            return generated
        while True:
            line = response.readline()
            if not line:
                if data:
                    event(data)
                result['stream_end_ns'] = time.perf_counter_ns()
                break
            line = line.decode('utf-8').rstrip('\r\n')
            if not line:
                if data and event(data) and cancel and result['error'] is None:
                    result['status'] = 'ok'
                    break
                data = []
            elif line.startswith('data:'):
                data.append(line[5:].removeprefix(' '))
        if not cancel or result['status'] != 'ok':
            result['status'] = 'ok' if result['done'] and result['error'] is None else 'error'
            if not result['done'] and result['error'] is None:
                result['error'] = 'stream ended without [DONE]'
    except (OSError, http.client.HTTPException, ValueError, UnicodeError) as exc:
        result['error'] = str(exc)
    finally:
        conn.close()
        result['tool_calls'] = [calls[k] for k in sorted(calls)]
    usage = result['usage'] or {}
    timings = result['timings'] or {}
    details = usage.get('prompt_tokens_details') or {}
    completion_details = usage.get('completion_tokens_details') or {}
    result.update(prompt_tokens=usage.get('prompt_tokens'), completion_tokens=usage.get('completion_tokens'),
                  reasoning_tokens=completion_details.get('reasoning_tokens'),
                  reused_tokens=timings.get('cache_n', details.get('cached_tokens')),
                  fresh_tokens=timings.get('prompt_n'), engine_prefill_ms=timings.get('prompt_ms'),
                  engine_decode_ms=timings.get('predicted_ms'), engine_generated_tokens=timings.get('predicted_n'),
                  draft_offered=timings.get('draft_n'), draft_accepted=timings.get('draft_n_accepted'))
    return result


def stream_chat(url, payload, timeout=600):
    return _request(url, payload, timeout)


def cancel_after_first(url, payload):
    return _request(url, payload, 600, True)
