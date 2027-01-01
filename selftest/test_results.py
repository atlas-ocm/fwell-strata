import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from fwell import longctx, results, tasks


class ResultsTest(unittest.TestCase):
    def test_audit_memory_reporting(self):
        run, records = self.make_run('quick')
        warning = 'process 0: not enough free RAM; part of the experts was read from disk, so these speeds are not comparable'
        for source, slots, cells in [('files', 3660, '| disk | 3660 |'), ('ram', 42, '| RAM | 42 |'), (None, None, '|  |  |')]:
            with self.subTest(source=source):
                for record in records:
                    record.pop('expert_source', None)
                    record.pop('gpu_slots', None)
                    if source is not None:
                        record.update(expert_source=source, gpu_slots=slots)
                self.write(run, records)
                self.assertEqual(results.validate_run(self.root), [])
                summary = results.summarize(self.root)
                self.assertEqual(summary['warnings'].count(warning), int(source == 'files'))
                markdown = results.render_markdown(summary)
                self.assertIn('| Warm median | Experts | GPU slots |', markdown)
                self.assertIn(cells, markdown)

    def test_audit_console_window_detection(self):
        import contextlib
        import io
        from unittest.mock import Mock, patch
        from fwell import console
        terminal = Mock()
        terminal.isatty.return_value = True
        kernel = Mock()
        with patch.object(console.os, 'name', 'nt'), patch.object(console.sys, 'stdin', terminal), patch.object(console.sys, 'stdout', terminal), patch.object(console.ctypes, 'windll', Mock(kernel32=kernel), create=True):
            for count in (0, 1, 2, 3, 20):
                kernel.GetConsoleProcessList.return_value = count
                with patch('builtins.input') as wait, patch('builtins.print') as printed:
                    console.hold_if_own_window()
                self.assertEqual(wait.call_count, int(0 < count <= 2))
                if 0 < count <= 2:
                    printed.assert_called_once_with('Press Enter to close this window', flush=True)
            kernel.GetConsoleProcessList.return_value = 2
            for exception in (EOFError, KeyboardInterrupt):
                with patch('builtins.input', side_effect=exception), patch('builtins.print'):
                    console.hold_if_own_window()
            terminal.isatty.return_value = False
            with patch('builtins.input') as wait:
                console.hold_if_own_window()
                wait.assert_not_called()
            terminal.isatty.return_value = True
            with patch.object(console.os, 'name', 'posix'), patch('builtins.input') as wait:
                console.hold_if_own_window()
                wait.assert_not_called()

    def test_audit_entrypoints_hold_and_preserve_exit(self):
        import ast
        import contextlib
        from unittest.mock import Mock, patch
        from fwell import console
        root = Path(__file__).resolve().parents[1]
        # Run each actual entry block with a controlled main to cover returns and argparse exits.
        for name in ('check', 'prepare', 'start', 'bench', 'results'):
            tree = ast.parse((root / 'fwell' / (name + '.py')).read_text(encoding='utf-8'))
            entry = tree.body[-1]
            for code in (0, 2, 130):
                for raises in (False, True):
                    main = Mock(side_effect=SystemExit(code)) if raises else Mock(return_value=code)
                    with self.subTest(module=name, code=code, raises=raises), patch.object(console, 'hold_if_own_window') as hold:
                        with self.assertRaises(SystemExit) as caught:
                            exec(compile(ast.Module(body=[entry], type_ignores=[]), name, 'exec'), {'__name__': '__main__', '__package__': 'fwell', 'sys': __import__('sys'), 'main': main})
                        self.assertEqual(caught.exception.code, code)
                        hold.assert_called_once_with()

    def test_audit_no_bom(self):
        root = Path(__file__).resolve().parents[1]
        for directory in ('fwell', 'selftest', 'launchers'):
            for path in (root / directory).rglob('*'):
                if path.is_file() and '__pycache__' not in path.parts:
                    self.assertFalse(path.read_bytes().startswith(b'\xef\xbb\xbf'), str(path))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "run with spaces"
        self.root.mkdir()

    def write(self, run, records, hashes=True):
        responses = self.root / 'responses'
        responses.mkdir(exist_ok=True)
        added = 'schema run_id process position profile engine_sha256 step phase repeat checks output_sha256 expert_source gpu_slots'.split()
        for record in records:
            response = {k: v for k, v in record.items() if k not in added}
            response['text'] = ''
            (responses / f"{record['process']}-{record['step']}.json").write_text(json.dumps(response), encoding='utf-8')
        (self.root / "run.json").write_text(json.dumps(run), encoding="utf-8")
        (self.root / "requests.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        if hashes:
            checksums = {n: hashlib.sha256((self.root / n).read_bytes()).hexdigest()
                         for n in ("run.json", "requests.jsonl")}
            (self.root / "checksums.json").write_text(json.dumps(checksums), encoding="utf-8")

    def make_run(self, mode="full"):
        order = ["A", "B", "B", "A"] if mode == "full" else ["A"]
        steps = (["P1", "P2", "P3-first", "P4", "P5", "P3-primer"] +
                 [f"warm{i}" for i in range(5)]) if mode == "full" else ["P1", "P3-first", "warm0", "warm1", "warm2"]
        run = {"schema": 1, "run_id": "run", "mode": mode, "method_id": "m", "order": order,
               "profiles": {x: x.lower() for x in set(order)},
               "engines": {x.lower(): {"sha256": x * 64} for x in set(order)},
               "inputs": {}, "machine": {}, "clock": {"source": "monotonic", "resolution_ns": 1},
               "planned": [{"process": i, "position": i, "profile": p, "steps": steps} for i, p in enumerate(order)]}
        records = []
        for i, profile in enumerate(order):
            for j, step in enumerate(steps):
                warm = step.startswith("warm")
                send = j * 3_000_000_000
                records.append({"schema": 1, "run_id": "run", "process": i, "position": i,
                    "profile": profile, "engine_sha256": profile * 64, "step": step,
                    "phase": "warm" if warm else "cold" if step == "P3-first" else "primer" if step == "P3-primer" else "other",
                    "repeat": int(step[4:]) if warm else None, "request_sha256": step,
                    "prompt_sha256": "p3" if warm or step in ("P3-first", "P3-primer") else step,
                    "send_ns": send, "first_generated_ns": send + 200_000_000,
                    "first_visible_ns": send + 250_000_000, "stream_end_ns": send + 1_200_000_000,
                    "prompt_tokens": 100, "reused_tokens": 80 if warm else 0,
                    "fresh_tokens": 20 if warm else 100, "completion_tokens": 11 + i,
                    "reasoning_tokens": None, "finish_reason": "stop", "engine_prefill_ms": 200,
                    "engine_decode_ms": 1000, "engine_generated_tokens": 10 + i,
                    "draft_offered": 20, "draft_accepted": 10, "checks": {"ok": True},
                    "output_sha256": hashlib.sha256(b'').hexdigest(), "status": "ok", "error": None})
        self.write(run, records)
        return run, records

    def test_full_formulas(self):
        self.make_run()
        self.assertEqual(results.validate_run(self.root), [])
        summary = results.summarize(self.root)
        a, b = summary["profiles"]["A"], summary["profiles"]["B"]
        self.assertEqual(a["processes"]["0"]["warm_rates"], [10.0] * 5)
        self.assertEqual(a["processes"]["3"]["first_p3_decode_tps"], 13.0)
        self.assertEqual(a["warm_client_decode_tps_median"], 11.5)
        self.assertEqual((a["warm_client_decode_tps_min"], a["warm_client_decode_tps_max"]), (10, 13))
        self.assertEqual(a["warm_engine_decode_tps"], 11.5)
        self.assertEqual(a["warm_ttft_ms_median"], 200)
        self.assertEqual(a["warm_http_ms_median"], 1200)
        self.assertEqual(a["first_p3_ttft_ms"], 200)
        self.assertEqual(a["first_p3_fresh_prefill_tps"], 500)
        self.assertEqual(a["mtp_acceptance_pct"], 50)
        self.assertEqual(a["p5"], [{"ok": True}, {"ok": True}])
        self.assertEqual(b["warm_client_decode_tps_median"], 11.5)
        self.assertEqual(summary["comparison"]["change_pct"]["warm_client_decode_tps_median"], 0)
        self.assertEqual(summary["comparison"]["between_profile_difference"], 0)
        self.assertEqual(summary["comparison"]["largest_within_profile_difference"], 3)
        self.assertTrue(summary["comparison"]["spread_exceeds_difference"])

    def test_quick_and_nulls(self):
        run, records = self.make_run("quick")
        self.assertEqual(results.validate_run(self.root), [])
        self.assertNotIn("| B |", results.render_markdown(results.summarize(self.root)))
        for r in records:
            r.update(completion_tokens=None, engine_decode_ms=0, engine_prefill_ms=0,
                     draft_offered=0, first_generated_ns=None, first_visible_ns=None,
                     status="error", finish_reason=None, checks={"answer": False})
        self.write(run, records)
        summary = results.summarize(self.root)
        a = summary["profiles"]["A"]
        self.assertIsNone(a["warm_client_decode_tps_median"])
        self.assertIsNone(a["warm_engine_decode_tps"])
        self.assertIsNone(a["first_p3_fresh_prefill_tps"])
        self.assertIsNone(a["mtp_acceptance_pct"])
        self.assertTrue(summary["warnings"])
        self.assertIn("null", summary["null_reason"])

    def test_semantic_corruptions(self):
        run, original = self.make_run()
        def mutate(field, value, step="warm0"):
            records = json.loads(json.dumps(original))
            next(r for r in records if r["step"] == step)[field] = value
            return records
        cases = [mutate("prompt_tokens", 101), mutate("engine_sha256", "bad"),
                 mutate("phase", "warm", "P3-primer"), mutate("profile", "B"),
                 mutate("stream_end_ns", 24_200_000_000), mutate("repeat", 4),
                 mutate("fresh_tokens", 21), original[:3] + original[4:],
                 original[:3] + [original[3]] + original[3:]]
        for records in cases:
            with self.subTest(records=cases.index(records)):
                self.write(run, records)
                self.assertTrue(results.validate_run(self.root, check_hashes=False))

    def test_hashes_and_long(self):
        run, records = self.make_run("long")
        self.assertEqual(results.validate_run(self.root), [])
        records[0]["checks"]["ok"] = False
        self.write(run, records, hashes=False)
        self.assertTrue(any("hash mismatch" in p for p in results.validate_run(self.root)))
        summary = results.summarize(self.root)
        self.assertFalse(summary["records"][0]["checks"]["ok"])
        self.assertNotIn("comparison", summary)
        self.assertTrue(summary["warnings"])
        self.make_run("quick")
        with (self.root / "requests.jsonl").open("ab") as f:
            f.write(b" ")
        self.assertTrue(any("hash mismatch" in p for p in results.validate_run(self.root)))

    def test_cli(self):
        self.make_run("quick")
        self.assertEqual(results.main([str(self.root), "--write"]), 0)
        self.assertTrue((self.root / "summary.md").is_file())
        self.assertTrue((self.root / "summary.csv").is_file())

    def test_audit_response_case_facts(self):
        facts = longctx.case_facts(11)
        self.assertEqual(facts['object_ids'], ['OBJ-73CF256D-START', 'OBJ-DDA1494C-MIDDLE', 'OBJ-8F4D3E27-END'])
        self.assertEqual(list(facts['values'].values()), ['VALUE-DB5B5FAB', 'VALUE-EC99108D', 'VALUE-C7FDE805'])
        self.assertEqual(facts['status'], 'STATUS-7734D7C1')

    def test_audit_response_p5_reporting(self):
        run, records = self.make_run('full')
        for record in records:
            if record['step'] == 'P5':
                record['checks'] = {'needle1_visible': True, 'needle2_visible': True}
        self.write(run, records)
        self.assertIn('| p5 | 2/2 | 2/2 | - |', results.render_markdown(results.summarize(self.root)))
        self.assertEqual(results.main([str(self.root), '--write']), 0)
        self.assertIn('A,p5,2/2', (self.root / 'summary.csv').read_text(encoding='utf-8'))

    def test_audit_response_full(self):
        run, records = self.make_run('full')
        self.assertEqual(results.validate_run(self.root), [])
        path = self.root / 'responses' / '0-P1.json'
        response = json.loads(path.read_text(encoding='utf-8'))
        response['usage'] = {'prompt_tokens': 100}
        response['timings'] = {'predicted_ms': 1000}
        records[0].update(usage=response['usage'], timings=response['timings'])
        self.write(run, records)
        for mutate, expected in ((lambda r: r['usage'].__setitem__('prompt_tokens', 101), 'usage differs'),
                                 (lambda r: r.__setitem__('engine_decode_ms', 500), 'engine_decode_ms differs')):
            changed = json.loads(json.dumps(records))
            mutate(changed[0])
            (self.root / 'requests.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in changed), encoding='utf-8')
            self.assertTrue(any(expected in p for p in results.validate_run(self.root, False)))
        self.write(run, records)
        response = json.loads(path.read_text(encoding='utf-8'))
        response['text'] = 'changed'
        path.write_text(json.dumps(response), encoding='utf-8')
        self.assertTrue(any('output_sha256' in p for p in results.validate_run(self.root, False)))
        path.unlink()
        self.assertTrue(any('0-P1.json' in p for p in results.validate_run(self.root, False)))
        path.write_text('{', encoding='utf-8')
        self.assertTrue(any('0-P1.json' in p for p in results.validate_run(self.root, False)))
        (self.root / 'checksums.json').write_text(json.dumps({'../outside': 'x'}), encoding='utf-8')
        self.assertTrue(any('../outside' in p for p in results.validate_run(self.root)))

    def test_audit_response_long(self):
        run, records = self.make_run('long')
        records = records[:2]
        run['planned'][0]['steps'] = ['seed11-turn1', 'seed11-turn2']
        facts = longctx.case_facts(11)
        first = {'text': '', 'tool_calls': [{'function': {'name': 'lookup_status', 'arguments': json.dumps({'object_id': facts['object_ids'][0]})}}], 'prompt_tokens': 100, 'fresh_tokens': 100, 'reused_tokens': 0}
        answer = dict(zip(('start', 'middle', 'end'), facts['values'].values()), status=facts['status'])
        texts = ['', json.dumps(answer)]
        checks = [longctx.first_checks(facts, first, 100), longctx.check_case(facts, first, {'text': texts[1]}, 100)]
        for i, record in enumerate(records):
            record.update(step=run['planned'][0]['steps'][i], checks=checks[i], output_sha256=hashlib.sha256(texts[i].encode()).hexdigest())
        self.write(run, records)
        for i, record in enumerate(records):
            path = self.root / 'responses' / f"0-{record['step']}.json"
            response = json.loads(path.read_text(encoding='utf-8'))
            response['text'] = texts[i]
            if i == 0:
                response['tool_calls'] = first['tool_calls']
            path.write_text(json.dumps(response), encoding='utf-8')
        names = ['run.json', 'requests.jsonl'] + [f"responses/0-{r['step']}.json" for r in records]
        (self.root / 'checksums.json').write_text(json.dumps({n: hashlib.sha256((self.root / n).read_bytes()).hexdigest() for n in names}), encoding='utf-8')
        self.assertEqual(results.validate_run(self.root), [])
        for index, key in ((0, 'tool_argument_ok'), (1, 'tool_result_used')):
            changed = json.loads(json.dumps(records))
            changed[index]['checks'][key] = False
            (self.root / 'requests.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in changed), encoding='utf-8')
            self.assertTrue(any(key in p for p in results.validate_run(self.root, False)))
        (self.root / 'requests.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in records), encoding='utf-8')
        path = self.root / 'responses' / '0-seed11-turn2.json'
        response = json.loads(path.read_text(encoding='utf-8'))
        answer['status'] = 'changed'
        response['text'] = json.dumps(answer)
        path.write_text(json.dumps(response), encoding='utf-8')
        self.assertTrue(any('tool_result_used' in p for p in results.validate_run(self.root, False)))


if __name__ == "__main__":
    unittest.main()
