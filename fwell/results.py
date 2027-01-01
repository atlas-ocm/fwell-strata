"""Offline validation and reporting for benchmark results."""

import argparse
import csv
import hashlib
import json
import re
import statistics
import sys
from pathlib import Path, PureWindowsPath

SCHEMA = 1
RECORD_KEYS = ("schema run_id process position profile engine_sha256 step phase repeat "
               "request_sha256 prompt_sha256 send_ns first_generated_ns first_visible_ns "
               "stream_end_ns prompt_tokens reused_tokens fresh_tokens completion_tokens "
               "reasoning_tokens finish_reason engine_prefill_ms engine_decode_ms "
               "engine_generated_tokens draft_offered draft_accepted checks output_sha256 "
               "status error").split()
RUN_KEYS = "schema run_id mode method_id order profiles engines inputs machine planned clock".split()


def _read(path):
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _load(run_dir, problems):
    root = Path(run_dir)
    try:
        run = _read(root / "run.json")
        if not isinstance(run, dict):
            raise ValueError("expected an object")
    except (OSError, ValueError, UnicodeError) as exc:
        problems.append(f"run.json: {exc}")
        run = {}
    records = []
    try:
        with (root / "requests.jsonl").open(encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):
                try:
                    record = json.loads(line)
                    if not isinstance(record, dict):
                        raise ValueError("expected an object")
                    records.append((line_no, record))
                except ValueError as exc:
                    problems.append(f"requests.jsonl line {line_no}: {exc}")
    except (OSError, UnicodeError) as exc:
        problems.append(f"requests.jsonl: {exc}")
    return run, records


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 and value < float("inf")


def _audit_response(root, rec, mode, problem):
    from . import longctx, tasks
    process, step = rec.get('process'), rec.get('step')
    if not _integer(process) or not isinstance(step, str) or Path(step).name != step or PureWindowsPath(step).name != step:
        problem('invalid response filename')
        return
    path = root / 'responses' / f'{process}-{step}.json'
    def read_response(path):
        try:
            response = _read(path)
            if not isinstance(response, dict):
                raise ValueError('expected an object')
            return response
        except (OSError, ValueError, UnicodeError, RecursionError) as exc:
            problem(f'{path.relative_to(root)}: {exc}')
            return None
    response = read_response(path)
    if response is None:
        return
    for key, value in response.items():
        if key not in ('text', 'reasoning', 'tool_calls') and (key not in rec or rec[key] != value):
            problem(f'{key} differs from the stored response')
    text = response.get('text', '')
    if not isinstance(text, str):
        problem(f'{path.relative_to(root)}: invalid text')
        return
    try:
        digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
    except UnicodeError as exc:
        problem(f'{path.relative_to(root)}: {exc}')
        return
    if rec.get('output_sha256') != digest:
        problem('output_sha256 differs from the stored response')
    for group, pairs in (('usage', (('prompt_tokens', 'prompt_tokens'), ('completion_tokens', 'completion_tokens'))),
                         ('timings', (('cache_n', 'reused_tokens'), ('prompt_n', 'fresh_tokens'), ('prompt_ms', 'engine_prefill_ms'), ('predicted_ms', 'engine_decode_ms'), ('predicted_n', 'engine_generated_tokens')))):
        values = rec.get(group)
        if isinstance(values, dict):
            for source, target in pairs:
                if values.get(source) is not None and rec.get(target) is not None and values[source] != rec[target]:
                    problem(f'{group}.{source} differs from {target}')
    checks = rec.get('checks')
    if mode != 'long' or not isinstance(checks, dict):
        return
    try:
        calculated = {}
        match = re.fullmatch(r'seed(\d+)-turn([12])', step)
        if match:
            case = longctx.case_facts(int(match[1]))
            first = response if match[2] == '1' else read_response(root / 'responses' / f'{process}-seed{match[1]}-turn1.json')
            if first is None:
                return
            calculated = longctx.first_checks(case, first, 0) if match[2] == '1' else longctx.check_case(case, first, response, 0)
            calculated.pop('not_truncated')
            if 'passed' in calculated:
                calculated['passed'] = all(calculated[k] for k in calculated if k != 'passed') and checks.get('not_truncated') is True
        elif step.startswith('task-'):
            task = next((t for t in tasks.TASKS if t['id'] == step[5:]), None)
            if task:
                calculated = {'correct': task['checker'](text)}
        elif step == 'short-after-long':
            calculated = {'short_after_long_ok': tasks.bare(text) == 'READY'}
        for key, value in calculated.items():
            if key not in checks or checks[key] is not value:
                problem(f'{key} does not match the stored response')
        if match:
            for key in checks.keys() - calculated.keys() - {'not_truncated'}:
                problem(f'{key} does not match the stored response')
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError, RecursionError) as exc:
        problem(f'{path.relative_to(root)}: malformed response: {exc}')


