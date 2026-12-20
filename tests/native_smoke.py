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
    source = gc('bd', '--rig', 'fixture', 'create', '--title', 'Fixture request')['id']
    root = rig / 'plans' / 'demo'
    root.mkdir(parents=True)
    cooked = gc('formula', 'cook', 'build-reviewed-graph', '--rig', 'fixture', '--attach', source,
                '--var', f'artifact_root={root}')
    workflow = cooked['workflow_root_id']
    rows = gc('bd', '--rig', 'fixture', 'list', '--include-infra', '--include-ephemeral', '--all', '--limit=0')
    steps = {row['metadata']['momotron.operation']: row['id'] for row in rows
             if 'momotron.operation' in row.get('metadata', {}) and '.iteration.1' in row['metadata']['gc.step_ref']}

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

    def freeze():
        Path(status['draft']).write_text('## Bead Creation Payload\n\n```yaml\n' + yaml.safe_dump(payload) + '```\n')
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
    view = gc('convoy', 'status', receipt['convoy_id'])
    print(f"PASS: rejected and stale graphs created zero beads; approved graph created {len(receipt['beads'])} tasks; "
          f"retry reused {view['convoy']['id']}; both dispatcher gates and upstream decomposition validation passed.")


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
