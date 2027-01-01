"""Deterministic, non-executing checks for small coding tasks."""
import ast
import json


def bare(answer):
    """Remove whitespace and at most one surrounding Markdown code fence."""
    answer = answer.strip()
    lines = answer.splitlines()
    if len(lines) >= 3 and lines[0].startswith('```') and lines[-1] == '```':
        return '\n'.join(lines[1:-1]).strip()
    return answer


def _tree(answer, keep_docstring=False):
    tree = ast.parse(bare(answer))
    for node in ast.walk(tree):
        if isinstance(node, ast.arg):
            node.annotation = None
        if isinstance(node, ast.FunctionDef):
            node.returns = None
            node.type_comment = None
            if not keep_docstring and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
                node.body = node.body[1:]
    return tree


def _clamp(tree):
    # Interpret a deliberately small language. Model output is never executed.
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        return False
    fn = tree.body[0]
    if fn.name != 'clamp_sum' or [a.arg for a in fn.args.args] != ['a', 'b'] or fn.args.posonlyargs or fn.args.kwonlyargs or fn.args.vararg or fn.args.kwarg or fn.args.defaults or fn.decorator_list:
        return False
    allowed = (ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return,
               ast.If, ast.Constant, ast.Name, ast.Load, ast.BinOp, ast.Add,
               ast.Compare, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq,
               ast.Call, ast.UnaryOp, ast.USub, ast.UAdd, ast.Sub,
               ast.Assign, ast.Store, ast.IfExp, ast.BoolOp, ast.And, ast.Or, ast.Not)
    nodes = list(ast.walk(tree))
    if len(nodes) > 200 or any(not isinstance(n, allowed) for n in nodes):
        return False
    if any(isinstance(n, ast.Constant) and type(n.value) is not int for n in nodes):
        return False
    def expression(n, env):
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            return env[n.id]
        if isinstance(n, ast.UnaryOp):
            v = expression(n.operand, env)
            return not v if isinstance(n.op, ast.Not) else (-v if isinstance(n.op, ast.USub) else v)
        if isinstance(n, ast.BinOp):
            left, right = expression(n.left, env), expression(n.right, env)
            return left - right if isinstance(n.op, ast.Sub) else left + right
        if isinstance(n, ast.IfExp):
            return expression(n.body if expression(n.test, env) else n.orelse, env)
        if isinstance(n, ast.BoolOp):
            value = expression(n.values[0], env)
            for part in n.values[1:]:
                if (isinstance(n.op, ast.And) and not value) or (isinstance(n.op, ast.Or) and value):
                    break
                value = expression(part, env)
            return value
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ('min', 'max') and len(n.args) == 2 and not n.keywords:
            return (min if n.func.id == 'min' else max)(expression(a, env) for a in n.args)
        if isinstance(n, ast.Compare):
            values = [expression(a, env) for a in [n.left, *n.comparators]]
            operations = {ast.Lt: lambda a,b: a < b, ast.LtE: lambda a,b: a <= b,
                          ast.Gt: lambda a,b: a > b, ast.GtE: lambda a,b: a >= b,
                          ast.Eq: lambda a,b: a == b, ast.NotEq: lambda a,b: a != b}
            return all(operations[type(op)](a,b) for op,a,b in zip(n.ops, values, values[1:]))
        raise ValueError('unsupported expression')
    def statements(body, env):
        for n in body:
            if isinstance(n, ast.Return):
                return expression(n.value, env)
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                env[n.targets[0].id] = expression(n.value, env)
            elif isinstance(n, ast.If):
                value = statements(n.body if expression(n.test, env) else n.orelse, env)
                if value is not None:
                    return value
            else:
                raise ValueError('unsupported statement')
        return None
    probes = set(range(-12, 23)) | {-1000000, 1000000}
    for n in nodes:
        if isinstance(n, ast.Constant):
            probes.update((n.value - 1, n.value, n.value + 1, -n.value))
    try:
        return all(type(v := statements(fn.body, {'a': a, 'b': b})) is int and v == max(0, min(10, a+b)) for a in probes for b in probes)
    except (KeyError, TypeError, ValueError, RecursionError):
        return False


