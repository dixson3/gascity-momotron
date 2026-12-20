"""Run with uv run --with PyYAML python -m unittest discover -s tests."""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets" / "scripts"))
artifacts = import_module("momograph.artifacts")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class Run:
    def __init__(self, root):
        self.root = root
        self.draft = root / "draft.md"
        self.req = root / "requirements.md"
        self.plan = root / "plan.md"
        self.report = root / "report.json"
        self.rig = "demo"
        self.workflow = "demo-workflow"
        self.canonical = [{"id": "REQ-001", "status": "covered"}]
        self.requirements({"trace": {"coverage": self.canonical}})
        self.plan.write_bytes(b"# Plan\r\n\r\nImplement the requirement.\r\n")
        self.bead = {"key": "api", "title": "Support the new operation", "description": "Implement REQ-001.",
                     "dependencies": [], "acceptance_criteria": ["Correct response"],
                     "verification": ["uv run pytest"], "requirements": ["REQ-001"]}
        self.convoy = {"key": "build", "title": "Deliver the operation", "description": "Implementation tasks",
                       "beads": [self.bead]}
        self.payload = {"target_rig": self.rig, "convoys": [self.convoy]}
        self.graph()

    def requirements(self, meta):
        self.req.write_text("---\n" + yaml.safe_dump(meta, sort_keys=False) + "---\n# Requirements\n")

    def graph(self, title="Candidate"):
        self.draft.write_text(f"# {title}\n\n## Bead Creation Payload\n\n```yaml\n"
                              + yaml.safe_dump(self.payload, sort_keys=False) + "```\n")

    def freeze(self):
        return artifacts.freeze(self.root, self.draft, self.req, self.plan, self.rig, self.workflow)

    def review(self, snapshot, lane, verdict="accept", findings=None):
        return {**{k: snapshot[k] for k in ("digest", "requirements_digest", "plan_digest")},
                "lane": lane, "verdict": verdict, "findings": [] if findings is None else findings}

    def submit(self, snapshot, lane, report=None):
        body = self.review(snapshot, lane) if report is None else report
        self.report.write_text(json.dumps(body))
        return artifacts.submit(self.root, snapshot["digest"], lane, self.report)

    def approved(self, snapshot):
        return artifacts.approved(self.root, snapshot["digest"], self.req, self.plan, self.rig, self.workflow)

    def accept_both(self, snapshot):
        for lane in ("implementation", "test-risk"):
            self.submit(snapshot, lane)
        return self.approved(snapshot)


