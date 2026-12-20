"""Coordinate the two durable Git checkpoints for a reviewed build."""

import re
import subprocess
from pathlib import Path

from . import archive_git, artifacts, beads, delivery, okf


PREFIX = 'gc.momotron.'


def git(repo, *args):
    p = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
    if p.returncode:
        raise ValueError(p.stderr.strip() or f'git {args[0]} failed')
    return p.stdout.strip()


def checked_oid(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', value):
        raise ValueError('missing or invalid pinned Git commit')
    return value


def feature(build):
    name = f'feature/momotron-{build.workflow}'
    git(build.repo, 'check-ref-format', '--branch', name)
    return name


def bind_base(build):
    branch = feature(build)
    if PREFIX + 'archive_base' in build.meta:
        if branch != build.meta.get(PREFIX + 'archive_branch'):
            raise ValueError('feature branch binding changed')
        return checked_oid(build.meta[PREFIX + 'archive_base'])
    if git(build.repo, 'for-each-ref', '--format=%(refname)', f'refs/heads/{branch}'):
        raise ValueError(f'feature branch {branch} already exists for an unbound workflow')
    base = checked_oid(git(build.repo, 'rev-parse', '--verify', 'HEAD^{commit}'))
    base_branch = git(build.repo, 'branch', '--show-current') or build.default_branch
    build.stamp({PREFIX + 'archive_base': base, PREFIX + 'archive_branch': branch,
                 PREFIX + 'archive_base_branch': base_branch})
    return base


def review_checkout(build):
    raw = build.meta.get(PREFIX + 'review_worktree')
    if not raw or not Path(raw).is_absolute():
        raise ValueError('missing absolute path of the detached integrated review worktree')
    tree = Path(raw).resolve(strict=True)
    common = ('rev-parse', '--path-format=absolute', '--git-common-dir')
    if (tree == build.repo or Path(git(tree, 'rev-parse', '--show-toplevel')).resolve() != tree
            or Path(git(tree, *common)).resolve() != Path(git(build.repo, *common)).resolve()
            or git(tree, 'branch', '--show-current') or git(tree, 'status', '--porcelain', '--untracked-files=no')):
        raise ValueError('review requires a clean detached checkout of the feature repository')
    return checked_oid(git(tree, 'rev-parse', '--verify', 'HEAD^{commit}'))


def review_result(build, fix):
    prior = checked_oid(build.meta.get(PREFIX + 'delivery_commit'))
    oid = review_checkout(build)
    branch = feature(build)
    head = delivery._branch_head(build.repo, branch)
    if fix:
        delivery._history(build.repo, prior, [oid])
        if head not in (prior, oid):
            raise ValueError('feature head changed outside the current review')
        if head != oid:
            common = Path(git(build.repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
            archive_git._publish(common, branch, prior, oid, {build.default_branch.casefold()})
        build.stamp({PREFIX + 'delivery_commit': oid, PREFIX + 'reviewed_commit': 'pending'})
    else:
        if not (prior == head == oid):
            raise ValueError('review checkout and integrated feature head differ')
        delivery.verify_delivery(build)
        build.stamp({PREFIX + 'reviewed_commit': oid})
    return {'branch': branch, 'commit': oid}


def checkpoint_parent(build, phase):
    if phase == 'planning':
        return bind_base(build)
    parent = checked_oid(build.meta.get(PREFIX + 'delivery_commit'))
    if parent != build.meta.get(PREFIX + 'reviewed_commit'):
        raise ValueError('delivery has not been accepted at its current revision')
    # The archive may have reached the branch before its root stamp. Check
    # ancestry here and the entire archive tree in commit_archive on replay.
    tip = git(build.repo, 'rev-parse', '--verify', 'refs/heads/' + feature(build))
    delivery.verify_delivery(build, final_commit=tip if tip != parent else None)
    return parent


def tracked_blob(repo, oid, path):
    return subprocess.check_output(['git', '-C', str(repo), 'cat-file', 'blob', f'{oid}:{path}'])


def planning_evidence(build, files):
    planning = checked_oid(build.meta.get(PREFIX + 'planning_commit'))
    prior = okf.project(build, 'planning', None)
    del prior['plans/index.md']
    expected = {}
    for path, value in prior.items():
        if tracked_blob(build.repo, planning, path) != value:
            raise ValueError(f'planning archive drift at {path}')
        if files[path] != value:
            if not path.endswith('/index.md'):
                raise ValueError(f'final archive changes frozen planning evidence at {path}')
            expected[path] = value
    return expected


def checkpoint(build, accepted, phase):
    """Archive against a pinned parent and recover a write after a lost reply."""
    if build.meta.get(PREFIX + 'materialized') != accepted['digest']:
        raise ValueError('implementation convoy has not been materialized for this revision')
    branch = feature(build)
    parent = checkpoint_parent(build, phase)

    index_path = 'plans/index.md'
    index_entry = git(build.repo, 'ls-tree', parent, '--', index_path)
    previous_index = None
    if index_entry:
        previous_index = tracked_blob(build.repo, parent, index_path)
    files = okf.project(build, phase, previous_index)
    index = files.pop(index_path)
    folder = next(p.removesuffix('decomposition.yaml') for p in files if p.endswith('/decomposition.yaml'))
    for name, key in [('decomposition.md', 'decomposition_digest'), ('task-graph/materialization.json', 'receipt_digest')]:
        if artifacts._hash(files[folder + name]) != build.meta.get(PREFIX + key):
            raise ValueError(f'{name} changed after materialization')

    def update_index(current):
        if current != previous_index:
            raise ValueError('plans catalog changed while preparing the archive')
        return index

    released = build.meta.get(PREFIX + 'released_commit')
    if phase == 'planning' and released:
        commit = checked_oid(build.meta.get(PREFIX + 'planning_commit'))
        git(build.repo, 'merge-base', '--is-ancestor', commit, 'refs/heads/' + branch)
        if released != commit or any(tracked_blob(build.repo, commit, p) != raw
                                     for p, raw in {index_path: index, **files}.items()):
            raise ValueError('released planning commit differs from the approved documents')
        return {'branch': branch, 'commit': commit, 'changed': False}

    expected = planning_evidence(build, files) if phase == 'final' else {}

    result = archive_git.commit_archive(build.repo, branch, files, f'Archive {phase} documents for {build.workflow}',
                                        update_index=update_index, expected=expected, expected_head=parent,
                                        create_from=parent if phase == 'planning' else None,
                                        protected_branches=[build.default_branch])
    build.stamp({PREFIX + phase + '_commit': result['commit']})
    if phase == 'planning':
        convoy = build.meta['gc.build.implementation_convoy_id']
        store = beads._Store(build.city, build.rig)
        store.bd('update', convoy, '--set-metadata', f'target={branch}')
        if build.metadata(convoy).get('target') != branch:
            raise ValueError('implementation convoy did not retain its feature target')
        release(build, accepted)
        build.stamp({PREFIX + 'released_commit': result['commit']})
    return result


def release(build, accepted):
    return beads.materialize(city=build.city, rig=build.rig, root_id=build.workflow,
                             digest=accepted['digest'], tasks=accepted['tasks'], state_dir=build.graph,
                             convoy_spec=accepted['convoy'])