def validate_run(run_dir, check_hashes=True):
    problems = []
    run, records = _load(run_dir, problems)
    for key in RUN_KEYS:
        if key not in run:
            problems.append(f"run.json: missing {key}")
    types = {"run_id": str, "mode": str, "method_id": str, "order": list,
             "profiles": dict, "engines": dict, "inputs": dict, "machine": dict,
             "planned": list, "clock": dict}
    if not _integer(run.get("schema")) or run.get("schema") != SCHEMA:
        problems.append("run.json: invalid schema")
    for key, kind in types.items():
        if not isinstance(run.get(key), kind):
            problems.append(f"run.json: invalid {key}")
    if run.get("mode") not in ("quick", "full", "long"):
        problems.append("run.json: invalid mode")
    clock = run.get("clock")
    if not isinstance(clock, dict) or not isinstance(clock.get("source"), str) or not _integer(clock.get("resolution_ns")) or clock["resolution_ns"] <= 0:
        problems.append("run.json: invalid clock")
    profiles = run.get("profiles") if isinstance(run.get("profiles"), dict) else {}
    engines = run.get("engines") if isinstance(run.get("engines"), dict) else {}
    order = run.get("order") if isinstance(run.get("order"), list) else []
    planned = run.get("planned") if isinstance(run.get("planned"), list) else []
    expected = []
    for i, plan in enumerate(planned):
        if not isinstance(plan, dict) or not all(k in plan for k in ("process", "position", "profile", "steps")) or not isinstance(plan.get("steps"), list):
            problems.append(f"run.json planned {i}: invalid plan")
            continue
        if not _integer(plan["process"]) or not _integer(plan["position"]) or not isinstance(plan["profile"], str) or not all(isinstance(s, str) for s in plan["steps"]):
            problems.append(f"run.json planned {i}: invalid types")
            continue
        if plan["profile"] not in profiles or i >= len(order) or order[i] != plan["profile"]:
            problems.append(f"run.json planned {i}: profile does not match order")
        for step in plan["steps"]:
            expected.append((plan["process"], plan["position"], plan["profile"], step))
    if len(order) != len(planned):
        problems.append("run.json: order and planned lengths differ")
    for label, name in profiles.items():
        if not isinstance(name, str) or name not in engines or not isinstance(engines.get(name), dict) or not isinstance(engines[name].get("sha256"), str):
            problems.append(f"run.json profile {label}: invalid engine")
    if len(records) != len(expected):
        problems.append(f"requests.jsonl: expected {len(expected)} records, found {len(records)}")
    actual = [tuple(r.get(k) for k in ("process", "position", "profile", "step")) for _, r in records]
    for identity in expected:
        if identity not in actual:
            problems.append(f"requests.jsonl: missing planned record {identity}")
    seen_steps = {}
    shared_prompt = None
    warm_tokens = None
    previous_end = {}
    nullable_ints = "first_generated_ns first_visible_ns prompt_tokens reused_tokens fresh_tokens completion_tokens reasoning_tokens engine_generated_tokens draft_offered draft_accepted repeat".split()
    nullable_numbers = ("engine_prefill_ms", "engine_decode_ms")
    for index, (line, rec) in enumerate(records):
        where = f"requests.jsonl line {line} ({rec.get('process')}, {rec.get('step')})"
        def problem(message):
            problems.append(f"{where}: {message}")
        _audit_response(Path(run_dir), rec, run.get('mode'), problem)
        for key in RECORD_KEYS:
            if key not in rec:
                problem(f"missing {key}")
        if not _integer(rec.get("schema")) or rec.get("schema") != SCHEMA:
            problem("invalid schema")
        for key in ("run_id", "profile", "engine_sha256", "step", "phase", "request_sha256", "prompt_sha256", "output_sha256", "status"):
            if not isinstance(rec.get(key), str):
                problem(f"invalid {key}")
        for key in ("process", "position", "send_ns", "stream_end_ns"):
            if not _integer(rec.get(key)) or rec[key] < 0:
                problem(f"invalid {key}")
        for key in nullable_ints:
            if rec.get(key) is not None and (not _integer(rec[key]) or rec[key] < 0):
                problem(f"invalid {key}")
        for key in nullable_numbers:
            if rec.get(key) is not None and not _number(rec[key]):
                problem(f"invalid {key}")
        for key in ("finish_reason", "error"):
            if rec.get(key) is not None and not isinstance(rec[key], str):
                problem(f"invalid {key}")
        checks = rec.get("checks")
        if not isinstance(checks, dict) or any(not isinstance(k, str) or not isinstance(v, bool) for k, v in checks.items()):
            problem("invalid checks")
        if rec.get("status") not in ("ok", "error") or rec.get("phase") not in ("cold", "warm", "primer", "other"):
            problem("invalid status or phase")
        if rec.get("run_id") != run.get("run_id"):
            problem("unknown run_id")
        identity = tuple(rec.get(k) for k in ("process", "position", "profile", "step"))
        if index >= len(expected) or identity != expected[index]:
            problem(f"unexpected record; expected {expected[index] if index < len(expected) else 'end of file'}")
        profile = rec.get("profile")
        name = profiles.get(profile) if isinstance(profile, str) else None
        engine = engines.get(name) if isinstance(name, str) else None
        if not isinstance(engine, dict) or rec.get("engine_sha256") != engine.get("sha256"):
            problem("engine_sha256 does not match profile")
        step = rec.get("step")
        if isinstance(step, str):
            repeat = int(step[4:]) if step.startswith("warm") and step[4:].isdigit() else None
            if rec.get("repeat") != repeat:
                problem("repeat does not match step")
            signature = tuple(rec.get(k) for k in ("request_sha256", "prompt_sha256", "prompt_tokens"))
            if step in seen_steps and signature != seen_steps[step]:
                problem("request or prompt differs for the same step")
            seen_steps.setdefault(step, signature)
            if step.startswith("warm") or step in ("P3-first", "P3-primer"):
                if shared_prompt is None:
                    shared_prompt = rec.get("prompt_sha256")
                elif rec.get("prompt_sha256") != shared_prompt:
                    problem("P3 prompt differs")
            if step == "P3-first" and (rec.get("phase") != "cold" or rec.get("reused_tokens") != 0):
                problem("P3-first must be cold with zero reused tokens")
            if step == "P3-primer" and rec.get("phase") == "warm":
                problem("primer cannot be warm")
            if step.startswith("warm"):
                if rec.get("phase") != "warm":
                    problem("warm step must have warm phase")
                tokens = (rec.get("reused_tokens"), rec.get("fresh_tokens"))
                if warm_tokens is not None and warm_tokens != tokens:
                    problem("warm token counts differ")
                warm_tokens = tokens
        vals = [rec.get(k) for k in ("prompt_tokens", "reused_tokens", "fresh_tokens")]
        if all(_integer(v) for v in vals) and vals[0] != vals[1] + vals[2]:
            problem("prompt_tokens does not equal reused_tokens + fresh_tokens")
        send, first, visible, end = (rec.get(k) for k in ("send_ns", "first_generated_ns", "first_visible_ns", "stream_end_ns"))
        times = [x for x in (send, first, visible, end) if x is not None]
        if all(_integer(x) for x in times) and times != sorted(times):
            problem("timestamps out of order")
        process = rec.get("process")
        if _integer(process) and _integer(send) and _integer(end):
            if process in previous_end and send < previous_end[process]:
                problem("requests overlap or are out of order")
            previous_end[process] = end
        pre, dec = rec.get("engine_prefill_ms"), rec.get("engine_decode_ms")
        if _integer(send) and _integer(end) and _number(pre) and _number(dec):
            duration, engine_ms = (end - send) / 1e6, pre + dec
            if duration < engine_ms * .95 - 50 or duration > engine_ms * 1.1 + 2000:
                problem("client interval inconsistent with engine duration")
    if check_hashes:
        try:
            checksums = _read(Path(run_dir) / "checksums.json")
            if not isinstance(checksums, dict):
                raise ValueError("expected an object")
            for filename in dict.fromkeys(["run.json", "requests.jsonl", *checksums]):
                if not isinstance(filename, str) or Path(filename).is_absolute() or PureWindowsPath(filename).is_absolute() or '..' in PureWindowsPath(filename).parts or '..' in Path(filename).parts:
                    problems.append(f"checksums.json: invalid path {filename}")
                    continue
                try:
                    digest = hashlib.sha256((Path(run_dir) / filename).read_bytes()).hexdigest()
                    if checksums.get(filename) != digest:
                        problems.append(f"checksums.json: {filename} hash mismatch")
                except OSError as exc:
                    problems.append(f"checksums.json: {filename}: {exc}")
        except (OSError, ValueError, UnicodeError) as exc:
            problems.append(f"checksums.json: {exc}")
    return problems


