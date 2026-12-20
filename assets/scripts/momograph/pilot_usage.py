"""Offline accounting for one trial (one repeat) from exclusive Pi session JSONL files.

Operator procedure
------------------
Before launching any work, allocate an empty private session directory for the
trial, generate a fresh UUID for each Pi session, and record its ID, public role,
expected provider/model and directory in a trusted launch manifest. Pi accepts
``--session-dir DIR --session-id UUID``. Record the exact saved path from
``/session`` or the launcher's session handle and verify the ID. Include all retries,
including failed attempts. Resume an ID only for this same trial and role; bind
its final file once. Give every new repeat a fresh directory and IDs. After all
writers exit, reconcile the manifest with the launch log, then summarize the
complete original files. Keep the manifest and transcripts private.

A binding attests that the *entire* file belongs exclusively to this trial and
role. Never bind a clone, fork, import, shared session, export of a branch, or a
file selected by prompt text, mtime or filename alone. Bind disjoint charges:
if a tool already reports child usage, do not also supply that child's ledger.
The caller owns this provenance and inventory across invocations. Same-ID turns
inside an otherwise valid file carry no independent trial marker. Optional
operator clock bounds are additional checks, never a way to slice shared files.

``summarize_sessions(sessions: list[dict]) -> dict`` takes ordered bindings with
``path`` (str or Path), ``session_id``, ``expected_model`` and ``role``. IDs, roles
and model labels must be public identifiers supplied by the trusted operator.
Use Pi's provider/model spelling, retaining slashes inside the model ID. Optional
``started_at`` and ``finished_at`` are a pair of timezone-aware ISO timestamps
bracketing launch through final exit. Optional ``public_models`` is a list of
additional public provider/model labels safe to print. Pi's message provider/model
identifies the Pi model used for the turn. responseModel is the provider's
optional backend name. When the names differ, list verified backend aliases in
``response_model_aliases`` for this binding (provider/model spelling). An alias
cannot name another configured Pi model in the trial. An undeclared difference
is visible and prevents complete telemetry. Other binding keys are rejected.
Duplicate IDs, paths, underlying files or actual header IDs raise a
sanitized ValueError. Source failures produce observations with fixed flags.

Returns {sessions, flags, complete, cost_usd, wall_seconds}. Per-session fields
are the public binding labels, model/thinking/stop-reason histograms, counts of
assistant turns, errors and usage records, token and cost-component maps, cost
and timing, flags and completeness. observed_models counts usage records by
Pi provider/model; response_models separately counts optional provider response
names. Only expected_model values, public_models and declared response aliases
from this manifest appear verbatim. Other valid model names receive session-local unlisted-N labels.
thinking_levels counts assistant observations; thinking_settings counts changes.
Token and cost-component maps use Pi's input, output, cacheRead and cacheWrite
keys. Unknown aggregates are None. cost_usd is
Pi's sum of reported totals (provider-billed or catalog estimate), including
failed turns with usage. A zero total or a zero charge on a used token category
can indicate missing price data; only a provider-reported total resolves that.
complete measures telemetry coverage, independently of task success. Terminal
assistant failures (including aborts) and tool errors keep their flags and counts
and can have complete, priced evidence. Model flags alone do not erase known
costs. Wall time spans the
first start to the last finish, including idle gaps, without adding overlapping
sessions. Transcript timing (header to last entry) is approximate. Missing
optional thinking levels or wall times are visible in their respective fields.
"""

import json
import math
import os
import re
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeGuard

_PART = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.:+@-]{0,127}\Z")
_BUCKETS = ("input", "output", "cacheRead", "cacheWrite")
_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
_STOP = ("stop", "toolUse", "length", "error", "aborted", "pending", "deferred")
_REQUIRED = {"path", "session_id", "role", "expected_model"}
_OPTIONAL = {"public_models", "response_model_aliases", "started_at", "finished_at"}
_EXECUTION_FLAGS = {"assistant_error", "tool_error"}


class _SourceProblem(Exception):
    """Carries only a fixed, public flag."""


def _label(value, *, model=False):
    if not isinstance(value, str) or len(value) > 512:
        return False
    parts = value.split("/")
    return (not model or len(parts) >= 2) and all(_PART.fullmatch(p) for p in parts)


