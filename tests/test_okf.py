"""Archive projections use the real freeze, review and approval journal."""

import json
import os
import re
import tempfile
import unittest
from importlib import import_module
from pathlib import Path

from test_artifacts import Run

okf = import_module('momograph.okf')


class Build:
    def __init__(self, repo, relative, *, history=False):
        self.repo = repo
        self.root = repo / relative
        self.root.mkdir(parents=True)
        self.run = run = Run(self.root)
        self.graph = self.root / 'task-graph'
        self.workflow, self.rig = run.workflow, run.rig
        self.plan, self.requirements = run.plan, run.req
        self.decomposition = self.root / 'decomposition.md'
        self.decomposition.write_bytes(b'# Decomposition\r\n\r\nVerified task mapping.\r\n')
        self.plan.write_bytes(b'# Restore archived invoices\r\n\r\nUse an exact copy.\r\n')
        if history:
            first = run.freeze()
            run.submit(first, 'implementation')
            finding = {'id': 'T1', 'severity': 'blocker', 'message': 'Verify the restore.'}
            run.submit(first, 'test-risk', run.review(first, 'test-risk', 'revise', [finding]))
            run.payload['dispositions'] = [{'lane': 'test-risk', 'id': 'T1', 'disposition': 'addressed',
                                            'rationale': 'Added a restore check.'}]
            run.graph('Revised task graph')
        run.draft.write_bytes(run.draft.read_bytes().replace(b'```yaml\n', b'```yaml\n# Approved payload\n')
                              .replace(b'\n', b'\r\n'))
        self.frozen = run.freeze()
        self.approved = run.accept_both(self.frozen)
        self.meta = {'gc.momotron.revision': self.frozen['digest'], 'gc.var.artifact_root': relative}
        self.provenance = {'workflow': self.workflow, 'rig': self.rig, 'pack_commit': 'local-development'}
        self.receipt = {**self.provenance, **{k: self.frozen[k] for k in ('digest', 'plan_digest', 'requirements_digest')},
                        'convoy_id': 'demo-1', 'convoy_key': 'build', 'beads': {'api': 'demo-2'},
                        'reviews': {k: v['report_digest'] for k, v in self.approved['reviews'].items()}}
        (self.graph / 'provenance.json').write_text(json.dumps(self.provenance))
        (self.graph / 'materialization.json').write_text(json.dumps(self.receipt))
        for key, name in [('implementation_summary', 'implementation-summary.md'), ('review_report', 'review-report.md'),
                          ('final_report', 'factory-run.md')]:
            self.meta[f'gc.build.{key}_path'] = str(self.root / name)

    def artifact(self, key):
        # Model graph.Build.under, which resolves the metadata-supplied path.
        return (self.repo / self.meta[f'gc.build.{key}_path']).resolve()

    def finalize(self):
        for key, schema in [('implementation_summary', 'implementation-summary'), ('review_report', 'review'),
                            ('final_report', 'final-report')]:
            self.artifact(key).write_bytes((f'---\r\nschema: gc.build.{schema}.v1\r\n'
                                            f'workflow: {{id: {self.workflow}, formula: build-reviewed-graph}}\r\n'
                                            f'status: approved\r\n---\r\n# {key}\r\n').encode())


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)

    def build(self, relative='plans/demo-42/build', **options):
        return Build(self.repo, relative, **options)

    def test_exact_frozen_bytes_complete_journal_and_allowlist(self):
        build = self.build(history=True)
        expected_graph = build.run.draft.read_bytes()
        expected_payload = expected_graph.split(b'```yaml\r\n')[1].removesuffix(b'```\r\n')
        build.run.draft.write_text('Later working draft')
        (build.graph / 'draft.md').write_text('private working draft')
        (build.graph / 'inbox').mkdir()
        (build.graph / 'inbox' / 'unsubmitted.yaml').write_text('private comment')
        (build.graph / '.lock').touch()
        (build.graph / 'materializing.json').write_text('attempt state')
        (build.graph / 'journal' / ('.stage-' + 'a' * 32)).mkdir()
        result = okf.project(build, 'planning', None)
        prefix = 'plans/demo-42/'
        bundle = {key.removeprefix(prefix): value for key, value in result.items() if key.startswith(prefix)}
        self.assertEqual(result['plans/index.md'].count(b'(demo-42/index.md)'), 1)
        self.assertIn(b'[Restore archived invoices]', result['plans/index.md'])
        self.assertIn(b'# Restore archived invoices', bundle['index.md'])
        for idx in (result['plans/index.md'], bundle['index.md']):
            self.assertTrue(idx.startswith(b"---\nokf_version: '0.2'\n---\n"))
            self.assertNotIn(b'type:', idx)
        self.assertEqual(bundle['plan.md'], build.plan.read_bytes())
        self.assertEqual(bundle['requirements.md'], build.requirements.read_bytes())
        self.assertEqual(bundle['decomposition.md'], build.decomposition.read_bytes())
        self.assertEqual(bundle['decomposition.yaml'], expected_payload)
        self.assertIn(b'# Approved payload\r\n', bundle['decomposition.yaml'])
        journal = build.graph / 'journal'
        members = [journal / 'HEAD', *(f for event in journal.glob('[0-9]*') for f in event.iterdir())]
        journal_paths = {path.relative_to(build.root).as_posix() for path in members}
        expected = {'index.md', 'requirements.md', 'plan.md', 'decomposition.md', 'decomposition.yaml',
                    'task-graph/provenance.json', 'task-graph/materialization.json', *journal_paths}
        self.assertEqual(set(bundle), expected)
        self.assertEqual(set(result), {prefix + key for key in expected} | {'plans/index.md'})
        for path in [*members, build.graph / 'provenance.json', build.graph / 'materialization.json']:
            self.assertEqual(bundle[path.relative_to(build.root).as_posix()], path.read_bytes())
        for review in build.approved['reviews'].values():
            name = Path(review['report_path']).relative_to(build.root).as_posix()
            self.assertIn(f'({name})'.encode(), bundle['index.md'])
        for target in re.findall(rb'\]\(([^)]+)\)', bundle['index.md']):
            relative = target.decode()
            self.assertTrue(relative in bundle or relative.endswith('/') and any(k.startswith(relative) for k in bundle))
        self.assertEqual(okf.project(build, 'planning', result['plans/index.md']), result)

    def test_final_adds_three_reports_and_preserves_planning_evidence(self):
        build = self.build()
        planning = okf.project(build, 'planning', None)
        with self.assertRaises(ValueError):
            okf.project(build, 'final', planning['plans/index.md'])
        build.finalize()
        final = okf.project(build, 'final', planning['plans/index.md'])
        prefix = 'plans/demo-42/'
        self.assertEqual(set(final) - set(planning), {prefix + name for name in (
            'implementation-summary.md', 'review-report.md', 'factory-run.md')})
        for key, value in planning.items():
            if key != prefix + 'index.md':
                self.assertEqual(final[key], value)
        for key in set(final) - set(planning):
            name = Path(key).name
            self.assertEqual(final[key], (build.root / name).read_bytes())
            self.assertIn(f'({name})'.encode(), final[prefix + 'index.md'])
        self.assertEqual(final, okf.project(build, 'final', final['plans/index.md']))

    def test_plan_review_and_final_delivery_receipt_are_optional_exact_inputs(self):
        build = self.build()
        build.finalize()
        note = build.root / 'readiness-note'
        note.write_bytes(b'# Plan readiness\r\n\r\nVerified.\r\n')
        build.meta['gc.build.plan_review_report_path'] = note.relative_to(self.repo).as_posix()
        delivery = build.graph / 'delivery.json'
        delivery.write_bytes(b'{"delivery": "verified"}\n')
        prefix = 'plans/demo-42/'
        planning = okf.project(build, 'planning', None)
        self.assertNotIn(prefix + 'task-graph/delivery.json', planning)
        final = okf.project(build, 'final', planning['plans/index.md'])
        for result in (planning, final):
            self.assertEqual(result[prefix + 'plan-review-report.md'], note.read_bytes())
            self.assertIn(b'(plan-review-report.md)', result[prefix + 'index.md'])
        self.assertIn(b'(task-graph/delivery.json)', final[prefix + 'index.md'])
        self.assertEqual(final[prefix + 'task-graph/delivery.json'], delivery.read_bytes())
        delivery.unlink()
        delivery.symlink_to(build.root / 'absent')
        with self.assertRaises(ValueError):
            okf.project(build, 'final', None)
        note.unlink()
        with self.assertRaises(ValueError):
            okf.project(build, 'planning', None)

    def test_final_report_schema_workflow_and_status(self):
        build = self.build()
        build.finalize()
        for role in ('implementation_summary', 'review_report', 'final_report'):
            path = build.artifact(role)
            original = path.read_bytes()
            for old, new, error in [(b'gc.build.', b'foreign.', 'schema'), (b'demo-workflow', b'wrong', 'workflow'),
                                    (b'approved', b'draft', 'status')]:
                path.write_bytes(original.replace(old, new))
                with self.subTest(role=role, error=error), self.assertRaisesRegex(ValueError, error):
                    okf.project(build, 'final', None)
            path.write_bytes(original.replace(b'approved', b'blocked'))
            self.assertEqual(okf.project(build, 'final', None)['plans/demo-42/' + path.name], path.read_bytes())

    def test_managed_insertion_preserves_existing_prose_and_other_features(self):
        first = self.build()
        second = self.build('plans/demo-43/build')
        manual = b'---\r\nowner: releases\r\n---\r\n# Shipped plans\r\n\r\n- [Legacy](legacy/)\r\nAgent notes.'
        index = okf.project(first, 'planning', manual)['plans/index.md'] + b'\r\nLeave this here.\r\n'
        both = okf.project(second, 'planning', index)['plans/index.md']
        added = b'- [Restore archived invoices](demo-43/index.md) - demo-workflow\r\n'
        self.assertEqual(both.replace(added, b''), index)
        self.assertTrue(both.startswith(manual))
        for build in [first, second]:
            self.assertEqual(okf.project(build, 'planning', both)['plans/index.md'], both)
        for broken in [index.replace(okf._END, b''), index.replace(okf._START, okf._END),
                       index + okf._START, index.replace(b' - demo-workflow', b' - another owner')]:
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                okf.project(first, 'planning', broken)

    def test_custom_roots_are_portable_and_do_not_collide(self):
        folders = set()
        for relative in ['builds/a/demo', 'builds/b/demo', 'plans/demo-42', 'plans/index.md/build',
                         'plans/_custom/build', 'custom/with spaces']:
            build = self.build(relative)
            result = okf.project(build, 'planning', None)
            folder, = [key.split('/')[1] for key in result if key.endswith('/plan.md') and key.count('/') == 2]
            self.assertRegex(folder, r'^_build-[a-f0-9]{64}$')
            self.assertNotIn(folder, folders)
            folders.add(folder)
            self.assertNotIn(str(self.repo).encode(), result['plans/index.md'])
            self.assertIn(f'({folder}/index.md)'.encode(), result['plans/index.md'])
            other = Build(self.repo / 'another-checkout', relative)
            self.assertEqual(okf.project(other, 'planning', None).keys(), result.keys())

    def test_closed_on_stale_revision_source_drift_and_mismatched_receipt(self):
        build = self.build()
        for path in (build.plan, build.requirements):
            before = path.read_bytes()
            path.write_bytes(before + b'\n')
            with self.assertRaisesRegex(ValueError, 'source bytes changed'):
                okf.project(build, 'planning', None)
            path.write_bytes(before)
        build.meta['gc.momotron.revision'] = 'a' * 64
        with self.assertRaisesRegex(ValueError, 'latest revision'):
            okf.project(build, 'planning', None)
        build.meta['gc.momotron.revision'] = build.frozen['digest']
        for update in [{'reviews': {}}, {'workflow': 'other'}, {'beads': {}}, {'digest': 'b' * 64}]:
            (build.graph / 'materialization.json').write_text(json.dumps({**build.receipt, **update}))
            with self.subTest(update=update), self.assertRaisesRegex(ValueError, 'receipt'):
                okf.project(build, 'planning', None)
        (build.graph / 'materialization.json').write_text(json.dumps(build.receipt))
        (build.graph / 'provenance.json').write_bytes(b'[]')
        with self.assertRaisesRegex(ValueError, 'provenance'):
            okf.project(build, 'planning', None)

    def test_closed_on_links_escaping_paths_and_journal_tampering(self):
        build = self.build()
        build.finalize()
        summary = build.artifact('implementation_summary')
        link = build.root / 'other.md'
        link.symlink_to(summary)
        hardlink = build.root / 'linked.md'
        os.link(summary, hardlink)
        with self.assertRaises(ValueError):
            okf.project(build, 'final', None)
        hardlink.unlink()
        for bad in [link, build.root / '..' / 'build' / summary.name, self.repo.parent / 'outside.md',
                    build.graph / 'draft.md', build.plan]:
            build.meta['gc.build.implementation_summary_path'] = str(bad)
            with self.subTest(path=bad), self.assertRaises(ValueError):
                okf.project(build, 'final', None)
        build.meta['gc.var.artifact_root'] = str(build.root / '..' / 'build')
        with self.assertRaises(ValueError):
            okf.project(build, 'planning', None)
        build.meta['gc.var.artifact_root'] = str(build.root)
        report = Path(build.approved['reviews']['test-risk']['report_path'])
        report.chmod(0o600)
        report.write_bytes(report.read_bytes() + b'\n')
        report.chmod(0o400)
        with self.assertRaises(ValueError):
            okf.project(build, 'planning', None)

    def test_secrets_in_history_final_report_or_index_refuse_without_value(self):
        build = self.build()
        build.finalize()
        token = b'ghp_' + b'a' * 32
        final = build.artifact('final_report')
        original = final.read_bytes()
        final.write_bytes(original + b'Pass API_KEY=${API_KEY} through the environment.\n')
        okf.project(build, 'final', None)
        for data in [token, b'{"password":"literal-private-value"}', b'-----BEGIN OPENSSH PRIVATE KEY-----']:
            final.write_bytes(original + data)
            with self.assertRaisesRegex(ValueError, 'credential') as exc:
                okf.project(build, 'final', None)
            self.assertNotIn(data.decode(), str(exc.exception))
        with self.assertRaisesRegex(ValueError, 'credential'):
            okf.project(build, 'planning', b'# Notes\n' + token)
        # The previous frozen revision is part of the published journal too.
        run = build.run
        run.graph(token.decode())
        run.accept_both(run.freeze())
        run.graph('Now clean')
        clean = run.freeze()
        clean_approval = run.accept_both(clean)
        build.meta['gc.momotron.revision'] = clean['digest']
        build.receipt.update(digest=clean['digest'], reviews={
            k: v['report_digest'] for k, v in clean_approval['reviews'].items()})
        (build.graph / 'materialization.json').write_text(json.dumps(build.receipt))
        with self.assertRaisesRegex(ValueError, 'credential'):
            okf.project(build, 'planning', None)


if __name__ == '__main__':
    unittest.main()
