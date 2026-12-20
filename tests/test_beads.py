"""Regression tests against isolated, embedded city and rig Dolt stores."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from importlib import import_module
from typing import Any
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets" / "scripts"))
beads = import_module("momograph.beads")


class ResponseLost(Exception):
    pass


def _task(key, dependencies=(), **extra):
    return dict(key=key, title=f"Implement {key}", description="First line\n\nUnicode Ω and --rig=elsewhere",
                dependencies=list(dependencies), acceptance_criteria=["First criterion", "Second criterion"],
                verification=["uv run tests"], requirements=["REQ-1"], **extra)


@unittest.skipUnless(shutil.which("gc") and shutil.which("bd"), "requires Gas City and Beads CLIs")
class MaterializeTest(unittest.TestCase):
    def setUp(self):
        sandbox = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp", prefix="momograph-beads-test-")))
        self.city, self.rig = sandbox / "city", sandbox / "project"
        user_home = sandbox / "home"
        user_home.mkdir()
        # Never inherit live city, database, routing, credentials, or git configuration.
        env = {"HOME": str(user_home), "PATH": os.environ["PATH"], "USER": "beads-test", "TMPDIR": str(sandbox),
               "GC_HOME": str(user_home / ".gc"), "GC_DOLT": "skip", "GC_NO_API": "1",
               "GC_DISABLE_USAGE_METRICS": "1", "BD_DISABLE_METRICS": "1",
               "BD_DISABLE_EVENT_FLUSH": "1", "BEADS_BACKUP_ENABLED": "false",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.enterContext(patch.dict(os.environ, env, clear=True))
        for directory, prefix in [(self.city, "ct"), (self.rig, "pr")]:
            directory.mkdir()
            # An explicit BEADS_DIR initializes only the store, including outside git.
            self.run_cli(directory, "bd", "init", "-p", prefix, "--skip-hooks", "--skip-agents", "--non-interactive",
                         env={**env, "BEADS_DIR": str(directory / ".beads")}, as_json=False)
            self.run_cli(directory, "bd", "config", "set", "types.custom", "convoy", as_json=False)
        (self.city / ".gc").mkdir(exist_ok=True)
        (self.city / "city.toml").write_text(
            '[workspace]\nname = "sandbox"\nprefix = "ct"\n[beads]\nprovider = "bd"\n'
            '[[rigs]]\nname = "project"\nprefix = "pr"\n' + f'path = "{self.rig}"\n')
        self.tasks = [_task("docs", ["build"], type="docs"), _task("build", files=["src/build.py"])]
        self.options: dict[str, Any] = dict(city=self.city, rig="project", root_id="pr-workflow", digest="a" * 64,
                            tasks=self.tasks, state_dir=sandbox / "state")
        self.root = self.bd("create", "--id=pr-workflow", "--title=Source workflow", "--metadata={\"approved\":true}")

    def run_cli(self, cwd, *args, env=None, as_json=True) -> Any:
        result = subprocess.run([*args, *(["--json"] if as_json else [])], cwd=cwd, env=env,
                                capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        self.assertEqual(0, result.returncode, f"{args}: {result.stderr} {result.stdout}")
        if as_json:
            try:
                return json.loads(result.stdout)
            except json.JSONDecodeError as exc:
                self.fail(f"{args} returned invalid JSON: {exc}")

    def bd(self, *args):
        return self.run_cli(self.rig, "bd", *args)

    def gc(self, *args):
        return self.run_cli(self.city, "gc", "--city", str(self.city), *args)

    def materialize(self, **overrides):
        return beads.materialize(**{**self.options, **overrides})

    def all_rows(self):
        return self.bd("list", "--all", "--limit=0")

    def assert_held(self):
        rows = self.all_rows()
        protected = {row["id"] for row in rows if "momograph" in row.get("metadata", {})}
        self.assertTrue(protected)
        for ready in (self.bd("ready", "--limit=0"), self.gc("ready", "--limit=0")):
            self.assertFalse(protected & {r["id"] for r in ready}, ready)
        barrier, = [r for r in rows if r.get("metadata", {}).get("momograph", {}).get("role") == "barrier"]
        self.assertEqual("blocked", barrier["status"])
        return barrier["id"]

    def test_lost_replies_at_every_write_and_separate_city_store(self):
        reviewed = {"key": "implementation", "title": "Reviewed convoy title", "description": "Reviewed\n\nΩ details"}
        self.options["convoy_spec"] = reviewed
        city_convoy = self.run_cli(self.city, "bd", "create", "--type=convoy", "--title=Existing city convoy")["id"]
        real_bd = beads._Store.bd
        writes = []

        def lose_next_write(store, *args):
            reply = real_bd(store, *args)
            if args[0] in ("create", "close"):
                writes.append(args[0])
                # The CLI has committed, but its response never reaches materialize().
                raise ResponseLost
            return reply

        with patch.object(beads._Store, "bd", lose_next_write):
            for expected_count in (1, 2, 3, 4):
                with self.assertRaises(ResponseLost):
                    self.materialize()
                self.assertEqual(expected_count + 1, len(self.all_rows()))  # plus the source workflow
                barrier_id = self.assert_held()
            with self.assertRaises(ResponseLost):
                self.materialize()  # lost close response
            result = self.materialize()
        self.assertEqual(["create"] * 4 + ["close"], writes)
        self.assertEqual(result, self.materialize(state_dir=self.city.parent / "fresh-state"))
        self.assertEqual({"convoy_id", "beads"}, result.keys())
        convoy = result["convoy_id"]
        build, docs = result["beads"]["build"], result["beads"]["docs"]
        view = self.gc("convoy", "status", convoy)
        self.assertEqual(reviewed["title"], view["convoy"]["title"])
        self.assertEqual({build, docs}, {r["id"] for r in view["children"]})
        stored_convoy = self.bd("show", convoy)[0]
        self.assertEqual(reviewed["description"], stored_convoy["description"])
        self.assertEqual(reviewed["key"], stored_convoy["metadata"]["momograph"]["key"])
        self.assertEqual([city_convoy], [r["id"] for r in self.run_cli(self.city, "bd", "list", "--all")])
        self.assertEqual(self.root["metadata"], self.bd("show", self.root["id"])[0]["metadata"])
        rows = {r["id"]: r for r in self.bd("show", build, docs, barrier_id)}
        self.assertEqual("closed", rows[barrier_id]["status"])
        self.assertEqual(self.tasks[1]["description"], rows[build]["description"])
        self.assertEqual("- First criterion\n- Second criterion", rows[build]["acceptance_criteria"])
        self.assertIn("Files\n- src/build.py", rows[build]["notes"])
        self.assertEqual({**self.tasks[1], "type": "task"}, rows[build]["metadata"]["momograph"]["task"])
        for id_, blockers in [(build, {barrier_id}), (docs, {barrier_id, build})]:
            self.assertEqual(blockers, {r["id"] for r in self.bd("dep", "list", id_, "--type=blocks")})
        self.assertEqual({build}, {r["id"] for r in self.gc("ready", "--limit=0")} & {docs, build})
        self.bd("update", docs, "--set-metadata=gc.routed_to=worker")
        self.bd("close", build, "--reason=Done")
        self.assertEqual(result, self.materialize())
        self.assertIn(docs, {r["id"] for r in self.bd("ready", "--limit=0")})

    def test_failed_gc_membership_read_and_corrupt_persisted_graph_hold_release(self):
        real_gc = beads._Store.gc

        def wrong_membership(store, *args):
            value = real_gc(store, *args)
            if args[:2] == ("convoy", "status"):
                value["children"].pop()
            return value

        with patch.object(beads._Store, "gc", wrong_membership), self.assertRaisesRegex(ValueError, "membership"):
            self.materialize()
        barrier = self.assert_held()
        rows = self.all_rows()
        build, = [r["id"] for r in rows if r["title"] == "Implement build"]
        docs, = [r["id"] for r in rows if r["title"] == "Implement docs"]
        convoy, = [r["id"] for r in rows if r["issue_type"] == "convoy"]
        self.bd("dep", "add", convoy, "pr-workflow", "--type=tracks")
        with self.assertRaisesRegex(ValueError, "dependency mismatch"):
            self.materialize()
        self.bd("dep", "remove", convoy, "pr-workflow")
        self.bd("dep", "remove", docs, build)
        with self.assertRaisesRegex(ValueError, "dependency mismatch"):
            self.materialize()
        self.assert_held()
        self.bd("dep", "add", docs, build)
        self.bd("dep", "add", "pr-workflow", barrier)
        with self.assertRaisesRegex(ValueError, "unexpected dependent"):
            self.materialize()
        self.bd("dep", "remove", "pr-workflow", barrier)
        self.bd("update", build, "--description=Changed independently")
        with self.assertRaisesRegex(ValueError, "description mismatch"):
            self.materialize()
        self.assert_held()

    def test_interrupted_root_rejects_another_revision_and_changed_payload(self):
        real_create = beads._Store.create

        def stop_after_barrier(store, issue, **kwargs):
            real_create(store, issue, **kwargs)
            raise ResponseLost

        with patch.object(beads._Store, "create", stop_after_barrier), self.assertRaises(ResponseLost):
            self.materialize()
        state = self.city.parent / "different-lock-dir"
        revised = {"key": "k", "title": "Convoy", "description": "Reviewed"}
        for change in [{"digest": "b" * 64}, {"tasks": [_task("other")]}, {"convoy_spec": revised}]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "metadata mismatch"):
                self.materialize(state_dir=state, **change)
        self.assertEqual(2, len(self.all_rows()))
        self.assert_held()

    def test_unrelated_preexisting_bead_at_a_reserved_id_is_untouched(self):
        issues, _ = beads._issues(self.city, "project", "pr-workflow", self.options["digest"], self.tasks, "pr")
        for issue in (issues[-1], issues[0]):
            self.bd("create", "--id=" + issue.id, "--title=Unrelated", "--status=blocked")
            before = self.all_rows()
            with self.assertRaises(ValueError):
                self.materialize()
            self.assertEqual(before, self.all_rows())

    def test_parallel_retries_share_one_materialization(self):
        start = threading.Barrier(2)

        def run():
            start.wait(timeout=10)
            return self.materialize()

        with ThreadPoolExecutor(max_workers=2) as pool:
            left, right = [pool.submit(run) for _ in range(2)]
            self.assertEqual(left.result(timeout=60), right.result(timeout=60))
        self.assertEqual(5, len(self.all_rows()))