class ArtifactTests(unittest.TestCase):
    def new_run(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Run(Path(directory.name))

    def test_pilot_predictions_cover_exact_tasks_and_model_before_freeze(self):
        run = self.new_run()
        model = 'magpie/codex/gpt-6.2-sol'
        original = run.draft.read_text()
        row = {'outcome': 'unassisted', 'reason': 'Regression is pinned.'}
        params = (run.root, run.draft, run.req, run.plan, run.rig, run.workflow)
        for candidate, tasks in [(model, {}), (model, {'api': row, 'extra': row}), ('other/model', {'api': row}),
                                 (model, {'api': {**row, 'outcome': 'pass'}}), (model, {'api': {**row, 'reason': ''}})]:
            section = '## Worker Predictions\n```yaml\n' + yaml.safe_dump({'candidate': candidate, 'tasks': tasks}) + '```\n'
            run.draft.write_text(original + section)
            with self.subTest(section=section), self.assertRaises(ValueError):
                artifacts.freeze(*params, candidate=model)
            self.assertIsNone(artifacts.latest(run.root))
        run.draft.write_text(original)
        existing = run.freeze()
        with self.assertRaisesRegex(ValueError, 'Worker Predictions'):
            artifacts.freeze(*params, candidate=model)
        self.assertEqual(artifacts.latest(run.root), existing)

    def test_frozen_bytes_and_verified_materialization_snapshot(self):
        run = self.new_run()
        self.assertIsNone(artifacts.latest(run.root))
        with self.assertRaises(ValueError):
            artifacts.approved(run.root, "a" * 64, run.req, run.plan, run.rig, run.workflow)
        run.draft.write_bytes(run.draft.read_bytes().replace(b"\n", b"\r\n"))
        draft = run.draft.read_bytes()
        first = run.freeze()
        self.assertEqual(first, artifacts.latest(run.root))
        self.assertEqual(first, run.freeze())
        convoy = {"key": "build", "title": "Deliver the operation", "description": "Implementation tasks"}
        self.assertEqual(first["convoy"], convoy)
        self.assertEqual(first["digest"], sha(draft))
        self.assertEqual(first["requirements_digest"], sha(run.req.read_bytes()))
        self.assertEqual(first["plan_digest"], sha(run.plan.read_bytes()))
        graph_path = Path(first["graph_path"])
        self.assertEqual(graph_path.read_bytes(), draft)
        self.assertEqual(graph_path.stat().st_mode & 0o222, 0)
        self.assertEqual((graph_path.parent / "requirements.md").read_bytes(), run.req.read_bytes())
        self.assertEqual((graph_path.parent / "plan.md").read_bytes(), run.plan.read_bytes())
        with self.assertRaisesRegex(ValueError, "implementation"):
            run.approved(first)
        impl = run.submit(first, "implementation")
        self.assertEqual(impl, run.submit(first, "implementation"))
        self.assertEqual(impl["report_digest"], sha(run.report.read_bytes()))
        with self.assertRaisesRegex(ValueError, "test-risk"):
            run.approved(first)
        run.draft.write_bytes(b"Unreviewed edit")
        run.submit(first, "test-risk")
        accepted = run.approved(first)
        self.assertEqual(accepted, json.loads(json.dumps(artifacts.latest(run.root))))
        self.assertIs(accepted["approved"], True)
        self.assertEqual(accepted["convoy"], convoy)
        self.assertEqual(accepted["tasks"], [{**run.bead, "type": "task", "files": []}])
        self.assertEqual(accepted["coverage"], run.canonical)
        self.assertEqual(sorted(accepted["reviews"]), ["implementation", "test-risk"])
        self.assertTrue(all(Path(r["report_path"]).is_file() for r in accepted["reviews"].values()))
        accepted["tasks"][0]["requirements"].clear()
        self.assertEqual(run.approved(first)["tasks"][0]["requirements"], ["REQ-001"])

    def test_all_bindings_checked_against_approved_snapshot(self):
        for binding in ("requirements", "plan", "rig", "workflow"):
            with self.subTest(binding=binding):
                run = self.new_run()
                current = run.freeze()
                run.accept_both(current)
                if binding in ("plan", "requirements"):
                    path = run.req if binding == "requirements" else run.plan
                    path.write_bytes(path.read_bytes() + b"\n")
                else:
                    setattr(run, binding, "different")
                with self.assertRaises(ValueError):
                    run.approved(current)
                with self.assertRaises(ValueError):
                    run.freeze()

    def test_latest_revision_required_and_earlier_digest_cannot_be_replayed(self):
        run = self.new_run()
        v1 = run.freeze()
        run.accept_both(v1)
        run.graph("Candidate 2")
        v2 = run.freeze()
        self.assertEqual(v2["revision"], 2)
        self.assertEqual(v2["reviews"], {})
        with self.assertRaisesRegex(ValueError, "latest"):
            run.approved(v1)
        with self.assertRaisesRegex(ValueError, "latest"):
            run.submit(v1, "implementation")
        with self.assertRaisesRegex(ValueError, "binding"):
            run.submit(v2, "implementation", run.review(v1, "implementation"))
        with self.assertRaisesRegex(ValueError, "accept"):
            run.approved(v2)
        run.graph()
        with self.assertRaisesRegex(ValueError, "already used"):
            run.freeze()
        self.assertEqual(run.accept_both(v2)["digest"], v2["digest"])

    def test_malformed_or_misbound_review_is_never_sealed(self):
        run = self.new_run()
        v = run.freeze()
        cases = [("digest", "b" * 64), ("requirements_digest", "0" * 64), ("plan_digest", "1" * 64),
                 ("lane", "test-risk"), ("verdict", "approved"), ("findings", {}), ("findings", None),
                 ("findings", [{"id": "F", "message": "no severity"}]), ("summary", "  "), ("blockers", ["open"])]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                report = run.review(v, "implementation")
                report[field] = value
                with self.assertRaises(ValueError):
                    run.submit(v, "implementation", report)
                self.assertEqual(artifacts.latest(run.root)["reviews"], {})

    def test_single_assignment_and_lane_scoped_finding_dispositions(self):
        run = self.new_run()
        v1 = run.freeze()
        findings = [{"id": "F1", "severity": "blocker", "message": "Missing rollback test"}]
        with self.assertRaisesRegex(ValueError, "blocker"):
            run.submit(v1, "test-risk", run.review(v1, "test-risk", "accept", findings))
        with self.assertRaisesRegex(ValueError, "findings"):
            run.submit(v1, "test-risk", run.review(v1, "test-risk", "revise"))
        run.submit(v1, "test-risk", run.review(v1, "test-risk", "revise", findings))
        advice = [{"id": "F1", "severity": "advisory", "message": "Consider batching"}]
        run.submit(v1, "implementation", run.review(v1, "implementation", "accept", advice))
        with self.assertRaisesRegex(ValueError, "sealed"):
            run.submit(v1, "test-risk")
        with self.assertRaisesRegex(ValueError, "accept"):
            run.approved(v1)
        run.graph("Candidate 2")
        with self.assertRaisesRegex(ValueError, "dispositions"):
            run.freeze()
        dispositions = [
            {"lane": "implementation", "id": "F1", "disposition": "deferred", "rationale": "Benchmark next release"},
            {"lane": "test-risk", "id": "F1", "disposition": "deferred", "rationale": "Delay rollback test"},
        ]
        run.payload["dispositions"] = dispositions
        run.graph()
        with self.assertRaisesRegex(ValueError, "disposition"):
            run.freeze()
        dispositions[1].update(disposition="addressed", rationale="Added rollback verification")
        run.graph()
        v2 = run.freeze()
        self.assertEqual(v2["reviews"], {})
        self.assertEqual(run.accept_both(v2)["revision"], 2)

    def test_build_basic_noncovered_statuses_propagate_to_decomposition(self):
        for status in ("not_applicable", "deferred", "blocked", "out_of_scope", "superseded"):
            with self.subTest(status=status):
                run = self.new_run()
                noncovered = {"id": "REQ-002", "status": status, "rationale": "Recorded upstream"}
                extra = {"id": "REQ-003", "status": "covered"}
                run.requirements({"trace": {"coverage": [*run.canonical, noncovered, extra]}})
                override = {"status": status, "rationale": "Graph-specific decision"}
                run.payload["coverage"] = {"REQ-003": override}
                run.graph()
                expected = [*run.canonical, noncovered, {"id": "REQ-003", **override}]
                self.assertEqual(run.accept_both(run.freeze())["coverage"], expected)

    def test_invalid_canonical_requirements_and_coverage_fail_closed(self):
        invalid = [{"trace": {}}, {"trace": {"coverage": []}},
                   {"trace": {"coverage": [{"id": "REQ-001", "status": "approved"}]}},
                   {"trace": {"coverage": [{"id": "REQ-001", "status": "blocked", "rationale": " "}]}},
                   {"trace": {"coverage": [{"id": "REQ-001"}]}}, {"requirements": ["REQ-001", "REQ-001"]},
                   {"trace": {"coverage": [{"id": "REQ-001", "status": "deferred", "rationale": "Later"}]}},
                   {"requirements": ["REQ-001", "REQ-002"]}, {"requirements": ["REQ-002"]}]
        run = self.new_run()
        for meta in invalid:
            with self.subTest(meta=meta):
                run.requirements(meta)
                with self.assertRaises(ValueError):
                    run.freeze()
                self.assertIsNone(artifacts.latest(run.root))

    def test_simple_requirement_id_frontmatter(self):
        for meta in ({"requirement_ids": ["REQ-001"]}, {"requirements": [{"id": "REQ-001"}]}):
            with self.subTest(meta=meta):
                run = self.new_run()
                run.requirements(meta)
                self.assertEqual(run.freeze()["coverage"], run.canonical)

    def test_task_validation(self):
        cases = [("type", "docs"), ("key", "build"), ("key", "../api"), ("dependencies", ["api"]),
                 ("dependencies", ["missing"]), ("dependencies", "api"), ("requirements", []),
                 ("requirements", ["REQ-001", "REQ-001"]), ("verification", []), ("acceptance_criteria", [" "]),
                 ("files", ["../outside"]), ("files", ["/etc/passwd"])]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                run = self.new_run()
                run.bead[field] = value
                run.graph()
                with self.assertRaises(ValueError):
                    run.freeze()

    def test_valid_dependencies_preserve_author_order_and_cycles_fail(self):
        run = self.new_run()
        core = {**json.loads(json.dumps(run.bead)), "key": "core", "files": ["src/core.py"]}
        run.convoy["beads"].append(core)
        run.bead["dependencies"] = ["core"]
        run.graph()
        self.assertEqual([t["key"] for t in run.freeze()["tasks"]], ["api", "core"])
        core["dependencies"] = ["api"]
        run.graph()
        with self.assertRaisesRegex(ValueError, "cycle"):
            run.freeze()

    def test_ambiguous_markdown_and_yaml_rejected(self):
        run = self.new_run()
        raw = run.draft.read_text()
        malformed = [raw.replace("target_rig: demo", "target_rig: other\ntarget_rig: demo"),
                     raw.replace("target_rig: demo", "target_rig: &r demo\nworkflow: *r"),
                     raw.replace("target_rig: demo", "target_rig: !!str demo"), raw + raw,
                     "~~~markdown\n" + raw + "~~~\n", raw.rstrip()[:-3]]
        for change in malformed:
            with self.subTest(change=change):
                run.draft.write_text(change)
                with self.assertRaises(ValueError):
                    run.freeze()

    def test_approval_and_status_revalidate_all_sealed_evidence(self):
        for attack in ("graph", "manifest", "missing-report", "symlink", "hardlink", "truncate", "head"):
            with self.subTest(attack=attack):
                run = self.new_run()
                snapshot = run.freeze()
                run.accept_both(snapshot)
                graph = Path(snapshot["graph_path"])
                journal = graph.parent.parent
                report = journal / "00000003" / "report.yaml"
                if attack in ("graph", "manifest", "head"):
                    target = {"graph": graph, "manifest": graph.parent / "manifest.json", "head": journal / "HEAD"}[attack]
                    target.chmod(0o600)
                    target.write_bytes(target.read_bytes().replace(b"demo", b"evil") if attack == "manifest" else b"wrong")
                    target.chmod(0o400)
                elif attack == "missing-report":
                    report.unlink()
                elif attack == "symlink":
                    report.unlink()
                    report.symlink_to(run.report)
                elif attack == "hardlink":
                    os.link(report, run.root / "second-link")
                else:
                    report.parent.rename(run.root / "lost-event")
                with self.assertRaises(ValueError):
                    run.approved(snapshot)
                with self.assertRaises(ValueError):
                    artifacts.latest(run.root)

    def test_inputs_and_store_use_no_follow_regular_single_link_files(self):
        for attack in ("draft-link", "parent-link", "store-link", "fifo", "external-hardlink"):
            with self.subTest(attack=attack):
                run = self.new_run()
                if attack == "draft-link":
                    target = run.root / "target.md"
                    run.draft.rename(target)
                    run.draft.symlink_to(target)
                elif attack == "parent-link":
                    link = run.root / "alias"
                    link.symlink_to(run.root, target_is_directory=True)
                    run.draft = link / run.draft.name
                elif attack == "store-link":
                    (run.root / "task-graph").symlink_to(run.root, target_is_directory=True)
                elif attack == "fifo":
                    run.draft.unlink()
                    os.mkfifo(run.draft)
                else:
                    os.link(run.draft, run.root / "second-link")
                with self.assertRaises(ValueError):
                    run.freeze()

    def test_complete_event_recovered_after_checkpoint_failure(self):
        real = artifacts._head

        def interrupt(parent, seq, tip):
            if seq > 0:
                raise OSError("simulated interruption after rename")
            real(parent, seq, tip)

        for operation in ("freeze", "submit"):
            with self.subTest(operation=operation):
                run = self.new_run()
                v = run.freeze() if operation == "submit" else None
                with patch.object(artifacts, "_head", interrupt):
                    with self.assertRaisesRegex(ValueError, "simulated interruption"):
                        if v:
                            run.submit(v, "implementation")
                        else:
                            run.freeze()
                recovered = artifacts.latest(run.root)
                if v:
                    submitted = run.submit(v, "implementation")
                    self.assertEqual(submitted["report_digest"], recovered["reviews"]["implementation"]["report_digest"])
                else:
                    self.assertEqual(run.freeze(), recovered)
                    self.assertEqual(recovered["revision"], 1)
                head = Path(recovered["graph_path"]).parent.parent / "HEAD"
                self.assertEqual(json.loads(head.read_bytes())["sequence"], 2 if v else 1)

    def test_incomplete_stage_not_a_revision_and_retry_succeeds(self):
        run = self.new_run()
        actual = artifacts._write

        def interrupt(parent, name, data):
            if name == "manifest.json":
                raise OSError("incomplete stage")
            actual(parent, name, data)

        with patch.object(artifacts, "_write", interrupt):
            with self.assertRaisesRegex(ValueError, "incomplete stage"):
                run.freeze()
        self.assertIsNone(artifacts.latest(run.root))
        self.assertEqual(run.freeze()["revision"], 1)