def _instant(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    return None


def _message_time(value):
    if type(value) in (int, float):
        try:
            return datetime.fromtimestamp(value / 1000, UTC)
        except (OverflowError, ValueError, OSError):
            pass
    return None


def _bindings(sessions):
    if not isinstance(sessions, list):
        raise ValueError("expected a list of bindings")
    seen_ids, paths, public = set(), set(), set()
    result = []
    for b in sessions:
        if not isinstance(b, dict) or not _REQUIRED <= b.keys() <= _REQUIRED | _OPTIONAL:
            raise ValueError("invalid binding fields")
        if not isinstance(b['path'], (str, Path)) or not str(b['path']) or '\0' in str(b['path']):
            raise ValueError("invalid binding path")
        if not isinstance(b['session_id'], str) or not _PART.fullmatch(b['session_id']) or not _label(b['role']):
            raise ValueError("invalid binding identifier")
        if not _label(b['expected_model'], model=True):
            raise ValueError("invalid expected model")
        public.add(b['expected_model'])
        for field in ('public_models', 'response_model_aliases'):
            labels = b.get(field, [])
            if not isinstance(labels, list) or not all(_label(m, model=True) for m in labels):
                raise ValueError("invalid public model label")
            public.update(labels)
        path = Path(b['path']).absolute()
        if path in paths or b['session_id'] in seen_ids:
            raise ValueError("duplicate session source")
        paths.add(path)
        seen_ids.add(b['session_id'])
        bounds = None
        if 'started_at' in b or 'finished_at' in b:
            start, end = _instant(b.get('started_at')), _instant(b.get('finished_at'))
            if start is None or end is None or end < start:
                raise ValueError("invalid operator time bounds")
            bounds = (start, end)
        result.append((b, path, bounds))
    configured = {b['expected_model'] for b in sessions}
    for b in sessions:
        if set(b.get('response_model_aliases', [])) & (configured - {b['expected_model']}):
            raise ValueError("response alias conflicts with a configured Pi model")
    return result, public


def _observation(binding):
    return {
        'session_id': binding['session_id'], 'role': binding['role'],
        'expected_model': binding['expected_model'], 'observed_models': {}, 'response_models': {},
        'thinking_levels': {}, 'thinking_settings': {}, 'stop_reasons': {},
        'assistant_turns': 0, 'assistant_errors': 0, 'tool_errors': 0, 'usage_records': 0,
        'priced_records': 0, 'provider_priced_records': 0, 'provider_zero_records': 0,
        'tokens': dict.fromkeys(_BUCKETS), 'cost_components_usd': dict.fromkeys(_BUCKETS),
        'cost_usd': None, 'wall_seconds': None, 'wall_time_source': None,
        'flags': [], 'complete': False,
    }


def _number(value) -> TypeGuard[int | float]:
    return type(value) in (int, float) and 0 <= value <= sys.float_info.max


def _sum_known(left, right):
    if left is None or right is None:
        return None
    total = left + right
    return total if _number(total) else None


class _Session:
    def __init__(self, binding, public):
        self.report = _observation(binding)
        self.public = public
        self.response_aliases = set(binding.get('response_model_aliases', []))
        self.aliases = {}
        self.flags = set()
        self.report['tokens'] = dict.fromkeys(_BUCKETS, 0)
        self.report['cost_components_usd'] = dict.fromkeys(_BUCKETS, 0)
        self.report['cost_usd'] = 0.0

    def model(self, provider, model):
        if not isinstance(provider, str) or not _PART.fullmatch(provider) or not _label(model):
            return 'unknown'
        name = f'{provider}/{model}'
        if name in self.public:
            return name
        return self.aliases.setdefault(name, f'unlisted-{len(self.aliases) + 1}')

    def count(self, field, key):
        counts = self.report[field]
        counts[key] = counts.get(key, 0) + 1

    def observe(self, row):
        kind = row['type']
        if kind == 'thinking_level_change':
            level = row.get('thinkingLevel')
            self.count('thinking_settings', level if level in _LEVELS else 'unknown')
        if kind == 'message':
            msg = row.get('message')
            if not isinstance(msg, dict) or not isinstance(msg.get('role'), str):
                raise _SourceProblem('invalid_message')
            role = msg['role']
            if role == 'assistant':
                self.report['assistant_turns'] += 1
                stop = msg.get('stopReason')
                self.count('stop_reasons', stop if stop in _STOP else 'unknown')
                if stop not in _STOP:
                    self.flags.add('unknown_stop_reason')
                if stop in ('error', 'aborted') or msg.get('errorMessage'):
                    self.report['assistant_errors'] += 1
                    self.flags.add('assistant_error')
                if stop in ('pending', 'deferred'):
                    self.flags.add('unfinished_response')
                level = msg.get('thinkingLevel')
                self.count('thinking_levels', level if level in _LEVELS else 'unknown')
                if 'responseModel' in msg:
                    response = self.model(msg.get('provider'), msg['responseModel'])
                    self.count('response_models', response)
                    if response == 'unknown':
                        self.flags.add('unknown_response_model')
                    elif response != self.report['expected_model'] and response not in self.response_aliases:
                        self.flags.add('response_model_mismatch' if response in self.public else 'unverified_response_model')
                self.usage(msg)
            elif role == 'toolResult':
                if msg.get('isError') is True:
                    self.report['tool_errors'] += 1
                    self.flags.add('tool_error')
                if 'usage' in msg:
                    self.usage(msg)
            elif 'usage' in msg:
                raise _SourceProblem('unrecognized_usage_record')
        elif kind in ('usage', 'compaction', 'branch_summary'):
            self.usage(row)
        elif 'usage' in row:
            raise _SourceProblem('unrecognized_usage_record')

    def usage(self, record):
        r = self.report
        r['usage_records'] += 1
        observed = self.model(record.get('provider'), record.get('model'))
        self.count('observed_models', observed)
        if observed == 'unknown':
            self.flags.add('unknown_model')
        elif observed != r['expected_model']:
            self.flags.add('model_mismatch')
        usage = record.get('usage')
        if not isinstance(usage, dict):
            usage = {}
            self.flags.add('missing_usage')
        self.record_cost(usage)
        for key in _BUCKETS:
            tokens = usage.get(key)
            if type(tokens) is not int or tokens < 0:
                self.flags.add('missing_or_invalid_tokens')
                tokens = None
            previous = r['tokens'][key]
            r['tokens'][key] = previous + tokens if previous is not None and tokens is not None else None

    def record_cost(self, usage):
        r = self.report
        cost = usage.get('cost')
        if not isinstance(cost, dict):
            cost = {}
        billed = cost.get('totalFromProvider') is True
        total = cost.get('total')
        if not _number(total):
            self.flags.add('invalid_cost' if 'total' in cost else 'missing_cost')
            total = None
        elif total == 0 and not billed:
            self.flags.add('zero_or_unpriced_cost')
            total = None
        components = {key: value for key in _BUCKETS if _number(value := cost.get(key))}
        if len(components) == len(_BUCKETS):
            component_sum = sum(components.values(), 0.0)
            if total is not None and not math.isclose(component_sum, total, rel_tol=1e-7, abs_tol=1e-15):
                self.flags.add('cost_components_differ')
                if not billed:
                    total = None
        else:
            self.flags.add('missing_or_invalid_cost_components')
        if not billed:
            for key, amount in components.copy().items():
                count = usage.get(key)
                if amount == 0 and type(count) is int and count > 0:
                    self.flags.add('zero_or_unpriced_cost')
                    del components[key]
                    total = None
        if total is not None:
            r['priced_records'] += 1
            r['provider_priced_records'] += int(billed)
            r['provider_zero_records'] += int(billed and total == 0)
        r['cost_usd'] = _sum_known(r['cost_usd'], total)
        for key in _BUCKETS:
            r['cost_components_usd'][key] = _sum_known(r['cost_components_usd'][key], components.get(key))

    def finish(self, span, source):
        r = self.report
        if not r['assistant_turns']:
            self.flags.add('no_assistant_turns')
        if not r['usage_records']:
            r.update(tokens=dict.fromkeys(_BUCKETS), cost_components_usd=dict.fromkeys(_BUCKETS), cost_usd=None)
        if len(r['observed_models'].keys() - {'unknown'}) > 1:
            self.flags.add('mixed_models')
        if (len(r['response_models'].keys() - {'unknown'}) > 1 and
                self.flags & {'response_model_mismatch', 'unverified_response_model'}):
            self.flags.add('mixed_response_models')
        if r['cost_usd'] is None and r['usage_records'] and r['priced_records'] == r['usage_records']:
            self.flags.add('cost_overflow')
        if span:
            r['wall_seconds'] = (span[1] - span[0]).total_seconds()
            r['wall_time_source'] = source
        r['flags'] = sorted(self.flags)
        r['complete'] = not (self.flags - _EXECUTION_FLAGS)
        return r


def _rows(stream):
    for line in stream:
        try:
            row = json.loads(line.decode('utf-8'))
        except (ValueError, RecursionError):
            raise _SourceProblem('invalid_jsonl') from None
        if not isinstance(row, dict) or not isinstance(row.get('type'), str):
            raise _SourceProblem('invalid_entry')
        yield row


def _check_scope(instant, header_time, bounds):
    if instant is not None:
        if header_time and instant < header_time:
            raise _SourceProblem('entry_before_header')
        if bounds and not bounds[0] <= instant <= bounds[1]:
            raise _SourceProblem('outside_operator_bounds')


def _read_session(stream, binding, public, bounds, header_ids):
    rows = _rows(stream)
    header = next(rows, {})
    if header.get('type') != 'session' or not isinstance(header.get('id'), str):
        raise _SourceProblem('invalid_header')
    session_id = header['id']
    if session_id in header_ids:
        raise ValueError('duplicate session source')
    header_ids.add(session_id)
    if session_id != binding['session_id']:
        raise _SourceProblem('session_id_mismatch')
    if header.get('parentSession') is not None:
        raise _SourceProblem('inherited_history')
    start = _instant(header.get('timestamp'))
    if bounds and start is None:
        raise _SourceProblem('unverifiable_timestamp')
    _check_scope(start, None, bounds)
    last, timing_complete = None, start is not None
    session = _Session(binding, public)
    entry_ids = set()
    for row in rows:
        if row['type'] == 'session' or row.get('sessionId', session_id) != session_id:
            raise _SourceProblem('foreign_session_entry')
        if 'id' in row:
            if not isinstance(row['id'], str) or row['id'] in entry_ids:
                raise _SourceProblem('invalid_or_repeated_entry_id')
            entry_ids.add(row['id'])
        written = _instant(row.get('timestamp'))
        msg = row.get('message')
        sent = _message_time(msg.get('timestamp')) if isinstance(msg, dict) else None
        if bounds and (written is None or isinstance(msg, dict) and 'timestamp' in msg and sent is None):
            raise _SourceProblem('unverifiable_timestamp')
        _check_scope(written, start, bounds)
        _check_scope(sent, start, bounds)
        instant = written or sent
        if instant is None:
            timing_complete = False
        elif last is None or instant > last:
            last = instant
        session.observe(row)
    span = bounds or ((start, last) if timing_complete and last is not None else None)
    return session.finish(span, 'operator' if bounds else 'transcript'), span


def _capture(binding, path, bounds, public, inodes, header_ids):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise _SourceProblem('not_regular_file')
            identity = (before.st_dev, before.st_ino)
            if identity in inodes:
                raise ValueError('duplicate session source')
            inodes.add(identity)
            result = _read_session(stream, binding, public, bounds, header_ids)
            after = os.fstat(stream.fileno())
            if (before.st_size, before.st_ctime_ns) != (after.st_size, after.st_ctime_ns):
                raise _SourceProblem('source_changed')
            return result
    except (OSError, UnicodeError, _SourceProblem) as exc:
        report = _observation(binding)
        report['flags'] = [str(exc) if isinstance(exc, _SourceProblem) else 'unreadable_source']
        return report, None


def summarize_sessions(sessions: list[dict]) -> dict:
    """Summarize one trusted trial manifest in input order. See module contract."""
    bindings, public = _bindings(sessions)
    reports, spans = [], []
    inodes, header_ids = set(), set()
    flags = set() if bindings else {'no_sessions'}
    total = 0.0 if bindings else None
    for binding, path, bounds in bindings:
        report, span = _capture(binding, path, bounds, public, inodes, header_ids)
        reports.append(report)
        flags.update(report['flags'])
        total = _sum_known(total, report['cost_usd'])
        if span:
            spans.append(span)
    if total is None and reports and all(r['cost_usd'] is not None for r in reports):
        flags.add('cost_overflow')
    wall = None
    if spans and len(spans) == len(reports):
        wall = (max(end for _, end in spans) - min(start for start, _ in spans)).total_seconds()
    return {'sessions': reports, 'flags': sorted(flags), 'complete': not (flags - _EXECUTION_FLAGS),
            'cost_usd': total, 'wall_seconds': wall}