def _median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def _ratio(numerator, denominator, scale=1):
    return numerator * scale / denominator if numerator is not None and denominator is not None and denominator > 0 else None


def _interval(rec, start, end):
    a, b = rec.get(start), rec.get(end)
    return (b - a) / 1e6 if _integer(a) and _integer(b) and b >= a else None


def _client_rate(rec):
    count = rec.get("completion_tokens")
    duration = _interval(rec, "first_generated_ns", "stream_end_ns")
    return _ratio(count - 1, duration, 1000) if _integer(count) and count > 1 else None


def _aggregate(records, num, den, scale):
    pairs = [(r.get(num), r.get(den)) for r in records]
    pairs = [(a, b) for a, b in pairs if _number(a) and _number(b)]
    return _ratio(sum(a for a, b in pairs), sum(b for a, b in pairs), scale) if pairs else None


def summarize(run_dir):
    load_problems = []
    run, numbered = _load(run_dir, load_problems)
    records = [r for _, r in numbered]
    summary = {"run_id": run.get("run_id"), "mode": run.get("mode"), "profiles": {}, "warnings": load_problems}
    for process in dict.fromkeys(r.get("process") for r in records if _integer(r.get("process")) and r.get("expert_source") == "files"):
        summary["warnings"].append(f"process {process}: not enough free RAM; part of the experts was read from disk, so these speeds are not comparable")
    for line, rec in numbered:
        failures = [str(k) for k, v in rec.get("checks", {}).items() if v is False] if isinstance(rec.get("checks"), dict) else []
        if rec.get("status") == "error" or rec.get("finish_reason") is None or failures:
            summary["warnings"].append(f"line {line} process {rec.get('process')} {rec.get('step')}: status={rec.get('status')}, finish_reason={rec.get('finish_reason')}, failed checks={', '.join(failures) or 'none'}")
    if run.get("mode") == "long":
        summary["records"] = records
        return summary
    profiles = run.get("profiles", {})
    if not isinstance(profiles, dict):
        return summary
    for label in profiles:
        selected = [r for r in records if r.get("profile") == label]
        if not selected:
            continue
        warm = [r for r in selected if isinstance(r.get("step"), str) and r["step"].startswith("warm")]
        first = [r for r in selected if r.get("step") == "P3-first"]
        rates = [_client_rate(r) for r in warm]
        usable = [v for v in rates if v is not None]
        processes = {}
        for process in dict.fromkeys(r.get("process") for r in selected if _integer(r.get("process"))):
            group = [r for r in selected if r.get("process") == process]
            first_group = next((r for r in group if r.get("step") == "P3-first"), None)
            warm_rates = [_client_rate(r) for r in group if isinstance(r.get("step"), str) and r["step"].startswith("warm")]
            processes[str(process)] = {"position": group[0].get("position"), "first_p3_decode_tps": _client_rate(first_group) if first_group else None, "warm_rates": warm_rates, "warm_median": _median(warm_rates), "expert_source": "files" if any(r.get("expert_source") == "files" for r in group) else next((r.get("expert_source") for r in group if r.get("expert_source") == "ram"), None), "gpu_slots": next((r.get("gpu_slots") for r in group if r.get("gpu_slots") is not None), None)}
        summary["profiles"][label] = {"name": profiles[label], "processes": processes,
            "warm_client_decode_tps_median": _median(rates), "warm_client_decode_tps_min": min(usable) if usable else None,
            "warm_client_decode_tps_max": max(usable) if usable else None,
            "warm_engine_decode_tps": _aggregate(warm, "engine_generated_tokens", "engine_decode_ms", 1000),
            "warm_ttft_ms_median": _median([_interval(r, "send_ns", "first_generated_ns") for r in warm]),
            "warm_http_ms_median": _median([_interval(r, "send_ns", "stream_end_ns") for r in warm]),
            "first_p3_ttft_ms": _median([_interval(r, "send_ns", "first_generated_ns") for r in first]),
            "first_p3_fresh_prefill_tps": _aggregate(first, "fresh_tokens", "engine_prefill_ms", 1000),
            "p5": [r.get("checks") for r in selected if r.get("step") == "P5"],
            "mtp_acceptance_pct": _aggregate(warm, "draft_accepted", "draft_offered", 100)}
    if "A" in summary["profiles"] and "B" in summary["profiles"]:
        a, b = summary["profiles"]["A"], summary["profiles"]["B"]
        changes = {}
        for key in a:
            av, bv = a[key], b.get(key)
            if ("_tps" in key or "_ms" in key or key.endswith("_pct")) and isinstance(av, (int, float)) and isinstance(bv, (int, float)):
                av, bv = round(av, 2), round(bv, 2)
                changes[key] = (bv / av - 1) * 100 if av else None
        av, bv = a["warm_client_decode_tps_median"], b["warm_client_decode_tps_median"]
        difference = abs(av - bv) if av is not None and bv is not None else None
        spreads = []
        for profile in (a, b):
            medians = [p["warm_median"] for p in profile["processes"].values() if p["warm_median"] is not None]
            if len(medians) >= 2:
                spreads.append(max(medians) - min(medians))
        spread = max(spreads) if spreads else None
        summary["comparison"] = {"change_pct": changes, "between_profile_difference": difference,
                                 "largest_within_profile_difference": spread,
                                 "spread_exceeds_difference": spread > difference if spread is not None and difference is not None else None}
    summary["null_reason"] = "A value is null when measurements are missing or a denominator is zero."
    return summary


