"""Commit archive bytes to an explicitly owned, unoccupied local feature ref."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path


class ArchiveGitError(ValueError):
    """The destination, projection, or Git transaction was unsafe or failed."""


class _PrepareError(ArchiveGitError):
    """Git could not lock and compare the destination ref."""


_INDEX = 'plans/index.md'
_SHARED = {'main', 'master', 'trunk', 'develop', 'development', 'stable', 'staging',
           'production', 'release', 'gh-pages'}
# A caller can itself be running in a hook or with an alternate Git index.
_REPO_ENV = {'GIT_DIR', 'GIT_COMMON_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_NAMESPACE',
             'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_QUARANTINE_PATH',
             'GIT_SHALLOW_FILE', 'GIT_GRAFT_FILE', 'GIT_PREFIX', 'GIT_IMPLICIT_WORK_TREE',
             'GIT_LITERAL_PATHSPECS', 'GIT_GLOB_PATHSPECS', 'GIT_NOGLOB_PATHSPECS', 'GIT_ICASE_PATHSPECS'}


def _environment(index=None):
    env = {key: value for key, value in os.environ.items() if key not in _REPO_ENV}
    env.update(LC_ALL='C', GIT_OPTIONAL_LOCKS='0', GIT_NO_REPLACE_OBJECTS='1', GIT_LITERAL_PATHSPECS='1')
    if index is not None:
        env['GIT_INDEX_FILE'] = str(index)
    return env


def _git(repo, *args, data=None, index=None, missing_ok=False):
    cmd = ['git', '-C', str(repo)]
    if index is not None:
        # Synthetic indexes must not trigger hooks belonging to a real checkout.
        cmd.extend(['-c', f'core.hooksPath={os.devnull}', '-c', 'core.splitIndex=false',
                    '-c', 'core.sparseCheckout=false', '-c', 'core.fsmonitor=false', '-c', 'core.ignoreCase=false'])
    result = subprocess.run([*cmd, *args], input=data, capture_output=True, env=_environment(index))
    if result.returncode == 1 and missing_ok:
        return b''
    if result.returncode:
        raise ArchiveGitError(result.stderr.decode(errors='replace').strip() or f'git {args[0]} failed')
    return result.stdout


def _pin(repo, oid):
    if not isinstance(oid, str) or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', oid):
        raise ArchiveGitError('a pin must be a full Git commit object ID')
    resolved = _git(repo, 'rev-parse', '--verify', '--end-of-options', f'{oid}^{{commit}}').strip()
    if resolved != oid.encode():
        raise ArchiveGitError('a pin must identify the commit object itself')
    return oid


def _tip(repo, ref):
    # for-each-ref omits dangling symbolic refs. Never replace such an alias.
    if _git(repo, 'symbolic-ref', '--no-recurse', '-q', ref, missing_ok=True):
        raise ArchiveGitError(f'refusing symbolic branch {ref}')
    records = _git(repo, 'for-each-ref', '--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)', ref)
    for record in records.splitlines():
        name, oid, kind, symref = record.split(b'\0')
        if name == ref.encode():
            if kind != b'commit' or symref:
                raise ArchiveGitError(f'expected a direct local commit ref at {ref}')
            return oid.decode('ascii')
    return None


def _check_destination(repo, branch, protected):
    default = _git(repo, 'config', '--default', 'main', '--get', 'init.defaultBranch').rstrip(b'\n')
    defaults = {default}
    remotes = _git(repo, 'for-each-ref', '--format=%(refname)%00%(symref)', 'refs/remotes')
    for entry in remotes.splitlines():
        name, target = entry.split(b'\0')
        if name.endswith(b'/HEAD') and target.startswith(name[:-4]):
            defaults.add(target[len(name) - 4:])
    if (branch.casefold() in protected or branch.casefold().startswith(('release/', 'releases/', 'stable/'))
            or branch.encode() in defaults):
        raise ArchiveGitError(f'refusing protected branch {branch}')
    _check_worktrees(repo, branch)


def _check_worktrees(repo, branch):
    ref = f'refs/heads/{branch}'.encode()
    for record in _git(repo, 'worktree', 'list', '--porcelain', '-z').split(b'\0\0'):
        fields = record.split(b'\0')
        if not record:
            continue
        if b'bare' in fields:
            if _git(repo, 'symbolic-ref', '-q', 'HEAD', missing_ok=True).rstrip(b'\n') == ref:
                raise ArchiveGitError(f'refusing default branch {branch} of bare repository')
            continue
        worktree = Path(os.fsdecode(fields[0].removeprefix(b'worktree ')))
        if b'branch ' + ref in fields:
            raise ArchiveGitError(f'branch {branch} is checked out in worktree {worktree}')

    # Rebase (including --update-refs) and bisect may reserve a branch with
    # detached HEAD. Administrative state survives disconnected worktree mounts.
    try:
        linked = list((repo / 'worktrees').iterdir())
    except FileNotFoundError:
        linked = []
    for gitdir in [repo, *linked]:
        for state in ('rebase-merge/head-name', 'rebase-apply/head-name', 'rebase-merge/update-refs', 'BISECT_START'):
            try:
                refs = (gitdir / state).read_bytes().splitlines()
            except (FileNotFoundError, NotADirectoryError):
                continue
            if ref in refs or branch.encode() in refs:
                raise ArchiveGitError(f'branch {branch} is reserved by {gitdir / state}')


def _paths(files, expected, update_index):
    if _INDEX in files:
        raise ArchiveGitError(f'use update_index to merge {_INDEX}')
    if not expected.keys() <= files.keys() or any(not isinstance(v, bytes) for v in expected.values()):
        raise ArchiveGitError('expected must contain previous bytes for supplied archive paths')
    if any(not isinstance(v, bytes) for v in files.values()):
        raise ArchiveGitError('archive contents must be bytes')
    if update_index is not None and not callable(update_index):
        raise ArchiveGitError('update_index must be callable')
    paths = set(files)
    if update_index is not None:
        paths.add(_INDEX)
    ancestors = set()
    for path in paths:
        if (not isinstance(path, str) or not path.startswith('plans/') or '\\' in path
                or re.search(r'[\x00-\x1f\x7f\ud800-\udfff]', path)):
            raise ArchiveGitError(f'invalid archive path {path!r}')
        parts = path.split('/')
        if any(p in ('', '.', '..') or p.casefold().rstrip(' .') in ('.git', 'git~1') for p in parts):
            raise ArchiveGitError(f'invalid archive path {path!r}')
        ancestors.update('/'.join(parts[:i]) for i in range(1, len(parts)))
    if paths & ancestors or _INDEX in ancestors:
        raise ArchiveGitError('an archive file cannot also be a directory')
    return paths, ancestors


def _commit_info(repo, oid):
    header = _git(repo, 'cat-file', 'commit', oid).partition(b'\n\n')[0].splitlines()
    tree = header[0].removeprefix(b'tree ').decode('ascii')
    parents = [line[7:].decode('ascii') for line in header if line.startswith(b'parent ')]
    return tree, parents


def _tracked_files(repo, tree, paths, ancestors):
    entries = {}
    for record in _git(repo, 'ls-tree', '-r', '-t', '-z', tree, '--', 'plans').split(b'\0'):
        if record:
            head, name = record.split(b'\t', 1)
            path = os.fsdecode(name)
            mode, _, oid = head.split()
            if path in ancestors and mode != b'040000':
                raise ArchiveGitError(f'archive directory conflicts with tracked entry {path}')
            if path in paths:
                if mode != b'100644':
                    raise ArchiveGitError(f'archive path conflicts with tracked mode {mode.decode()} at {path}')
                entries[path] = oid.decode('ascii')
    return entries


def _project_tree(repo, tree, files, expected, update_index, paths, ancestors):
    entries = _tracked_files(repo, tree, paths, ancestors)
    changes = {}
    for path in sorted(paths):
        current = _git(repo, 'cat-file', 'blob', entries[path]) if path in entries else None
        desired = update_index(current) if path == _INDEX else files[path]
        if not isinstance(desired, bytes):
            raise ArchiveGitError(f'expected bytes for {path}')
        if current == desired:
            continue
        if path != _INDEX and expected.get(path) != current:
            raise ArchiveGitError(f'archive conflicts with existing or expected contents of {path}')
        changes[path] = desired
    if not changes:
        return tree

    # Stage from the branch tree. No real worktree or real index participates.
    with tempfile.TemporaryDirectory(prefix='momograph-archive-') as temp:
        index = Path(temp) / 'index'
        _git(repo, 'read-tree', '--no-recurse-submodules', tree, index=index)
        records = bytearray()
        for path, data in changes.items():
            blob = _git(repo, 'hash-object', '-w', '--stdin', data=data).strip()
            records.extend(b'100644 ' + blob + b'\t' + path.encode() + b'\0')
        _git(repo, 'update-index', '-z', '--index-info', data=records, index=index)
        projected = _git(repo, 'write-tree', index=index).strip().decode('ascii')
        diff = _git(repo, 'diff-tree', '-r', '--no-renames', '--name-only', '-z', tree, projected)
        if {os.fsdecode(path) for path in diff.split(b'\0') if path} != changes.keys():
            raise ArchiveGitError('Git tree differs outside or omits requested archive changes')
        return projected


def _publish(repo, branch, old, new, protected):
    """Lock the ref at old, recheck worktree ownership, then publish or verify."""
    ref = f'refs/heads/{branch}'
    if old == new:
        command = f'verify {ref} {old}'
    else:
        command = f'update {ref} {new} {old or "0" * len(new)}'
    args = ['git', '-C', str(repo), 'update-ref', '--no-deref', '-m', 'momograph archive', '--stdin']
    # A verbose reference-transaction hook must not block our protocol reads.
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, env=_environment()) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        try:
            proc.stdin.write(f'start\n{command}\nprepare\n'.encode())
            proc.stdin.flush()
            if proc.stdout.readline() != b'start: ok\n' or proc.stdout.readline() != b'prepare: ok\n':
                proc.communicate()
                errors.seek(0)
                raise _PrepareError(errors.read().decode(errors='replace').strip() or f'could not prepare {ref}')
            _check_destination(repo, branch, protected)
            if _tip(repo, ref) != old:
                raise ArchiveGitError(f'{ref} changed during the prepared transaction')
            output, _ = proc.communicate(b'commit\n')
            if proc.returncode or output != b'commit: ok\n':
                errors.seek(0)
                raise ArchiveGitError(errors.read().decode(errors='replace').strip() or f'could not commit {ref}')
        finally:
            if proc.poll() is None:
                proc.communicate(b'abort\n')


def commit_archive(repo: Path, branch: str, files: Mapping[str, bytes], message: str, *,
                   update_index: Callable[[bytes | None], bytes] | None = None,
                   expected: Mapping[str, bytes] | None = None, expected_head: str | None = None,
                   create_from: str | None = None, protected_branches: Iterable[str] = (),
                   max_attempts: int = 5) -> dict:
    """Return {branch, commit, changed} after a local compare-and-swap.

    Supply an exclusive local feature branch and keep it unoccupied during the
    call. Supply any project-specific shared base names in protected_branches.
    Sources may be untracked in any worktree. Existing archive files must match
    the desired bytes or their explicitly supplied previous bytes in expected.
    The pure update_index callback merges the current plans/index.md (or None).

    create_from permits atomic creation from that full commit ID. It also pins
    the parent, as does expected_head. A lost response can be retried against
    the exact direct child of the pinned parent with the same complete tree.
    Unpinned races recompute the projection from the winning tip. A rejected
    race can leave unreachable Git objects, just like other Git plumbing.
    """
    if (not isinstance(branch, str) or branch in ('', 'HEAD', '@') or branch.startswith(('-', 'refs/'))
            or re.search(r'[\x00-\x20\x7f\ud800-\udfff]', branch)):
        raise ArchiveGitError('expected an explicit short local branch name')
    if not isinstance(message, str) or not message.strip() or '\x00' in message:
        raise ArchiveGitError('expected a nonempty commit message')
    if not isinstance(max_attempts, int) or max_attempts < 1:
        raise ArchiveGitError('max_attempts must be positive')
    files = dict(files)
    expected = dict(expected or {})
    paths, ancestors = _paths(files, expected, update_index)
    repo = Path(os.fsdecode(_git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir').removesuffix(b'\n')))
    ref = f'refs/heads/{branch}'
    _git(repo, 'check-ref-format', ref)
    extra = (protected_branches,) if isinstance(protected_branches, str) else protected_branches
    protected = _SHARED.union(name.removeprefix('refs/heads/').casefold() for name in extra)
    if create_from is not None and expected_head is not None and create_from != expected_head:
        raise ArchiveGitError('create_from and expected_head must pin the same commit')
    pinned = create_from if create_from is not None else expected_head
    if pinned is not None:
        _pin(repo, pinned)

    for attempt in range(max_attempts):
        _check_destination(repo, branch, protected)
        tip = _tip(repo, ref)
        if tip is None and create_from is None:
            raise ArchiveGitError(f'local branch {branch} does not exist')
        base = pinned or tip
        tree, _ = _commit_info(repo, base)
        tip_tree = tree
        replay = tip is not None and tip != base
        if replay:
            tip_tree, parents = _commit_info(repo, tip)
            if parents != [base]:
                raise ArchiveGitError(f'branch {branch} has moved from pinned commit {base}')
        projected = _project_tree(repo, tree, files, expected, update_index, paths, ancestors)
        if replay:
            if projected == tree or tip_tree != projected:
                raise ArchiveGitError(f'branch {branch} does not match the archive from pinned commit {base}')
            commit = tip
        elif tree == projected:
            commit = base
        else:
            commit = _git(repo, 'commit-tree', projected, '-p', base, '-F', '-', data=message.encode()).strip().decode('ascii')
        try:
            _publish(repo, branch, tip, commit, protected)
        except _PrepareError as exc:
            moved = _tip(repo, ref) != tip
            busy = any(hint in str(exc) for hint in ('File exists', 'already locked'))
            if not moved and not busy:
                raise
            if attempt + 1 == max_attempts:
                raise ArchiveGitError(f'branch {branch} did not settle after {max_attempts} attempt(s): {exc}') from exc
            if not moved:
                time.sleep(0.01 * (attempt + 1))
            continue
        return {'branch': branch, 'commit': commit, 'changed': tip != commit}
    raise AssertionError('unreachable')
