"""Local Git integration tests; only the Gas City store boundary is substituted."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets" / "scripts"))
delivery = import_module("momograph.delivery")


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="momograph-delivery-")))
        self.repo = self.sandbox / "launcher"
        self.repo.mkdir()
        self.city = self.sandbox / "city"
        self.city.mkdir()
        self.graph = self.repo / "build" / "task-graph"
        self.graph.mkdir(parents=True)
        self.workflow, self.rig, self.convoy = "project-workflow", "project", "project-convoy"
        self.digest = "a" * 64
        self.branch = "feature/momotron-" + self.workflow
        self.rows = {}
        self.members = {}
        self.default_branch = "main"
        # Isolate all test Git subprocesses, including temporary clone/worktree setup.
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.sandbox), "LC_ALL": "C",
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@localhost",
                    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@localhost"}
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.init_repo()
        self.enterContext(patch.object(delivery.beads._Store, "gc", side_effect=self.convoy_status))

    def git(self, repo, *args):
        result = subprocess.run(["git", "-C", str(repo), *args], env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, f"git {args}: {result.stderr}")
        return result.stdout.rstrip("\n")

    def init_repo(self, fmt="sha1"):
        self.git(self.repo, "init", "--initial-branch=main", "--object-format=" + fmt)
        self.base = self.change(self.repo, "base.txt", "launcher base")
        planning_tree = self.checkout("planning", self.base)
        self.planning = self.change(planning_tree, "plans/index.md", "approved planning archive")
        self.git(self.repo, "branch", self.branch, self.planning)
        self.meta = {"gc.momotron.revision": self.digest, "gc.momotron.approved": self.digest,
                     "gc.momotron.materialized": self.digest, "gc.input_convoy_id": self.convoy,
                     "gc.build.implementation_convoy_id": self.convoy, "gc.momotron.archive_branch": self.branch,
                     "gc.momotron.planning_commit": self.planning}

    def checkout(self, name, base=None, *, branch=None):
        path = self.repo / "worktrees" / name
        args = ["-b", branch] if branch else ["--detach"]
        self.git(self.repo, "worktree", "add", *args, str(path), base or self.planning)
        return path

    def change(self, worktree, path, text):
        target = worktree / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text(text + "\n")
        self.git(worktree, "add", "--", path)
        self.git(worktree, "commit", "-m", text)
        return self.git(worktree, "rev-parse", "HEAD")

    def add_task(self, key, worktree, pin):
        bead = "project-" + key
        self.members[key] = bead
        self.rows[bead] = {"id": bead, "status": "closed", "metadata": {
            "momograph": {"city": str(self.city), "rig": self.rig, "root_id": self.workflow,
                          "digest": self.digest, "role": "task", "task": {"key": key}},
            "gc.outcome": "pass", "gc.momotron.result_commit": pin, "work_dir": str(worktree)}}
        self.receipt()
        return self.rows[bead]["metadata"]

    def receipt(self, **override):
        receipt = {"workflow": self.workflow, "rig": self.rig, "digest": self.digest,
                   "convoy_id": self.convoy, "beads": self.members, **override}
        raw = json.dumps(receipt).encode()
        (self.graph / "materialization.json").write_bytes(raw)
        self.meta["gc.momotron.receipt_digest"] = hashlib.sha256(raw).hexdigest()

    def convoy_status(self, *args):
        self.assertEqual(("convoy", "status", self.convoy), args)
        return {"ok": True, "convoy": {"id": self.convoy}, "children": [{"id": v} for v in self.members.values()]}

    def issue(self, bead_id):
        return self.rows[bead_id]

    def stamp(self, fields):
        self.meta.update(fields)

    def integrate(self):
        return delivery.integrate(self)

    def head(self):
        return self.git(self.repo, "rev-parse", "refs/heads/" + self.branch)

    def test_independent_worktrees_and_intermediate_commits_survive_without_checkout_changes(self):
        first = self.checkout("first", branch="worker/topic")
        a1 = self.change(first, "a", "first implementation")
        a2 = self.change(first, "a", "verified implementation")
        second = self.checkout("second")
        b = self.change(second, "b", "second implementation")
        self.add_task("b", second, b)
        self.add_task("a", first, a2)
        launcher_index = (self.repo / ".git/index").read_bytes()
        before_worktrees = self.git(self.repo, "worktree", "list", "--porcelain")
        # Detached worker results are addressable even without named worker branches.
        with patch.dict(os.environ, {"GIT_DIR": str(self.sandbox / "wrong")}, clear=False):
            result = self.integrate()
        self.assertEqual({"project-a": a2, "project-b": b}, result["source_commits"])
        head = self.head()
        self.assertEqual(head, result["head"])
        self.assertEqual(head, self.meta["gc.momotron.delivery_commit"])
        self.assertEqual([a2, b], self.git(self.repo, "show", "-s", "--format=%P", head).split())
        for oid in (self.planning, a1, a2, b):
            self.git(self.repo, "merge-base", "--is-ancestor", oid, head)
        self.assertEqual("verified implementation", self.git(self.repo, "show", head + ":a"))
        self.assertEqual("second implementation", self.git(self.repo, "show", head + ":b"))
        self.assertEqual("approved planning archive", self.git(self.repo, "show", head + ":plans/index.md"))
        self.assertEqual(before_worktrees, self.git(self.repo, "worktree", "list", "--porcelain"))
        self.assertEqual(launcher_index, (self.repo / ".git/index").read_bytes())
        self.assertFalse((self.repo / "a").exists())
        self.assertEqual(self.base, self.git(self.repo, "rev-parse", "main"))
        self.assertEqual(a2, self.git(self.repo, "rev-parse", "worker/topic"))
        self.assertEqual(result, self.integrate())
        self.assertEqual(result, delivery.verify_delivery(self))

    def test_shared_worktree_uses_each_closed_pin_and_ignores_later_unpinned_head(self):
        worktree = self.checkout("shared")
        first = self.change(worktree, "a", "task a")
        self.add_task("a", worktree, first)
        second = self.change(worktree, "b", "task b")
        self.add_task("b", worktree, second)
        later = self.change(worktree, "outside", "not included")
        result = self.integrate()
        self.assertEqual(second, result["head"])
        self.assertEqual({"project-a": first, "project-b": second}, result["source_commits"])
        self.assertEqual(later, self.git(worktree, "rev-parse", "HEAD"))

    def test_sha256_commit_pins_use_the_repository_object_format(self):
        self.repo = self.sandbox / "sha256"
        self.graph = self.repo / "build" / "task-graph"
        self.graph.mkdir(parents=True)
        self.init_repo(fmt="sha256")
        tree = self.checkout("a")
        sha = self.change(tree, "a", "task a")
        data = self.add_task("a", tree, sha)
        self.assertEqual(64, len(sha))
        with patch.dict(data, {"gc.momotron.result_commit": sha[:40]}), self.assertRaisesRegex(ValueError, "full Git commit"):
            self.integrate()
        self.assertEqual(sha, self.integrate()["head"])
        self.assertEqual(sha, delivery.verify_delivery(self)["branch_head"])

    def test_closed_pass_identity_and_full_commit_pins_are_required(self):
        tree = self.checkout("a")
        oid = self.change(tree, "a", "task a")
        data = self.add_task("a", tree, oid)
        row = self.rows["project-a"]
        self.git(tree, "tag", "-a", "v1", "-m", "annotated", oid)
        for pin in (None, "HEAD", oid[:12], oid.upper(), "f" * 40, oid + "^", self.git(tree, "rev-parse", "v1"),
                    self.git(tree, "rev-parse", "HEAD:a")):
            with self.subTest(pin=pin), patch.dict(data, {"gc.momotron.result_commit": pin}), self.assertRaises(ValueError):
                self.integrate()
        for target, changes in ((row, {"status": "open"}), (data, {"gc.outcome": "fail"}), (row, {"id": "other"}),
                                (data["momograph"], {"root_id": "other"}), (data["momograph"], {"role": "convoy"}),
                                (data["momograph"], {"digest": "b" * 64}), (data["momograph"], {"task": {"key": "z"}})):
            with self.subTest(changes=changes), patch.dict(target, changes), self.assertRaises(ValueError):
                self.integrate()
        with patch.dict(self.meta, {"gc.momotron.receipt_digest": "0" * 64}), self.assertRaisesRegex(ValueError, "receipt bytes"):
            self.integrate()
        for change in ({"workflow": "other"}, {"rig": "other"}, {"digest": "b" * 64}, {"convoy_id": "other"},
                       {"beads": {}}, {"beads": {"a": "project-a", "b": "project-a"}}, {"beads": {"b": "other"}}):
            self.receipt(**change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.integrate()
        self.assertEqual(self.planning, self.head())
        self.assertFalse((self.graph / "delivery.json").exists())

    def test_only_clean_separate_worktrees_of_this_repository_are_sources(self):
        tree = self.checkout("source")
        oid = self.change(tree, "a", "task a")
        data = self.add_task("a", tree, oid)
        foreign = self.sandbox / "clone"
        self.git(self.repo, "clone", "--local", str(self.repo), str(foreign))
        for raw in ("relative", str(self.repo), str(foreign), str(tree / ".git")):
            with self.subTest(raw=raw), patch.dict(data, {"work_dir": raw}), self.assertRaises((OSError, ValueError)):
                self.integrate()
        outsider = self.checkout("other")
        outsider_pin = self.change(outsider, "other", "other task")
        with patch.dict(data, {"gc.momotron.result_commit": outsider_pin}), self.assertRaisesRegex(ValueError, "worktree history"):
            self.integrate()
        (tree / "a").write_text("uncommitted\n")
        with self.assertRaisesRegex(ValueError, "dirty tracked"):
            self.integrate()
        self.git(tree, "add", "a")
        with self.assertRaisesRegex(ValueError, "dirty tracked"):
            self.integrate()
        self.assertEqual(self.planning, self.head())

    def test_refuses_preplanning_and_unrelated_histories_including_merge_parents(self):
        tree = self.checkout("bad", self.base)
        sibling = self.change(tree, "off-base", "diverged before planning")
        data = self.add_task("a", tree, sibling)
        with self.assertRaisesRegex(ValueError, "planning commit"):
            self.integrate()
        obj = self.git(tree, "rev-parse", "HEAD^{tree}")
        orphan = self.git(tree, "commit-tree", obj, "-m", "independent root")
        for extra in (orphan, sibling):
            merged = self.git(tree, "commit-tree", obj, "-p", self.planning, "-p", extra, "-m", "mixed history")
            self.git(tree, "reset", "--hard", merged)
            with patch.dict(data, {"gc.momotron.result_commit": merged}), self.assertRaisesRegex(ValueError, "unrelated|baseline"):
                self.integrate()
        self.assertEqual(self.planning, self.head())

    def test_merge_conflict_is_atomic_and_worktrees_stay_clean(self):
        for name in ("a", "b", "c"):
            tree = self.checkout(name)
            oid = self.change(tree, "file-" + ("conflict" if name != "b" else name), "task " + name)
            self.add_task(name, tree, oid)
        before = self.git(self.repo, "worktree", "list", "--porcelain")
        with self.assertRaisesRegex(ValueError, "merge conflict"):
            self.integrate()
        self.assertEqual(self.planning, self.head())
        self.assertEqual(before, self.git(self.repo, "worktree", "list", "--porcelain"))
        self.assertNotIn("gc.momotron.delivery_commit", self.meta)
        self.assertFalse((self.graph / "delivery.json").exists())

    def test_foreign_occupied_and_symbolic_feature_refs_are_left_alone(self):
        tree = self.checkout("a")
        oid = self.change(tree, "a", "task a")
        self.add_task("a", tree, oid)
        with patch.dict(self.meta, {"gc.momotron.archive_branch": "main"}), self.assertRaisesRegex(ValueError, "pack-owned"):
            self.integrate()
        self.git(self.repo, "worktree", "add", str(self.sandbox / "occupied"), self.branch)
        with self.assertRaisesRegex(ValueError, "checked out"):
            self.integrate()
        self.git(self.repo, "worktree", "remove", str(self.sandbox / "occupied"))
        self.git(self.repo, "symbolic-ref", "refs/heads/" + self.branch, "refs/heads/main")
        with self.assertRaisesRegex(ValueError, "symbolic"):
            self.integrate()
        self.assertEqual(self.base, self.git(self.repo, "rev-parse", "main"))

    def test_compare_and_swap_refuses_concurrent_ref_move_and_replays_saved_receipt(self):
        tree = self.checkout("a")
        self.add_task("a", tree, self.change(tree, "a", "task a"))
        original_save = delivery._save_receipt
        ref = "refs/heads/" + self.branch
        def change_after_read(path, result):
            original_save(path, result)
            self.git(self.repo, "update-ref", ref, self.base, self.planning)
        with patch.object(delivery, "_save_receipt", side_effect=change_after_read), self.assertRaisesRegex(ValueError, "lock ref|expected"):
            self.integrate()
        self.assertEqual(self.base, self.head())
        self.assertNotIn("gc.momotron.delivery_commit", self.meta)
        with self.assertRaisesRegex(ValueError, "unexpected feature branch"):
            self.integrate()
        self.git(self.repo, "update-ref", ref, self.planning, self.base)
        expected = (self.graph / "delivery.json").read_bytes()
        self.integrate()
        self.assertEqual(expected, (self.graph / "delivery.json").read_bytes())

    def test_branch_checkout_during_integration_aborts_the_prepared_ref_update(self):
        tree = self.checkout("a")
        self.add_task("a", tree, self.change(tree, "task", "implementation"))
        original_save = delivery._save_receipt
        occupied = self.sandbox / "occupied"

        def checkout_after_read(path, result):
            original_save(path, result)
            self.git(self.repo, "worktree", "add", str(occupied), self.branch)

        with patch.object(delivery, "_save_receipt", side_effect=checkout_after_read), self.assertRaisesRegex(ValueError, "checked out"):
            self.integrate()
        self.assertEqual(self.planning, self.head())
        self.assertEqual(self.planning, self.git(occupied, "rev-parse", "HEAD"))
        self.assertNotIn("gc.momotron.delivery_commit", self.meta)

    def test_lost_root_stamp_rebuilds_exact_merge_and_refuses_changed_initial_pins(self):
        tree = self.checkout("a")
        a = self.change(tree, "a", "task a")
        data = self.add_task("a", tree, a)
        other = self.checkout("b")
        self.add_task("b", other, self.change(other, "b", "task b"))
        with patch.object(self, "stamp", Mock(side_effect=RuntimeError("lost stamp"))), self.assertRaisesRegex(RuntimeError, "lost stamp"):
            self.integrate()
        previous = self.head()
        receipt = (self.graph / "delivery.json").read_bytes()
        updated = self.change(tree, "a", "new task pin")
        with patch.dict(data, {"gc.momotron.result_commit": updated}), self.assertRaises(ValueError):
            self.integrate()
        self.assertEqual(previous, self.head())
        self.git(self.repo, "worktree", "remove", str(tree))
        self.git(self.repo, "worktree", "remove", str(other))
        self.assertEqual(previous, self.integrate()["head"])
        self.assertEqual(receipt, (self.graph / "delivery.json").read_bytes())

    def test_review_repair_updates_task_pins_and_final_archive_retry_checks_exact_child(self):
        source = self.checkout("a")
        original = self.change(source, "a", "task a")
        data = self.add_task("a", source, original)
        initial = self.integrate()["head"]
        self.git(self.repo, "worktree", "remove", str(source))
        review = self.checkout("review", initial)
        repair = self.change(review, "a", "repair after review")
        data["gc.momotron.result_commit"] = repair
        with self.assertRaisesRegex(ValueError, "pinned task history"):
            delivery.verify_delivery(self)
        ref = "refs/heads/" + self.branch
        self.git(self.repo, "update-ref", ref, repair, initial)
        self.meta["gc.momotron.delivery_commit"] = repair
        self.assertEqual({"project-a": repair}, delivery.verify_delivery(self)["source_commits"])
        self.assertEqual(repair, delivery.verify_delivery(self)["head"])
        with patch.dict(self.rows["project-a"], {"status": "open"}), self.assertRaisesRegex(ValueError, "closed"):
            delivery.verify_delivery(self)
        archive = self.change(review, "plans/final.md", "final archive")
        self.git(self.repo, "update-ref", ref, archive, repair)
        with self.assertRaisesRegex(ValueError, "differs from recorded delivery"):
            delivery.verify_delivery(self)
        recovered = delivery.verify_delivery(self, final_commit=archive)
        self.assertEqual(repair, recovered["head"])
        self.assertEqual(archive, recovered["branch_head"])
        self.meta["gc.momotron.final_commit"] = archive
        self.assertEqual(recovered, delivery.verify_delivery(self))
        with self.assertRaisesRegex(ValueError, "differs from the workflow final"):
            delivery.verify_delivery(self, final_commit=repair)
        later = self.change(review, "plans/final.md", "unrecorded change")
        self.git(self.repo, "update-ref", ref, later, archive)
        with patch.dict(self.meta, {"gc.momotron.final_commit": later}), self.assertRaisesRegex(ValueError, "direct child"):
            delivery.verify_delivery(self)


if __name__ == "__main__":
    unittest.main()
