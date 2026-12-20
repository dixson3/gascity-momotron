# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Cook and exercise a workflow in disposable embedded Beads stores, without agents."""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile

import yaml


PACK = Path(__file__).resolve().parents[1]
TYPES = 'molecule,convoy,message,event,gate,merge-request,agent,role,rig,session,spec,convergence,step,startup-health-episode'


def smoke(base, layers, python_dir, cache_dir):
    city = base / 'city'
    rig = base / 'rig'
    home = base / 'home'
    for path in (city / '.gc', rig, home):
        path.mkdir(parents=True)
    env = {'PATH': os.environ['PATH'], 'HOME': str(home), 'GC_HOME': str(base / 'gc-home'),
           'UV_PYTHON_INSTALL_DIR': python_dir, 'UV_CACHE_DIR': cache_dir, 'UV_PYTHON_PREFERENCE': 'only-managed',
           'BD_NON_INTERACTIVE': '1'}

    def cmd(*argv, cwd=city, fail=False, extra=None):
        result = subprocess.run(argv, cwd=cwd, env={**env, **(extra or {})}, capture_output=True, text=True, timeout=90)
        if (result.returncode != 0) != fail:
            raise AssertionError(f'{argv} returned {result.returncode}\n{result.stdout}\n{result.stderr}')
        return result.stdout

    def gc(*args):
        return json.loads(cmd('gc', *args, '--json'))

    (city / '.gc/site.toml').write_text(f'workspace_name="fixture-city"\n[[rig]]\nname="fixture"\npath={json.dumps(str(rig))}\n')
    (city / 'city.toml').write_text('[workspace]\nprovider="pi"\n[providers.pi]\nbase="builtin:pi"\n'
                                      '[[rigs]]\nname="fixture"\nprefix="fx"\n[rigs.imports.gc]\n'
                                      f'source={json.dumps(str(layers["gc"] / "roles"))}\n')
    (city / 'pack.toml').write_text('[pack]\nname="fixture"\nschema=2\n' + ''.join(
        f'[imports.{name}]\nsource={json.dumps(str(path))}\n' for name, path in {**layers, 'momotron': PACK}.items()))
    for path, prefix in ((city, 'fc'), (rig, 'fx')):
        cmd('git', 'init', '-q', cwd=path)
        cmd('bd', 'init', '--non-interactive', '-p', prefix, cwd=path)
        cmd('bd', 'config', 'set', 'types.custom', TYPES, cwd=path)
    cmd('git', 'symbolic-ref', 'HEAD', 'refs/heads/main', cwd=rig)
    cmd('git', 'config', 'user.name', 'Test operator', cwd=rig)
    cmd('git', 'config', 'user.email', 'fixture@localhost', cwd=rig)
    (rig / 'plans').mkdir(exist_ok=True)
    (rig / 'plans/index.md').write_text("---\nokf_version: '0.2'\n---\n\n# Plans\n\n- [Older plan](old/index.md)\n")
    cmd('git', 'add', '--', 'plans/index.md', cwd=rig)
    cmd('git', 'commit', '-qm', 'Initial project', cwd=rig)
    base_oid = cmd('git', 'rev-parse', 'HEAD', cwd=rig).strip()
    source = gc('bd', '--rig', 'fixture', 'create', '--title', 'Fixture request')['id']
    root = rig / 'plans' / source / 'build'
    root.mkdir(parents=True)
    candidate = 'magpie/codex/gpt-6.2-sol'
    cooked = gc('formula', 'cook', 'build-reviewed-graph', '--rig', 'fixture', '--attach', source,
                '--var', f'artifact_root={root}', '--var', f'pilot_candidate={candidate}')
    workflow = cooked['workflow_root_id']
    rows = gc('bd', '--rig', 'fixture', 'list', '--include-infra', '--include-ephemeral', '--all', '--limit=0')
    steps = {row['metadata']['momotron.operation']: row['id'] for row in rows
             if 'momotron.operation' in row.get('metadata', {}) and ('iteration.1' in row['metadata']['gc.step_ref'])}

    def graph(op, *args, fail=False):
        out = cmd('gc', 'momotron', 'graph', '--step', steps[op], *args, fail=fail)
        return {} if fail else json.loads(out)

    def gate(name, op, *, fail=False):
        cmd(str(PACK / 'assets/scripts/checks' / f'momograph-{name}.sh'), fail=fail,
            cwd=rig, extra={'GC_BEAD_ID': steps[op], 'BEADS_DIR': str(rig / '.beads')})

    def count():
        return len(gc('bd', '--rig', 'fixture', 'list', '--include-infra', '--include-ephemeral', '--all', '--limit=0'))

    (root / 'requirements.md').write_text('---\ntrace:\n  coverage: [{id: REQ-1, status: covered}]\n---\n# Requirements\n')
    plan = root / 'plan.md'
    plan.write_text('# Plan\nImplement the service and verify it.\n')
    cmd('gc', 'bd', '--rig', 'fixture', 'update', workflow, '--set-metadata', f'gc.build.requirements_path={root}/requirements.md',
        '--set-metadata', f'gc.build.plan_path={plan}', '--set-metadata', f'gc.build.decomposition_path={root}/decomposition.md')
    status = graph('freeze', 'status')
    task = {'key': 'implement', 'type': 'task', 'title': 'Implement', 'description': 'Deliver the service.',
            'dependencies': [], 'verification': ['make test'], 'acceptance_criteria': ['Service starts.'], 'requirements': ['REQ-1']}
    test = {**deepcopy(task), 'key': 'test', 'title': 'Verify', 'dependencies': ['implement']}
    payload = {'target_rig': 'fixture', 'convoys': [{'key': 'delivery', 'title': 'Delivery', 'description': 'Service', 'beads': [task, test]}]}

    assert status['pilot_candidate'] == candidate
    predictions = {'candidate': candidate, 'tasks': {key: {'outcome': 'unassisted', 'reason': 'Bounded fixture.'}
                                                     for key in ('implement', 'test')}}

    def freeze():
        body = '## Bead Creation Payload\n\n```yaml\n' + yaml.safe_dump(payload) + '```\n'
        Path(status['draft']).write_text(body)
        graph('freeze', 'freeze', fail=True)
        Path(status['draft']).write_text(body + '\n## Worker Predictions\n```yaml\n' + yaml.safe_dump(predictions) + '```\n')
        return graph('freeze', 'freeze')

    def review(snapshot, lane, findings=None):
        report = {k: snapshot[k] for k in ('digest', 'requirements_digest', 'plan_digest')}
        report.update(lane=lane, findings=findings or [], verdict='revise' if findings else 'accept')
        path = root / 'task-graph/inbox' / snapshot['digest'] / (lane + '.json')
        path.write_text(json.dumps(report))
        graph(lane, 'submit', lane, snapshot['digest'])

    before = count()
    first = freeze()
    review(first, 'implementation')
    review(first, 'test-risk', [{'id': 'T1', 'severity': 'blocker', 'message': 'Missing failure-path test.'}])
    graph('approved', 'approved', fail=True)
    gate('approved', 'approved', fail=True)
    graph('materialize', 'materialize', fail=True)
    assert count() == before, 'rejected revision created implementation work'
    payload['dispositions'] = [{'lane': 'test-risk', 'id': 'T1', 'disposition': 'addressed', 'rationale': 'Added refusal assertion.'}]
    test['acceptance_criteria'] = ['Invalid input fails.']
    second = freeze()
    graph('implementation', 'submit', 'implementation', first['digest'], fail=True)
    review(second, 'implementation')
    review(second, 'test-risk')
    graph('approved', 'approved')
    gate('approved', 'approved')
    original = plan.read_bytes()
    plan.write_text('# Changed after review\n')
    graph('materialize', 'materialize', fail=True)
    assert count() == before, 'stale input created implementation work'
    plan.write_bytes(original)
    receipt = graph('materialize', 'materialize')
    gate('materialized', 'materialize')
    after = count()
    assert graph('materialize', 'materialize') == receipt and count() == after
    assert len(receipt['beads']) == 2 and receipt['digest'] == second['digest']
    validator = layers['gc'] / 'assets/scripts/validate_build_artifact.py'
    cmd('uv', 'run', '--no-project', '--with', 'PyYAML==6.0.3', 'python', str(validator),
        '--schema', 'gc.build.decomposition.v1', '--path', str(root / 'decomposition.md'))
    # Pin the request's graph before a worker can claim its first task.
    assert receipt['beads']['implement'] not in {row['id'] for row in gc('bd', '--rig', 'fixture', 'ready')}
    doc = root / 'decomposition.md'
    original = doc.read_bytes()
    doc.write_bytes(original + b'\nEdited after validation\n')
    graph('archive-planning', 'archive-planning', fail=True)
    doc.write_bytes(original)
    graph('archive-planning', 'archive-planning')
    gate('planning-commit', 'archive-planning')
    ref = f'feature/momotron-{workflow}'
    planning_oid = cmd('git', 'rev-parse', ref, cwd=rig).strip()
    assert graph('archive-planning', 'archive-planning')
    assert planning_oid == cmd('git', 'rev-parse', ref, cwd=rig).strip()
    assert receipt['beads']['implement'] in {row['id'] for row in gc('bd', '--rig', 'fixture', 'ready', '--limit=0')}
    assert 'plans/index.md' in cmd('git', 'ls-tree', '-r', '--name-only', ref, cwd=rig).splitlines()
    paths = cmd('git', 'ls-tree', '-r', '--name-only', ref, cwd=rig).splitlines()
    exported = next(path for path in paths if path.endswith('/decomposition.yaml'))
    assert yaml.safe_load(cmd('git', 'show', f'{ref}:{exported}', cwd=rig)) == payload
    checkout = base / 'worker'
    cmd('git', 'worktree', 'add', '-q', '--detach', str(checkout), planning_oid, cwd=rig)
    for key in ['implement', 'test']:
        (checkout / (key + '.txt')).write_text(key + '\n')
        cmd('git', 'add', '--', key + '.txt', cwd=checkout)
        cmd('git', 'commit', '-qm', key, cwd=checkout)
        tip = cmd('git', 'rev-parse', 'HEAD', cwd=checkout).strip()
        anchor = receipt['beads'][key]
        cmd('gc', 'bd', '--rig', 'fixture', 'update', anchor, '--set-metadata', 'gc.outcome=pass',
            '--set-metadata', f'work_dir={checkout}', '--set-metadata', f'gc.momotron.result_commit={tip}')
        cmd('gc', 'bd', '--rig', 'fixture', 'close', anchor, '--reason=Verified fixture implementation')
    graph('integrate', 'integrate')
    gate('delivery-commit', 'integrate')
    integrated = cmd('git', 'rev-parse', ref, cwd=rig).strip()
    review_tree = base / 'review'
    cmd('git', 'worktree', 'add', '-q', '--detach', str(review_tree), integrated, cwd=rig)
    cmd('gc', 'bd', '--rig', 'fixture', 'update', workflow, '--set-metadata', f'gc.momotron.review_worktree={review_tree}')
    graph('review-delivery', 'accept-delivery')
    (review_tree / 'test.txt').write_text('review fix\n')
    cmd('git', 'commit', '-qam', 'Address implementation review', cwd=review_tree)
    graph('review-delivery', 'accept-delivery', fail=True)
    graph('review-delivery', 'review-fix')
    graph('archive-final', 'archive-final', fail=True)  # The fix needs fresh approval.
    graph('review-delivery', 'accept-delivery')
    graph('archive-final', 'archive-final', fail=True)  # Reports are required.
    for key, name, schema in [('implementation_summary', 'implementation-summary', 'implementation-summary'),
                              ('review_report', 'review-report', 'review'), ('final_report', 'factory-run', 'final-report')]:
        path = root / (name + '.md')
        front = {'schema': f'gc.build.{schema}.v1', 'workflow': {'id': workflow, 'formula': 'build-reviewed-graph'},
                 'status': 'approved'}
        path.write_text('---\n' + yaml.safe_dump(front) + '---\n# ' + name + '\n\nVerified the feature.\n')
        cmd('gc', 'bd', '--rig', 'fixture', 'update', workflow, '--set-metadata', f'gc.build.{key}_path={path}')
    graph('archive-final', 'archive-final')
    gate('final-commit', 'archive-final')
    final = cmd('git', 'rev-parse', ref, cwd=rig).strip()
    graph('archive-final', 'archive-final')
    assert graph('archive-planning', 'archive-planning')['commit'] == planning_oid
    assert final == cmd('git', 'rev-parse', ref, cwd=rig).strip()
    assert base_oid == cmd('git', 'rev-parse', 'HEAD', cwd=rig).strip()
    copy = base / 'fresh-clone'
    cmd('git', 'clone', '--quiet', '--single-branch', '--branch', ref, str(rig), str(copy))
    assert 'Older plan' in (copy / 'plans/index.md').read_text()
    assert (copy / 'plans' / source / 'index.md').is_file()
    assert (copy / 'test.txt').read_text() == 'review fix\n'
    assert yaml.safe_load((copy / exported).read_text()) == payload
    packet = json.loads((copy / exported).with_name('worker-predictions.json').read_bytes())
    assert packet == {**predictions, 'workflow': workflow, 'graph_digest': second['digest']}
    for file in ['requirements.md', 'decomposition.md', 'implementation-summary.md', 'review-report.md', 'factory-run.md']:
        assert list((copy / 'plans').rglob(file)), file
    assert list((copy / 'plans').rglob('plan.md')) or list((copy / 'plans').rglob('implementation-plan.md'))
    observations = {k: packet[k] for k in ('workflow', 'graph_digest')}
    observations['tasks'] = {k: {'initial_model': candidate, 'outcome': 'unassisted', 'evidence': 'fixture check'}
                             for k in predictions['tasks']}
    observed = base / 'observed.json'
    observed.write_text(json.dumps(observations))
    assessed = json.loads(cmd('gc', 'momotron', 'pilot', 'assess', '--observations', str(observed),
                              '--predictions', str((copy / exported).with_name('worker-predictions.json'))))
    assert assessed['matched_predictions'] == assessed['comparable_tasks'] == 2
    print('PASS: fresh clone contains the reviewed code, planning archive and pilot predictions. Installed pilot command assessed both fixture tasks.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference-city', required=True, type=Path, help='read-only source of installed base-pack paths')
    args = parser.parse_args()
    recipe = json.loads(subprocess.check_output(['gc', '--city', str(args.reference_city), 'formula', 'show', 'build-basic', '--json']))
    parents = [Path(directory).parent for directory in recipe['search_paths']]
    layers = {'gc': next(p for p in parents if (p / 'formulas/build-basic.formula.toml').is_file()),
              'core': next(p for p in parents if p.name == 'core'),
              'bd': next(p.parent for p in parents if p.name == 'dolt' and p.parent.name == 'bd')}
    python_dir = subprocess.check_output(['uv', 'python', 'dir'], text=True).strip()
    cache_dir = subprocess.check_output(['uv', 'cache', 'dir'], text=True).strip()
    with tempfile.TemporaryDirectory(prefix='gc-momotron-smoke-') as tmp:
        smoke(Path(tmp), layers, python_dir, cache_dir)
