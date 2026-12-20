"""Real repository tests for local archive ref transactions."""

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'assets' / 'scripts'))
archive_git = import_module('momograph.archive_git')
commit_archive = archive_git.commit_archive
ArchiveGitError = archive_git.ArchiveGitError

BRANCH = 'feature/momotron-test'
INDEX = 'plans/index.md'
PLAN = 'plans/build-1/plan.md'


def git(repo, *args, data=None):
    result = subprocess.run(['git', '-C', str(repo), *args], input=data, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr.decode(errors='replace'))
    return result.stdout


def oid(repo, revision):
    return git(repo, 'rev-parse', '--verify', revision).strip().decode()


def local_state(repo):
    gitdir = Path(os.fsdecode(git(repo, 'rev-parse', '--absolute-git-dir').removesuffix(b'\n')))
    return (git(repo, 'status', '--porcelain=v1', '-z', '--untracked-files=all'),
            git(repo, 'rev-parse', '--abbrev-ref', 'HEAD'), oid(repo, 'HEAD'),
            git(repo, 'diff', '--binary'), git(repo, 'diff', '--cached', '--binary'),
            (gitdir / 'index').read_bytes())


class ArchiveGitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'PATH': os.environ['PATH'], 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_AUTHOR_NAME': 'Archive Tests', 'GIT_AUTHOR_EMAIL': 'archive@example.invalid',
            'GIT_COMMITTER_NAME': 'Archive Tests', 'GIT_COMMITTER_EMAIL': 'archive@example.invalid',
            'GIT_OPTIONAL_LOCKS': '0', 'LC_ALL': 'C',
        }, clear=True))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / 'launch'
        self.repo.mkdir()
        git(self.repo, 'init', '-q', '-b', 'main')
        (self.repo / 'src').write_bytes(b'base code\n')
        git(self.repo, 'add', 'src')
        git(self.repo, 'commit', '-qm', 'base')
        self.base = oid(self.repo, 'HEAD')

    def create(self, files, **kwargs):
        return commit_archive(self.repo, BRANCH, files, 'Planning archive', create_from=self.base, **kwargs)

    def test_untracked_sources_in_launch_and_unrelated_indexes_survive(self):
        worker = self.root / 'worker'
        git(self.repo, 'worktree', 'add', '-qb', 'separate-worker', str(worker))
        archived = b'\x00Original approval\r\n\xff'
        source = self.repo / PLAN
        source.parent.mkdir(parents=True)
        source.write_bytes(archived)
        for worktree in (self.repo, worker):
            (worktree / 'src').write_bytes(b'staged source\n')
            git(worktree, 'add', 'src')
            (worktree / 'src').write_bytes(b'unstaged source\n')
        (worker / 'plans').mkdir()
        (worker / INDEX).write_bytes(b'private staged index')
        git(worker, 'add', INDEX)
        launch_state, worker_state = local_state(self.repo), local_state(worker)
        files = {PLAN: source.read_bytes(), 'plans/a space/[literal]*.md': b'entry'}
        staged_elsewhere = self.root / 'unrelated.index'
        staged_elsewhere.write_bytes(b'unrelated bytes')
        with patch.dict(os.environ, {'GIT_INDEX_FILE': str(staged_elsewhere), 'GIT_DIR': str(self.root / 'wrong')}):
            result = commit_archive(source.parent, BRANCH, files, 'Archive planning',
                                    create_from=self.base, update_index=lambda old: old or b'catalog\n')
        self.assertEqual(result, {'branch': BRANCH, 'changed': True, 'commit': oid(self.repo, BRANCH)})
        self.assertEqual(oid(self.repo, BRANCH + '^'), self.base)
        self.assertEqual(git(self.repo, 'show', BRANCH + ':src'), b'base code\n')
        self.assertEqual((local_state(self.repo), local_state(worker)), (launch_state, worker_state))
        self.assertEqual(source.read_bytes(), archived)
        self.assertEqual(staged_elsewhere.read_bytes(), b'unrelated bytes')
        checkout = self.root / 'inspect'
        git(self.repo, 'worktree', 'add', '-q', str(checkout), BRANCH)
        for name, contents in {**files, INDEX: b'catalog\n'}.items():
            self.assertEqual((checkout / name).read_bytes(), contents)
        self.assertEqual(git(checkout, 'status', '--porcelain'), b'')

    def test_planning_fan_in_final_and_exact_lost_response_retries(self):
        plan_index = 'plans/build-1/index.md'
        planning = {PLAN: b'approved', plan_index: b'planning links'}
        merge_index = lambda old: (old or b'') + b'build-1\n'
        first = self.create(planning, update_index=merge_index)
        reflog = git(self.repo, 'reflog', 'show', BRANCH)
        again = self.create(planning, update_index=merge_index)
        self.assertEqual(again, {**first, 'changed': False})
        self.assertEqual(git(self.repo, 'reflog', 'show', BRANCH), reflog)
        worker = self.root / 'integration'
        git(self.repo, 'worktree', 'add', '-qb', 'integration-worker', str(worker), BRANCH)
        (worker / 'src').write_bytes(b'implementation and fan-in result\n')
        git(worker, 'commit', '-qam', 'first implementation task')
        sibling = self.root / 'other-task'
        git(self.repo, 'worktree', 'add', '-qb', 'sibling-worker', str(sibling), first['commit'])
        (sibling / 'other-src').write_bytes(b'second implementation task\n')
        git(sibling, 'add', 'other-src')
        git(sibling, 'commit', '-qm', 'second implementation task')
        git(worker, 'merge', '--no-ff', '-qm', 'fan in both workers', 'sibling-worker')
        reviewed = oid(worker, 'HEAD')
        self.assertEqual(oid(worker, reviewed + '^2'), oid(sibling, 'HEAD'))
        git(self.repo, 'update-ref', 'refs/heads/' + BRANCH, reviewed, first['commit'])
        final = {PLAN: b'approved', plan_index: b'final links', 'plans/build-1/review.md': b'accepted'}
        conditions = {'expected': {plan_index: planning[plan_index]}, 'expected_head': reviewed}
        result = commit_archive(self.repo, BRANCH, final, 'Final archive', **conditions)
        self.assertEqual(oid(self.repo, BRANCH + '^'), reviewed)
        self.assertEqual(git(self.repo, 'show', BRANCH + ':src'), b'implementation and fan-in result\n')
        self.assertEqual(git(self.repo, 'show', BRANCH + ':other-src'), b'second implementation task\n')
        self.assertEqual(git(self.repo, 'show', BRANCH + ':' + INDEX), b'build-1\n')
        self.assertEqual(git(self.repo, 'show', BRANCH + ':' + plan_index), final[plan_index])
        retry = commit_archive(self.repo, BRANCH, final, 'Final archive', **conditions)
        self.assertEqual(retry, {**result, 'changed': False})
        for stale in (self.base, first['commit']):
            with self.assertRaisesRegex(ArchiveGitError, 'pinned'):
                commit_archive(self.repo, BRANCH, final, 'Final archive', expected_head=stale)
        self.assertEqual(oid(self.repo, BRANCH), result['commit'])

    def test_noop_on_existing_branch_and_creation_without_a_new_commit(self):
        first = self.create({})
        self.assertEqual(first, {'branch': BRANCH, 'commit': self.base, 'changed': True})
        self.assertEqual(self.create({}), {**first, 'changed': False})
        self.assertEqual(commit_archive(self.repo, BRANCH, {}, 'Archive'), {**first, 'changed': False})
        git(self.repo, 'symbolic-ref', 'refs/heads/alias', 'refs/heads/main')
        with self.assertRaisesRegex(ArchiveGitError, 'symbolic'):
            commit_archive(self.repo, 'alias', {PLAN: b'x'}, 'Archive')
        git(self.repo, 'symbolic-ref', 'refs/heads/dangling', 'refs/heads/missing')
        with self.assertRaisesRegex(ArchiveGitError, 'symbolic'):
            commit_archive(self.repo, 'dangling', {PLAN: b'x'}, 'Archive', create_from=self.base)
        with self.assertRaisesRegex(ArchiveGitError, 'does not exist'):
            commit_archive(self.repo, 'absent', {PLAN: b'x'}, 'Archive', expected_head=self.base)
        with self.assertRaisesRegex(ArchiveGitError, 'full Git commit'):
            commit_archive(self.repo, BRANCH, {PLAN: b'x'}, 'Archive', expected_head='HEAD')
        with self.assertRaisesRegex(ArchiveGitError, 'same commit'):
            commit_archive(self.repo, BRANCH, {}, 'Archive', expected_head='1' * 40, create_from=self.base)

    def test_shared_branches_and_explicit_base_are_protected(self):
        git(self.repo, 'config', 'init.defaultBranch', 'configured-base')
        git(self.repo, 'update-ref', 'refs/remotes/upstream/shipping/base', self.base)
        git(self.repo, 'symbolic-ref', 'refs/remotes/upstream/HEAD', 'refs/remotes/upstream/shipping/base')
        for name in ('main', 'master', 'trunk', 'develop', 'release/1.0', 'configured-base',
                     'shipping/base', 'customer-base'):
            with self.subTest(name=name), self.assertRaisesRegex(ArchiveGitError, 'protected'):
                commit_archive(self.repo, name, {PLAN: b'x'}, 'Archive', create_from=self.base,
                               protected_branches=('customer-base',))
        self.assertEqual(git(self.repo, 'for-each-ref', '--format=%(refname)', 'refs/heads'), b'refs/heads/main\n')

    def test_conflicts_paths_modes_and_expected_bytes_are_checked_before_publish(self):
        plans = self.repo / 'plans'
        (plans / 'folder').mkdir(parents=True)
        (plans / 'owned.md').write_bytes(b'user document')
        (plans / 'folder' / 'child').write_bytes(b'child')
        (plans / 'exec').write_bytes(b'executable')
        (plans / 'exec').chmod(0o755)
        (plans / 'link').symlink_to('../src')
        git(self.repo, 'add', 'plans')
        git(self.repo, 'commit', '-qm', 'user plans')
        git(self.repo, 'branch', BRANCH)
        before = oid(self.repo, BRANCH)
        state = local_state(self.repo)
        bad = ('src', '../src', '/plans/file', 'plans/../src', 'plans/./file', 'plans//file',
               'plans/.GiT/config', 'plans/a\\b', 'plans/a\x00b', INDEX, 'plans/owned.md',
               'plans/folder', 'plans/exec', 'plans/link', 'plans/link/file', 'plans/owned.md/file')
        for path in bad:
            with self.subTest(path=path), self.assertRaises(ArchiveGitError):
                commit_archive(self.repo, BRANCH, {PLAN: b'ok', path: b'wrong'}, 'Archive')
        for files, expected in (({'plans/x': b'x', 'plans/x/y': b'y'}, {}),
                                ({'plans/owned.md': b'new'}, {'plans/owned.md': b'stale'}),
                                ({'plans/missing': b'new'}, {'plans/missing': b'deleted'})):
            with self.subTest(files=files), self.assertRaises(ArchiveGitError):
                commit_archive(self.repo, BRANCH, files, 'Archive', expected=expected)
        self.assertEqual(oid(self.repo, BRANCH), before)
        self.assertEqual(local_state(self.repo), state)
        self.assertEqual((plans / 'owned.md').read_bytes(), b'user document')
        ok = commit_archive(self.repo, BRANCH, {'plans/owned.md': b'user document'}, 'Archive')
        self.assertFalse(ok['changed'])

    def test_occupied_stale_checkout_fails_without_touching_index_or_files(self):
        worker = self.root / 'feature checkout'
        git(self.repo, 'worktree', 'add', '-qb', BRANCH, str(worker))
        (worker / 'src').write_bytes(b'local staged')
        git(worker, 'add', 'src')
        (worker / 'src').write_bytes(b'local unstaged')
        (self.repo / 'src').write_bytes(b'different code')
        git(self.repo, 'commit', '-qam', 'external code')
        stale = oid(self.repo, 'main')
        git(self.repo, 'update-ref', 'refs/heads/' + BRANCH, stale, self.base)
        states = (local_state(self.repo), local_state(worker))
        with self.assertRaisesRegex(ArchiveGitError, 'checked out'):
            commit_archive(self.repo, BRANCH, {PLAN: b'data'}, 'Archive', expected_head=stale)
        self.assertEqual(oid(self.repo, BRANCH), stale)
        self.assertEqual((local_state(self.repo), local_state(worker)), states)
        self.assertEqual((worker / 'src').read_bytes(), b'local unstaged')
        self.assertFalse((worker / PLAN).exists())

    def test_worktree_claimed_during_projection_aborts_prepared_ref(self):
        git(self.repo, 'branch', BRANCH)
        other = self.root / 'checkout'

        def claim(old):
            git(self.repo, 'worktree', 'add', '-q', str(other), BRANCH)
            return b'new index'

        with self.assertRaisesRegex(ArchiveGitError, 'checked out'):
            commit_archive(self.repo, BRANCH, {PLAN: b'archive'}, 'Archive', update_index=claim)
        self.assertEqual(oid(self.repo, BRANCH), self.base)
        self.assertFalse((other / 'plans').exists())
        self.assertEqual(git(other, 'status', '--porcelain'), b'')
        git(other, 'switch', '-q', '--detach')
        self.assertTrue(commit_archive(self.repo, BRANCH, {PLAN: b'archive'}, 'Archive')['changed'])
        self.assertEqual(oid(other, 'HEAD'), self.base)

    def test_detached_rebase_still_reserves_branch(self):
        worker = self.root / 'rebasing'
        git(self.repo, 'worktree', 'add', '-qb', BRANCH, str(worker))
        (worker / 'src').write_bytes(b'feature\n')
        git(worker, 'commit', '-qam', 'feature change')
        before = oid(worker, 'HEAD')
        (self.repo / 'src').write_bytes(b'main\n')
        git(self.repo, 'commit', '-qam', 'main change')
        rebase = subprocess.run(['git', '-C', str(worker), 'rebase', 'main'], capture_output=True)
        self.assertNotEqual(rebase.returncode, 0)
        self.assertEqual(git(worker, 'rev-parse', '--abbrev-ref', 'HEAD'), b'HEAD\n')
        state = local_state(worker)
        with self.assertRaisesRegex(ArchiveGitError, 'reserved'):
            commit_archive(self.repo, BRANCH, {PLAN: b'archive'}, 'Archive')
        self.assertEqual(oid(self.repo, BRANCH), before)
        self.assertEqual(local_state(worker), state)

    def test_concurrent_ref_and_markdown_index_updates_merge_against_winning_tip(self):
        git(self.repo, 'branch', BRANCH)
        barrier = threading.Barrier(2)
        reads = {key: [] for key in ('one', 'two')}

        def archive(key):
            def merge(current):
                reads[key].append(current)
                if len(reads[key]) == 1:
                    barrier.wait(timeout=10)
                return (current or b'') + key.encode() + b'\n'

            return commit_archive(self.repo, BRANCH, {f'plans/{key}/plan': key.encode()}, key, update_index=merge)

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(archive, reads))
        self.assertTrue(all(r['changed'] for r in results))
        self.assertEqual(sorted(map(len, reads.values())), [1, 2])
        self.assertEqual(set(git(self.repo, 'show', BRANCH + ':' + INDEX).splitlines()), {b'one', b'two'})
        self.assertEqual(git(self.repo, 'rev-list', '--count', f'{self.base}..{BRANCH}'), b'2\n')
        for key in reads:
            self.assertEqual(git(self.repo, 'show', f'{BRANCH}:plans/{key}/plan'), key.encode())

    def test_overlapping_creations_replay_only_one_pinned_planning_commit(self):
        barrier = threading.Barrier(2)

        def plan(worker):
            first_read = True

            def merge(current):
                nonlocal first_read
                if first_read:
                    first_read = False
                    barrier.wait(timeout=10)
                self.assertIsNone(current)
                return b'planning catalog'

            return self.create({PLAN: b'approved plan'}, update_index=merge)

        with ThreadPoolExecutor(max_workers=2) as workers:
            left, right = workers.map(plan, range(2))
        self.assertEqual(left['commit'], right['commit'])
        self.assertEqual({left['changed'], right['changed']}, {True, False})
        self.assertEqual(oid(self.repo, BRANCH + '^'), self.base)

    def test_concurrent_real_index_writer_and_its_lock_are_preserved(self):
        path = self.repo / 'src'
        lock = self.repo / '.git' / 'index.lock'
        real_index = self.repo / '.git' / 'index'
        staged = []

        def stage(current):
            path.write_bytes(b'concurrent staged source')
            git(self.repo, 'add', 'src')
            staged.append(real_index.read_bytes())
            lock.write_bytes(b'lock owned by another writer')
            path.write_bytes(b'concurrent unstaged source')
            return b'archive entry'

        result = self.create({PLAN: b'plan'}, update_index=stage)
        self.assertEqual(lock.read_bytes(), b'lock owned by another writer')
        self.assertEqual(real_index.read_bytes(), staged[0])
        self.assertEqual(git(self.repo, 'show', ':src'), b'concurrent staged source')
        self.assertEqual(path.read_bytes(), b'concurrent unstaged source')
        self.assertEqual(git(self.repo, 'show', result['commit'] + ':src'), b'base code\n')

    def test_rejected_reference_transaction_leaves_no_partial_ref_or_index(self):
        hook = self.repo / '.git' / 'hooks' / 'reference-transaction'
        hook.write_text('#!/bin/sh\nif test "$1" = prepared; then\n'
                        '  dd if=/dev/zero bs=65536 count=2 2>/dev/null | tr "\\000" x >&2\n'
                        '  exit 1\nfi\n')
        hook.chmod(0o755)
        state = local_state(self.repo)
        with self.assertRaisesRegex(ArchiveGitError, 'hook'):
            self.create({PLAN: b'plan'})
        self.assertEqual(git(self.repo, 'for-each-ref', '--format=%(refname)', 'refs/heads'), b'refs/heads/main\n')
        self.assertEqual(local_state(self.repo), state)
        hook.unlink()
        self.assertTrue(self.create({PLAN: b'plan'})['changed'])

    def test_bare_repository_custom_head_is_protected(self):
        bare = self.root / 'repository.git'
        git(self.repo, 'clone', '--quiet', '--bare', str(self.repo), str(bare))
        git(bare, 'branch', 'shipping/base')
        git(bare, 'symbolic-ref', 'HEAD', 'refs/heads/shipping/base')
        with self.assertRaisesRegex(ArchiveGitError, 'default branch'):
            commit_archive(bare, 'shipping/base', {PLAN: b'plan'}, 'Archive')
        result = commit_archive(bare, BRANCH, {PLAN: b'plan'}, 'Archive', create_from=self.base)
        self.assertEqual(oid(bare, 'HEAD'), self.base)
        self.assertEqual(git(bare, 'show', result['commit'] + ':' + PLAN), b'plan')

    def test_final_cas_rejects_concurrent_code_including_on_a_noop(self):
        git(self.repo, 'branch', BRANCH)
        (self.repo / 'src').write_bytes(b'new code')
        git(self.repo, 'commit', '-qam', 'reviewed implementation')
        reviewed = oid(self.repo, 'main')
        commit_archive(self.repo, BRANCH, {}, 'Seed index', update_index=lambda _: b'catalog\n')
        parent = oid(self.repo, BRANCH)
        code = git(self.repo, 'commit-tree', reviewed + '^{tree}', '-p', parent, '-m', 'unreviewed').strip().decode()

        def advance(current):
            if oid(self.repo, BRANCH) == parent:
                git(self.repo, 'update-ref', 'refs/heads/' + BRANCH, code, parent)
            return current

        with self.assertRaisesRegex(ArchiveGitError, 'pinned'):
            commit_archive(self.repo, BRANCH, {}, 'Final archive', expected_head=parent, update_index=advance)
        self.assertEqual(oid(self.repo, BRANCH), code)
        self.assertEqual(git(self.repo, 'show', BRANCH + ':src'), b'new code')

    def test_preexisting_branch_with_unrelated_code_cannot_impersonate_a_replay(self):
        planning = self.create({PLAN: b'same archive'})
        (self.repo / 'src').write_bytes(b'other code')
        path = self.repo / PLAN
        path.parent.mkdir(parents=True)
        path.write_bytes(b'same archive')
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-qm', 'another direct child with the same archive')
        manual = oid(self.repo, 'HEAD')
        git(self.repo, 'update-ref', 'refs/heads/' + BRANCH, manual, planning['commit'])
        with self.assertRaisesRegex(ArchiveGitError, 'pinned'):
            self.create({PLAN: b'same archive'})
        self.assertEqual(oid(self.repo, BRANCH), manual)

    def test_callback_failure_or_exhausted_races_do_not_publish_archive(self):
        git(self.repo, 'branch', BRANCH)
        with self.assertRaisesRegex(ArchiveGitError, 'bytes'):
            commit_archive(self.repo, BRANCH, {PLAN: b'data'}, 'Archive', update_index=lambda _: None)
        self.assertEqual(oid(self.repo, BRANCH), self.base)
        winners = []

        def contend(current):
            old = oid(self.repo, BRANCH)
            new = git(self.repo, 'commit-tree', old + '^{tree}', '-p', old, '-m', 'contender').strip().decode()
            git(self.repo, 'update-ref', 'refs/heads/' + BRANCH, new, old)
            winners.append(new)
            return b'new index'

        with self.assertRaisesRegex(ArchiveGitError, '2 attempt'):
            commit_archive(self.repo, BRANCH, {PLAN: b'data'}, 'Archive', max_attempts=2, update_index=contend)
        self.assertEqual(len(winners), 2)
        self.assertEqual(oid(self.repo, BRANCH), winners[-1])
        self.assertEqual(git(self.repo, 'ls-tree', BRANCH, 'plans'), b'')

    def test_sha256_ref_creation_and_idempotency(self):
        repo = self.root / 'sha256'
        repo.mkdir()
        init = subprocess.run(['git', '-C', str(repo), 'init', '-qb', 'main', '--object-format=sha256'], capture_output=True)
        if init.returncode:
            self.skipTest('installed Git does not support a SHA-256 repository')
        git(repo, 'commit', '--allow-empty', '-qm', 'base')
        base = oid(repo, 'HEAD')
        result = commit_archive(repo, BRANCH, {PLAN: b'bytes'}, 'Archive', create_from=base)
        self.assertEqual(len(result['commit']), 64)
        self.assertEqual(oid(repo, BRANCH + '^'), base)
        again = commit_archive(repo, BRANCH, {PLAN: b'bytes'}, 'Archive', create_from=base)
        self.assertEqual(again, {**result, 'changed': False})


if __name__ == '__main__':
    unittest.main()