def _python(expected):
    def check(answer):
        try:
            tree = _tree(answer, '"""Return x."""' in expected)
            if expected.startswith('def clamp_sum'):
                return _clamp(tree)
            return ast.dump(tree, include_attributes=False) == ast.dump(_tree(expected, '"""Return x."""' in expected), include_attributes=False)
        except (SyntaxError, TypeError, ValueError):
            return False
    return check


def _json(expected):
    def equal(value, wanted, numeric=False):
        if numeric and type(value) in (int, float) and type(wanted) in (int, float):
            return value == wanted
        if type(value) is not type(wanted):
            return False
        if isinstance(wanted, dict):
            return value.keys() == wanted.keys() and all(equal(value[k], v, k == 'unit_price') for k, v in wanted.items())
        if isinstance(wanted, list):
            return len(value) == len(wanted) and all(equal(a, b) for a, b in zip(value, wanted))
        return value == wanted
    def check(answer):
        try:
            value = json.loads(bare(answer))
            return equal(value, expected)
        except (ValueError, TypeError):
            return False
    return check


_SPECS = [
    ('rename', 'Rename function old to new: def old(x): return x + 1. Return Python source.', 'def new(x): return x + 1', 'def old(x): return x + 1', _python),
    ('clamp', 'Write Python function clamp_sum(a, b) returning the sum clamped to 0..10.', 'def clamp_sum(a, b): return max(0, min(10, a + b))', 'def clamp_sum(a, b): return a + b', _python),
    ('docstring', 'Add the docstring "Return x." to: def identity(x): return x. Return Python source.', 'def identity(x):\n    """Return x."""\n    return x', 'def identity(x): return x', _python),
    ('schema', 'Return a JSON object with exactly the keys "name" ("bolt") and "count" (integer 3).', '{"name":"bolt","count":3}', '{"name":"bolt","count":4}', _json),
    ('transform', 'Return JSON: double each number in [1,2,3], preserving order.', '[2,4,6]', '[1,2,3]', _json),
    ('unit_price', 'Three items cost 12 dollars. Return a JSON object with exactly the key "unit_price" and its numeric value.', '{"unit_price":4}', '{"unit_price":12}', _json),
    ('ordering', 'Return a JSON list of A, B, C if B follows A and C precedes A.', '["C","A","B"]', '["A","B","C"]', _json),
    ('lookup', 'For lookup_status with object_id "item-7", return JSON with exactly keys "name" and "arguments"; arguments has exactly key "object_id".', '{"name":"lookup_status","arguments":{"object_id":"item-7"}}', '{"name":"lookup_status","arguments":{"object_id":"item-8"}}', _json),
]


def _make(spec):
    ident, prompt, good, bad, factory = spec
    expected = json.loads(good) if factory is _json else good
    return {'id': ident, 'prompt': prompt + ' Give only the bare answer, without explanation or Markdown fences.', 'checker': factory(expected), 'good': good, 'bad': bad}


TASKS = [_make(spec) for spec in _SPECS]

# Preserve the original fixtures and cover alternative clamp forms and near misses.
_clamp_task = next(task for task in TASKS if task['id'] == 'clamp')
_clamp_task['more_good'] = [
    'def clamp_sum(a, b):\n    total = a + b\n    return max(0, min(10, total))',
    'def clamp_sum(a, b): return 0 if a+b < 0 else (10 if a+b > 10 else a+b)',
    'def clamp_sum(a: int, b: int) -> int: return min(max(b + a, 0), 10)',
    'def clamp_sum(a, b):\n    if a + b < 0: return 0\n    elif a + b > 10: return 10\n    else: return a + b',
]
_clamp_task['more_bad'] = [
    'def clamp_sum(a, b): return min(0, max(10, a + b))',
    'def clamp_sum(a, b):\n    if a + b < 0: return 0\n    if a + b > 10: return 11\n    return a + b',
]
