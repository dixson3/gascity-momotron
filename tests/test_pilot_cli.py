"""Pilot CLI boundaries between Gas City, private Pi paths, and public scoring evidence."""

import json
import sys
import tempfile
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'assets/scripts'))
pilot = import_module('pilot')


class PilotCommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def document(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value))
        return str(path)

    def test_inventory_includes_closed_and_active_and_rejects_missing_or_ambiguous_sources(self):
        fresh, closed = str(uuid4()), str(uuid4())
        profile = {'rig': 'trial', 'role_models': {'gc.implementation-worker': pilot.WORKER}}
        rows = [{'rig': 'trial', 'template': 'trial/gc.implementation-worker', 'session_key': fresh, 'state': 'active'},
                {'rig': 'trial', 'template': 'trial/implementation-worker', 'session_key': closed, 'state': 'closed'},
                {'rig': 'other', 'template': 'other/pi', 'session_key': str(uuid4())}]
        with patch.object(pilot.subprocess, 'check_output', return_value=json.dumps({'sessions': rows})) as gc:
            self.document('first_' + fresh + '.jsonl', {})
            with self.assertRaisesRegex(ValueError, 'incomplete Pi inventory'):
                pilot.inventory(self.root, profile, self.root)
            self.document('second_' + closed + '.jsonl', {})
            bindings = pilot.inventory(self.root, profile, self.root)
            self.assertEqual({row['session_id'] for row in bindings}, {fresh, closed})
            self.assertEqual({row['role'] for row in bindings}, {'gc.implementation-worker'})
            self.assertIn('all', gc.call_args.args[0])
            self.document('duplicate_' + closed + '.jsonl', {})
            with self.assertRaisesRegex(ValueError, 'several Pi transcripts'):
                pilot.inventory(self.root, profile, self.root)

    def test_assess_counts_only_observed_candidate_and_rejects_stale_graph(self):
        identity = {'workflow': 'fixture-1', 'graph_digest': 'a' * 64}
        keys = ['parser', 'tests', 'blocked']
        predictions = {**identity, 'candidate': pilot.WORKER,
                       'tasks': {k: {'outcome': 'unassisted', 'reason': 'Pinned check'} for k in keys}}
        tasks = {k: {'outcome': 'unassisted', 'evidence': 'host-check', 'initial_model': pilot.WORKER} for k in keys}
        tasks['tests']['initial_model'] = pilot.STRONG
        tasks['blocked']['outcome'] = 'unobserved'
        pred = self.document('predictions.json', predictions)
        obs = self.document('observations.json', {**identity, 'tasks': tasks})
        args = ['assess', '--predictions', pred, '--observations', obs]
        result = pilot.command(args)
        self.assertEqual((result['matched_predictions'], result['comparable_tasks'], result['total_tasks']), (1, 1, 3))
        self.document('observations.json', {**identity, 'graph_digest': 'b' * 64, 'tasks': tasks})
        with self.assertRaisesRegex(ValueError, 'exact frozen workflow'):
            pilot.command(args)

    def test_cli_rejects_edited_host_evidence_before_scoring(self):
        sessions = self.document('sessions.json', [])
        manifest = self.document('manifest.json', {'verdict': {'evidence_sha256': '0' * 64}})
        evidence = self.document('checks.json', {'checks': 'edited'})
        with self.assertRaisesRegex(ValueError, 'differs from the verdict'):
            pilot.command(['score', '--manifest', manifest, '--sessions', sessions, '--evidence', evidence])
