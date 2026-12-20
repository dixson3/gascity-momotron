"""Offline fixtures. Run with uv run --no-project python -m unittest discover -s tests -p test_pilot_usage.py."""

import json
import os
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'assets' / 'scripts'))
summarize_sessions = import_module('momograph.pilot_usage').summarize_sessions

SOL = 'magpie/codex/gpt-6.2-sol'
ASTRA = 'magpie/codex/gpt-6.2-astra'
START = datetime(2026, 12, 20, tzinfo=UTC)
PRIVATE = 'sk-test-private-sentinel'


def iso(seconds):
    return (START + timedelta(seconds=seconds)).isoformat().replace('+00:00', 'Z')


def usage():
    return {'input': 100, 'output': 8, 'cacheRead': 50, 'cacheWrite': 2,
            'totalTokens': 160, 'reasoning': 2,
            'cost': {'input': 0.01, 'output': 0.04, 'cacheRead': 0.002,
                     'cacheWrite': 0.001, 'total': 0.053}}


def header(session_id, second=0):
    return {'type': 'session', 'version': 3, 'id': session_id,
            'timestamp': iso(second), 'cwd': f'/private/{PRIVATE}'}


def message(role, second, **fields):
    return {'type': 'message', 'timestamp': iso(second),
            'message': {'role': role, 'timestamp': int(START.timestamp() * 1000) + second * 1000,
                        'content': PRIVATE, **fields}}


def assistant(second=1, model: str | None = 'codex/gpt-6.2-sol', **overrides):
    fields = {'provider': 'magpie', 'model': model, 'thinkingLevel': 'high',
              'usage': usage(), 'stopReason': 'stop'}
    return message('assistant', second, **(fields | overrides))


class PilotUsageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def bind(self, session_id, *entries, start=0, **fields):
        path = self.root / f'{session_id}-{PRIVATE}.jsonl'
        self.write(path, header(session_id, start), *entries)
        return {'path': path, 'session_id': session_id, 'expected_model': SOL,
                'role': 'implementation', **fields}

    @staticmethod
    def write(path, *entries):
        path.write_text(''.join(json.dumps(row) + '\n' for row in entries), encoding='utf-8')

    def summarize(self, *bindings):
        result = summarize_sessions(list(bindings))
        encoded = json.dumps(result, allow_nan=False)
        for private in (PRIVATE, str(self.root), '/private/'):
            self.assertNotIn(private, encoded)
        self.assertEqual(set(result), {'sessions', 'flags', 'complete', 'cost_usd', 'wall_seconds'})
        return result

    def test_native_rows_and_named_models(self):
        rows = [
            {'type': 'model_change', 'modelId': PRIVATE, 'provider': PRIVATE, 'timestamp': iso(0)},
            {'type': 'thinking_level_change', 'thinkingLevel': 'medium', 'timestamp': iso(1)},
            message('user', 2),
            assistant(3, stopReason='toolUse', responseModel='codex/gpt-6.2-sol'),
            message('toolResult', 4, isError=False),
            assistant(5),
        ]
        result = self.summarize(self.bind('fresh-run', *rows))
        self.assertTrue(result['complete'])
        self.assertAlmostEqual(result['cost_usd'], 0.106)
        self.assertEqual(result['wall_seconds'], 5)
        r, = result['sessions']
        self.assertEqual(set(r), {'session_id', 'role', 'expected_model', 'observed_models',
                         'response_models', 'thinking_levels', 'thinking_settings', 'stop_reasons',
                         'assistant_turns', 'assistant_errors', 'tool_errors', 'usage_records', 'priced_records',
                         'provider_priced_records', 'provider_zero_records', 'tokens',
                         'cost_components_usd', 'cost_usd', 'wall_seconds', 'wall_time_source',
                         'flags', 'complete'})
        self.assertEqual(r['observed_models'], {SOL: 2})
        self.assertEqual(r['response_models'], {SOL: 1})
        self.assertEqual(r['thinking_levels'], {'high': 2})
        self.assertEqual(r['thinking_settings'], {'medium': 1})
        self.assertEqual(r['stop_reasons'], {'toolUse': 1, 'stop': 1})
        self.assertEqual(r['tokens'], {'input': 200, 'output': 16, 'cacheRead': 100, 'cacheWrite': 4})
        self.assertEqual(r['cost_components_usd'], {'input': 0.02, 'output': 0.08, 'cacheRead': 0.004, 'cacheWrite': 0.002})
        self.assertEqual(r['wall_time_source'], 'transcript')
        self.assertEqual(r['priced_records'], 2)

    def test_overlapping_workers_in_session_retry_and_resumed_repeat(self):
        first = self.bind('first', assistant(5, stopReason='error', errorMessage=PRIVATE),
                          assistant(60), started_at=iso(-2), finished_at=iso(65))
        second = self.bind('second', assistant(25, model='codex/gpt-6.2-astra'), start=10,
                           role='review', expected_model=ASTRA)
        result = self.summarize(first, second)
        self.assertAlmostEqual(result['cost_usd'], 3 * 0.053)
        self.assertTrue(result['complete'])
        self.assertEqual(result['flags'], ['assistant_error'])
        self.assertEqual(result['wall_seconds'], 67)
        a, b = result['sessions']
        self.assertEqual(a['assistant_turns'], 2)
        self.assertEqual(a['wall_time_source'], 'operator')
        self.assertEqual(b['role'], 'review')
        self.assertEqual(b['observed_models'], {ASTRA: 1})
        self.assertTrue(b['complete'])
        self.assertEqual(self.summarize(first, second), result)
        third = self.bind('new-repeat', assistant(100), start=95)
        self.assertAlmostEqual(self.summarize(third)['cost_usd'], 0.053)

    def test_priced_failed_trial_is_complete_telemetry(self):
        for terminal in ('error', 'aborted'):
            with self.subTest(terminal=terminal):
                b = self.bind('failed', assistant(1, stopReason='toolUse'),
                              message('toolResult', 2, isError=True),
                              assistant(3, stopReason=terminal, errorMessage=PRIVATE, thinkingLevel='max'))
                result = self.summarize(b)
                r, = result['sessions']
                self.assertTrue(result['complete'])
                self.assertTrue(r['complete'])
                self.assertEqual(result['flags'], ['assistant_error', 'tool_error'])
                self.assertEqual(r['assistant_errors'], 1)
                self.assertEqual(r['tool_errors'], 1)
                self.assertEqual(r['thinking_levels'], {'high': 1, 'max': 1})
                self.assertAlmostEqual(result['cost_usd'], 0.106)
        for stop, flag in [('pending', 'unfinished_response'), ('deferred', 'unfinished_response'),
                          (None, 'unknown_stop_reason')]:
            with self.subTest(stop=stop):
                result = self.summarize(self.bind('unfinished', assistant(stopReason=stop)))
                self.assertFalse(result['complete'])
                self.assertIn(flag, result['flags'])
        missing = self.summarize(self.bind('failed-unpriced', assistant(stopReason='error', usage=None)))
        self.assertFalse(missing['complete'])
        self.assertIsNone(missing['cost_usd'])
        self.assertIn('assistant_error', missing['flags'])

    def test_provider_alias_requires_binding_and_known_conflicts_fail(self):
        alias = 'magpie/backend-2026-12'
        b = self.bind('alias', assistant(responseModel='backend-2026-12'))
        result = self.summarize(b)
        self.assertFalse(result['complete'])
        self.assertEqual(result['flags'], ['unverified_response_model'])
        result = self.summarize(b | {'response_model_aliases': [alias]})
        self.assertTrue(result['complete'])
        self.assertEqual(result['sessions'][0]['response_models'], {alias: 1})
        self.assertEqual(result['sessions'][0]['observed_models'], {SOL: 1})
        b = self.bind('conflict', assistant(1, responseModel='codex/gpt-6.2-sol'),
                      assistant(2, responseModel='codex/gpt-6.2-astra'))
        other = self.bind('review', assistant(3, model='codex/gpt-6.2-astra'), expected_model=ASTRA)
        result = self.summarize(b, other)
        self.assertFalse(result['complete'])
        self.assertEqual(result['flags'], ['mixed_response_models', 'response_model_mismatch'])
        self.assertAlmostEqual(result['cost_usd'], 0.159)
        with self.assertRaisesRegex(ValueError, 'response alias conflicts'):
            self.summarize(b | {'response_model_aliases': [ASTRA]}, other)

    def test_unknown_mixed_and_unlisted_models_and_untrusted_fields(self):
        first = self.bind('mixed', assistant(), assistant(2, model='codex/gpt-6.2-astra'),
                          assistant(3, model=PRIVATE, thinkingLevel=PRIVATE, responseModel=PRIVATE),
                          assistant(4, model=None, provider=None, stopReason=PRIVATE),
                          public_models=[ASTRA])
        report = self.summarize(first)
        r, = report['sessions']
        self.assertEqual(r['observed_models'], {SOL: 1, ASTRA: 1, 'unlisted-1': 1, 'unknown': 1})
        self.assertEqual(r['response_models'], {'unlisted-1': 1})
        self.assertEqual(r['thinking_levels'], {'high': 3, 'unknown': 1})
        self.assertTrue({'mixed_models', 'model_mismatch', 'unknown_model'} <= set(r['flags']))
        self.assertFalse(report['complete'])
        self.assertAlmostEqual(report['cost_usd'], 4 * 0.053)

    def test_unattributed_and_non_assistant_pi_usage(self):
        warm = {'type': 'usage', 'kind': PRIVATE, 'provider': 'magpie', 'model': 'codex/gpt-6.2-sol',
                'usage': usage(), 'timestamp': iso(1)}
        compact = {'type': 'compaction', 'summary': PRIVATE, 'usage': usage(), 'timestamp': iso(3)}
        branch = compact | {'type': 'branch_summary', 'timestamp': iso(4)}
        tool = message('toolResult', 2, usage=usage(), isError=True, details={'usage': usage()})
        result = self.summarize(self.bind('aux', assistant(), warm, tool, compact, branch))
        self.assertAlmostEqual(result['cost_usd'], 5 * 0.053)
        self.assertEqual(result['flags'], ['tool_error', 'unknown_model'])
        r, = result['sessions']
        self.assertEqual(r['assistant_turns'], 1)
        self.assertEqual(r['usage_records'], 5)
        self.assertEqual(r['tool_errors'], 1)
        self.assertEqual(r['observed_models'], {SOL: 2, 'unknown': 3})

    def test_missing_unpriced_invalid_and_inconsistent_totals(self):
        zero = {k: 0 for k in usage()['cost']}
        cases = [(None, 'missing_usage'), ({}, 'missing_cost'),
                 (usage() | {'cost': zero}, 'zero_or_unpriced_cost'),
                 (usage() | {'cost': {'input': 0.01}}, 'missing_cost'),
                 (usage() | {'cost': usage()['cost'] | {'total': 1.0}}, 'cost_components_differ')]
        for value in (False, -1, '1', float('nan'), float('inf'), 10**400):
            cases.append((usage() | {'cost': {'total': value}}, 'invalid_cost'))
        unpriced_output = usage() | {'cost': usage()['cost'] | {'output': 0, 'total': 0.013}}
        partial = self.summarize(self.bind('partially-unpriced', assistant(usage=unpriced_output)))
        self.assertIsNone(partial['cost_usd'])
        self.assertIn('zero_or_unpriced_cost', partial['flags'])
        self.assertEqual(partial['sessions'][0]['cost_components_usd'],
                         {'input': 0.01, 'output': None, 'cacheRead': 0.002, 'cacheWrite': 0.001})
        good = self.bind('good', assistant())
        for invalid, flag in cases:
            with self.subTest(flag=flag, invalid=invalid):
                bad = self.bind('bad', assistant(1, usage=invalid), assistant(2))
                result = self.summarize(good, bad)
                self.assertIsNone(result['cost_usd'])
                self.assertFalse(result['complete'])
                self.assertIn(flag, result['flags'])
                ok, partial = result['sessions']
                self.assertAlmostEqual(ok['cost_usd'], 0.053)
                self.assertIsNone(partial['cost_usd'])
                self.assertEqual(partial['priced_records'], 1)
                self.assertEqual(partial['assistant_turns'], 2)

    def test_provider_reported_zero_and_missing_breakdown(self):
        zero = {k: 0 for k in usage()['cost']} | {'totalFromProvider': True}
        result = self.summarize(self.bind('free', assistant(usage=usage() | {'cost': zero})))
        self.assertTrue(result['complete'])
        self.assertEqual(result['cost_usd'], 0)
        self.assertEqual(result['sessions'][0]['provider_zero_records'], 1)
        partial = usage() | {'cost': {'total': .1, 'input': .01}, 'output': False}
        result = self.summarize(self.bind('partial', assistant(usage=partial)))
        self.assertEqual(result['cost_usd'], .1)
        self.assertFalse(result['complete'])
        r, = result['sessions']
        self.assertIsNone(r['tokens']['output'])
        self.assertEqual(r['cost_components_usd'], {'input': .01, 'output': None, 'cacheRead': None, 'cacheWrite': None})

    def test_detectably_historical_foreign_or_repeated_rows_invalidate_source(self):
        b = self.bind('isolated', started_at=iso(0), finished_at=iso(50))
        h, ok = header('isolated'), assistant(5)
        old = assistant(4)
        old['message']['timestamp'] = int(START.timestamp() * 1000) - 1
        for rows, flag in [([header('wrong-id'), ok], 'session_id_mismatch'),
                           ([h | {'parentSession': PRIVATE}, ok], 'inherited_history'),
                           ([h, ok, header('foreign')], 'foreign_session_entry'),
                           ([h, ok, assistant() | {'sessionId': PRIVATE}], 'foreign_session_entry'),
                           ([h, ok, old], 'entry_before_header'),
                           ([h, ok, assistant(51)], 'outside_operator_bounds'),
                           ([h, ok, assistant() | {'timestamp': 'bad'}], 'unverifiable_timestamp'),
                           ([h, ok | {'id': 'a'}, ok | {'id': 'a'}], 'invalid_or_repeated_entry_id')]:
            with self.subTest(flag=flag):
                self.write(b['path'], *rows)
                result = self.summarize(b)
                self.assertEqual(result['flags'], [flag])
                self.assertIsNone(result['cost_usd'])
                self.assertIsNone(result['wall_seconds'])
                self.assertEqual(result['sessions'][0]['assistant_turns'], 0)

    def test_refuses_duplicate_bindings_aliases_and_copies(self):
        b = self.bind('one', assistant())
        other = self.bind('two', assistant())
        symlink, hardlink, copy = (self.root / name for name in ('symlink', 'hardlink', 'copy'))
        symlink.symlink_to(b['path'])
        os.link(b['path'], hardlink)
        copy.write_bytes(b['path'].read_bytes())
        for duplicate in (b, other | {'session_id': 'one'}, other | {'path': str(b['path'])},
                          other | {'path': hardlink}, other | {'path': symlink}, other | {'path': copy}):
            with self.subTest(duplicate=duplicate), self.assertRaisesRegex(ValueError, '^duplicate session source$'):
                self.summarize(b, duplicate)

    def test_missing_malformed_or_empty_inputs(self):
        empty = self.summarize()
        self.assertEqual(empty['flags'], ['no_sessions'])
        self.assertIsNone(empty['cost_usd'])
        b = self.bind('empty')
        r = self.summarize(b)
        self.assertIn('no_assistant_turns', r['flags'])
        self.assertIsNone(r['cost_usd'])
        self.assertEqual(r['sessions'][0]['tokens'], dict.fromkeys(usage()['cost'].keys() - {'total'}))
        self.write(b['path'], header('empty'), assistant())
        with b['path'].open('ab') as stream:
            stream.write(b'{"content":"' + PRIVATE.encode())
        for path, flag in [(b['path'], 'invalid_jsonl'), (self.root / PRIVATE, 'unreadable_source')]:
            result = self.summarize(b | {'path': path})
            self.assertIsNone(result['cost_usd'])
            self.assertEqual(result['flags'], [flag])
        msg = assistant()
        del msg['timestamp'], msg['message']['timestamp'], msg['message']['thinkingLevel']
        result = self.summarize(self.bind('untimed', msg))
        self.assertIsNone(result['wall_seconds'])
        self.assertEqual(result['sessions'][0]['thinking_levels'], {'unknown': 1})

    def test_invalid_operator_bindings_are_sanitized(self):
        b = self.bind('base', assistant())
        for invalid in [{}, b | {'expected_model': PRIVATE}, b | {'role': '/private/' + PRIVATE},
                        b | {'started_at': iso(1)}, b | {'started_at': iso(1), 'finished_at': iso(0)},
                        b | {'public_models': SOL}, b | {'start_offset': 2}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError) as caught:
                self.summarize(invalid)
            self.assertNotIn(PRIVATE, str(caught.exception))


if __name__ == '__main__':
    unittest.main()