def render_markdown(summary):
    lines = [f"# Benchmark results: {summary.get('run_id') or 'unknown'}", ""]
    profiles = summary.get("profiles", {})
    if profiles:
        labels = list(profiles)
        lines += ["| Metric | " + " | ".join(labels) + (" | Change %" if "comparison" in summary else "") + " |",
                  "| --- | " + " | ".join("---" for _ in labels) + (" | ---" if "comparison" in summary else "") + " |"]
        metrics = [k for k in next(iter(profiles.values())) if k not in ("name", "processes")]
        def display(v):
            if v is None:
                return "-"
            if isinstance(v, float):
                return f"{v:.2f}"
            return str(v).replace("|", "\\|")
        for key in metrics:
            row = [(_p5(profiles[label].get(key)) if key == 'p5' else display(profiles[label].get(key))) for label in labels]
            if "comparison" in summary:
                row.append(display(summary["comparison"]["change_pct"].get(key)))
            lines.append("| " + key + " | " + " | ".join(row) + " |")
        lines += ["", "| Profile | Process | Position | First P3 decode tps | Warm rates | Warm median | Experts | GPU slots |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for label, profile in profiles.items():
            for process, data in profile["processes"].items():
                experts = {'ram': 'RAM', 'files': 'disk'}.get(data.get('expert_source'), '')
                slots = data.get('gpu_slots')
                lines.append(f"| {label} | {process} | {data['position']} | {display(data['first_p3_decode_tps'])} | {', '.join(display(v) for v in data['warm_rates'])} | {display(data['warm_median'])} | {experts} | {slots if slots is not None else ''} |")
        if "comparison" in summary:
            measured = [f"{label}: " + ', '.join(f"process {number}, position {data['position']}" for number, data in profile['processes'].items() if data['first_p3_decode_tps'] is not None) for label, profile in profiles.items()]
            lines += ["", "First P3 comparison measured between " + '; '.join(measured) + '.']
            comp = summary["comparison"]
            lines += ["", f"Between-profile difference: {display(comp['between_profile_difference'])}; largest within-profile difference: {display(comp['largest_within_profile_difference'])}; spread exceeds difference: {display(comp['spread_exceeds_difference'])}."]
    if "records" in summary:
        def shown(value):
            return '-' if value is None else f'{value:.2f}'
        def check_text(checks):
            return ', '.join(f"{name}: {'passed' if ok else 'failed'}" for name, ok in checks.items())
        lines += ["| Process | Step | Prompt tokens | Fresh tokens | Reused tokens | TTFT ms | Fresh prefill tps | HTTP ms | Checks |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for r in summary["records"]:
            cells = [str(r.get('process')), str(r.get('step'))]
            cells += [str(r.get(k)) if r.get(k) is not None else '-' for k in ('prompt_tokens', 'fresh_tokens', 'reused_tokens')]
            cells += [shown(_interval(r, 'send_ns', 'first_generated_ns')), shown(_ratio(r.get('fresh_tokens'), r.get('engine_prefill_ms'), 1000)), shown(_interval(r, 'send_ns', 'stream_end_ns')), check_text(r.get('checks') or {})]
            lines.append('| ' + ' | '.join(cells) + ' |')
        lines.append('')
        for r in summary['records']:
            if str(r.get('step')).endswith('-turn2'):
                lines.append(f"{r['step'].removesuffix('-turn2')}: {check_text(r.get('checks') or {})}")
    lines += ["", summary.get("null_reason", ""), "", "## Warnings", ""]
    lines += [f"- {warning}" for warning in summary.get("warnings", [])] or ["None."]
    return "\n".join(lines) + "\n"


def _p5(checks):
    if not checks:
        return ''
    return f"{sum(isinstance(c, dict) and c.get('needle1_visible') is True and c.get('needle2_visible') is True for c in checks)}/{len(checks)}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    problems = validate_run(args.run_dir)
    summary = summarize(args.run_dir)
    markdown = render_markdown(summary)
    print(markdown, end="")
    if args.write:
        try:
            (args.run_dir / "summary.md").write_text(markdown, encoding="utf-8", newline="\n")
            with (args.run_dir / "summary.csv").open("w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f, lineterminator="\n")
                writer.writerow(["profile", "metric", "value"])
                for label, profile in summary["profiles"].items():
                    for key, value in profile.items():
                        writer.writerow([label, key, _p5(value) if key == 'p5' else json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value])
        except OSError as exc:
            problems.append(f"writing summary: {exc}")
    if problems:
        print("Problems:")
        for problem in problems:
            print(f"- {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    from .console import hold_if_own_window
    try:
        sys.exit(main())
    finally:
        hold_if_own_window()
