"""Offline, matched trial panels and real Pi ledger integration."""

import json
import sys
import tempfile
import unittest
from copy import deepcopy
from importlib import import_module
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets" / "scripts"))
pilot_profiles = import_module("momograph.pilot_profiles")
pilot_trials = import_module("momograph.pilot_trials")
pilot_usage = import_module("momograph.pilot_usage")


ARMS = ("strong-only", "worker-only", "mixed")
WORKER = "gc.implementation-worker"
PLANNER = "gc.design-author"
STRONG, CANDIDATE = "test/strong", "test/worker"


def fixture(arm="mixed", replicate=1, replicates=1, decision="accepted", cost: float | None = 1.5):
    assignments = {name: {role: CANDIDATE if name == "worker-only" or (name == "mixed" and role == WORKER)
                           else STRONG for role in pilot_profiles.ROLES} for name in ARMS}
    root = f"project-wf-{arm}-{replicate}"
    bindings = [{"role": role, "session_id": f"{root}-{role}"} for role in (PLANNER, WORKER)]
    m = {"arm": arm, "replicate": replicate, "case_id": "sort", "workflow_id": root,
         "protocol": {"pack_version": "v0.2.1", "pack_commit": "a" * 40,
                      "case_ids": ["sort"], "replicates": replicates, "arm_models": assignments,
                      "required_roles": [PLANNER, WORKER],
                      "controls": {"environment": "image-v2", "permissions": "local", "effort_policy": "fixed",
                                   "drain_policy": "separate", "limits": "30 minutes"}},
         "case": {"baseline_revision": "b" * 40, "request_sha256": "c" * 64,
                  "checks": {"suite": "make test"}, "criteria": {"order": "stable for equal keys"}},
         "result_revision": None if decision == "blocked" else ("d" * 40), "sessions": bindings,
         "elapsed_seconds": 130, "human_interventions": 1}
    status = {"accepted": "pass", "failed": "fail", "blocked": "not_run"}[decision]
    m["verdict"] = {"decision": decision, "reason": "host review", "evidence": "evidence.json",
                    "evidence_sha256": "a" * 64, "operator": "evaluator-1", "arm": arm, "replicate": replicate,
                    "case_id": "sort", "workflow_id": root, "baseline_revision": "b" * 40,
                    "result_revision": m["result_revision"], "protocol_sha256": pilot_trials.protocol_fingerprint(m),
                    "checks": {"suite": status}, "criteria": {"order": status},
                    "regressions": {"accepted": 0, "failed": 1, "blocked": None}[decision]}
    usage = {"complete": True, "cost_usd": cost, "sessions": []}
    for binding in bindings:
        model = assignments[arm][binding['role']]
        usage["sessions"].append({**binding, "expected_model": model, "observed_models": {model: 1}})
    return m, usage


def panel(**kwargs):
    return [pilot_trials.score(*fixture(arm, **kwargs)) for arm in ARMS]


class PilotTrialsTest(unittest.TestCase):
    def test_shuffled_panel_keeps_failures_and_zero_accept_arms(self):
        receipts = []
        for arm in ARMS:
            for rep in (1, 2):
                decision = "blocked" if arm == "mixed" else ("failed" if rep == 2 else "accepted")
                receipts.append(pilot_trials.score(*fixture(arm, rep, 2, decision, cost=rep + 0.1)))
        result = pilot_trials.compare(receipts[::-1])
        self.assertTrue(result["model_comparable"])
        self.assertTrue(result["spend_comparable"])
        self.assertFalse(result["cost_per_accept_comparable"])
        self.assertEqual(result["case_count"], 1)
        self.assertEqual(len(result["trials"]), 6)
        strong = result["arms"]["strong-only"]
        self.assertEqual((strong["accepted_rate"], strong["failed"], strong["cost_per_accepted_case_usd"]), (0.5, 1, 3.2))
        self.assertEqual((strong["human_interventions"], strong["known_regressions"], strong["elapsed_seconds"]), (2, 1, 260))
        mixed = result["arms"]["mixed"]
        self.assertEqual((mixed["accepted_rate"], mixed["blocked"], mixed["attempts"]), (0, 2, 2))
        self.assertIsNone(mixed["cost_per_accepted_case_usd"])
        self.assertEqual(mixed["unassessed_regression_attempts"], 2)
        self.assertEqual(mixed["total_cost_usd"], 3.2)

    def test_wrong_model_partial_data_and_unknown_cost(self):
        m, u = fixture("mixed", decision="failed", cost=4.25)
        u["complete"] = False
        u["sessions"][1]["observed_models"] = {STRONG: 1, CANDIDATE: 2}
        rows = panel()
        rows[-1] = pilot_trials.score(m, u)
        self.assertEqual(rows[-1]["issues"], ["incomplete_usage", "wrong_model"])
        result = pilot_trials.compare(rows)
        self.assertFalse(result["model_comparable"])
        self.assertEqual(result["arms"]["mixed"]["total_cost_usd"], 4.25)
        u["cost_usd"] = None
        rows[-1] = pilot_trials.score(m, u)
        mixed = pilot_trials.compare(rows)["arms"]["mixed"]
        self.assertIsNone(mixed["total_cost_usd"])
        self.assertIsNone(mixed["cost_per_accepted_case_usd"])
        self.assertEqual(mixed["unknown_cost_attempts"], 1)

    def test_zero_cost_and_missing_cost_in_accepted_arm(self):
        for cost, expected in [(None, None), (0, 0.0)]:
            rows = panel(cost=cost)
            result = pilot_trials.compare(rows)
            self.assertEqual(result["arms"]["mixed"]["cost_per_accepted_case_usd"], expected)
            self.assertEqual(result["spend_comparable"], cost == 0)

    def test_failed_cost_unknown_propagates_even_with_accept(self):
        rows = []
        for arm in ARMS:
            rows.append(pilot_trials.score(*fixture(arm, 1, 2, "accepted", 0.25)))
            rows.append(pilot_trials.score(*fixture(arm, 2, 2, "failed", None)))
        result = pilot_trials.compare(rows)
        self.assertEqual(result["arms"]["mixed"]["accepted"], 1)
        self.assertIsNone(result["arms"]["mixed"]["cost_per_accepted_case_usd"])
        self.assertFalse(result["spend_comparable"])

    def test_refuses_stale_or_unsubstantiated_independent_verdict(self):
        for field, wrong in [("workflow_id", "request-not-root"), ("arm", "worker-only"), ("replicate", True),
                             ("case_id", "extra"), ("baseline_revision", "c" * 40), ("result_revision", None),
                             ("protocol_sha256", "d" * 64), ("checks", {}), ("criteria", {"order": "not_run"}),
                             ("operator", ""), ("evidence_sha256", "short"), ("regressions", 1)]:
            with self.subTest(field=field):
                m, u = fixture()
                m["verdict"][field] = wrong
                with self.assertRaises(ValueError):
                    pilot_trials.score(m, u)
        m, u = fixture()
        m["result_revision"] = m["verdict"]["result_revision"] = None
        with self.assertRaisesRegex(ValueError, "result_revision"):
            pilot_trials.score(m, u)

    def test_rejects_unmatched_case_or_series_inputs_even_with_new_verdict(self):
        for where, field, changed in [("case", "baseline_revision", "d" * 64), ("case", "request_sha256", "b" * 64),
                                      ("case", "checks", {"suite": "true"}), ("case", "criteria", {"order": "different"}),
                                      ("protocol", "pack_version", "other"), ("protocol", "pack_commit", "e" * 40),
                                      ("controls", "effort_policy", "unlimited")]:
            with self.subTest(field=field):
                m, u = fixture()
                (m["protocol"]["controls"] if where == "controls" else m[where])[field] = changed
                m["verdict"]["protocol_sha256"] = pilot_trials.protocol_fingerprint(m)
                m["verdict"]["baseline_revision"] = m["case"]["baseline_revision"]
                with self.assertRaisesRegex(ValueError, "mismatch"):
                    pilot_trials.compare(panel()[:2] + [pilot_trials.score(m, u)])

    def test_enforces_intended_role_assignments(self):
        for name, role in [("mixed", WORKER), ("mixed", PLANNER), ("worker-only", PLANNER), ("strong-only", WORKER)]:
            m, u = fixture()
            assignments = m["protocol"]["arm_models"][name]
            assignments[role] = STRONG if assignments[role] == CANDIDATE else CANDIDATE
            with self.subTest(arm=name, role=role), self.assertRaises(ValueError):
                pilot_trials.score(m, u)
        m, u = fixture()
        u["sessions"][0]["expected_model"] = CANDIDATE
        self.assertIn("wrong_model", pilot_trials.score(m, u)["issues"])
        u["sessions"][0]["response_models"] = {"unlisted-1": 1}
        self.assertIn("unverified_response_model", pilot_trials.score(m, u)["issues"])

    def test_missing_role_and_blockage_before_any_session(self):
        m, u = fixture()
        m["sessions"].pop()
        u["sessions"].pop()
        self.assertIn("missing_required_roles", pilot_trials.score(m, u)["issues"])
        m, _ = fixture(decision="blocked")
        m["sessions"] = []
        self.assertIn("missing_model_evidence", pilot_trials.score(m, pilot_usage.summarize_sessions([]))["issues"])

    def test_refuses_unknown_duplicate_or_omitted_session(self):
        m, u = fixture()
        for sessions in ([], [u["sessions"][0]] * 2, [{**u["sessions"][0], "session_id": "foreign"}],
                         [{**u["sessions"][0], "role": WORKER}]):
            with self.subTest(sessions=sessions), self.assertRaises(ValueError):
                pilot_trials.score(m, {**u, "sessions": sessions})
        m["sessions"].append(deepcopy(m["sessions"][0]))
        with self.assertRaises(ValueError):
            pilot_trials.score(m, u)

    def test_refuses_duplicate_root_cell_shared_sessions_missing_cells_tampering(self):
        rows = panel()
        for bad in (rows[:2], rows + rows[:1], [], [{**rows[0], "model_comparable": False}] + rows[1:]):
            with self.assertRaises(ValueError):
                pilot_trials.compare(bad)
        m, u = fixture("mixed")
        m["workflow_id"] = m["verdict"]["workflow_id"] = rows[0]["manifest"]["workflow_id"]
        with self.assertRaisesRegex(ValueError, "workflow"):
            pilot_trials.compare(rows[:2] + [pilot_trials.score(m, u)])
        m, u = fixture("mixed")
        shared = rows[0]["manifest"]["sessions"][0]["session_id"]
        m["sessions"][0]["session_id"] = u["sessions"][0]["session_id"] = shared
        with self.assertRaisesRegex(ValueError, "multiple trials"):
            pilot_trials.compare(rows[:2] + [pilot_trials.score(m, u)])

    def test_refuses_invalid_numbers_and_mutable_labels(self):
        for field, invalid in [("elapsed_seconds", float("nan")), ("human_interventions", False), ("replicate", 0)]:
            m, u = fixture()
            m[field] = invalid
            with self.subTest(field=field), self.assertRaises(ValueError):
                pilot_trials.score(m, u)
        for invalid in [-1, True, float("inf"), "1.25"]:
            m, u = fixture()
            u["cost_usd"] = invalid
            with self.subTest(cost=invalid), self.assertRaises(ValueError):
                pilot_trials.score(m, u)
        m, u = fixture()
        m["case"]["baseline_revision"] = "main"
        with self.assertRaises(ValueError):
            pilot_trials.score(m, u)

    def test_real_collector_contract_keeps_failed_turn_spend(self):
        m, _ = fixture(decision="failed")
        paths = []
        with tempfile.TemporaryDirectory() as directory:
            for b in m["sessions"]:
                model = m["protocol"]["arm_models"][m["arm"]][b["role"]]
                provider, model_id = model.split("/", 1)
                buckets = dict.fromkeys(("input", "output", "cacheRead", "cacheWrite"), 0)
                rows = [{"type": "session", "id": b["session_id"]}, {"type": "message", "message": {
                    "role": "assistant", "provider": provider, "model": model_id, "stopReason": "error",
                    "usage": {**buckets, "cost": {**buckets, "input": 0.25, "total": 0.25}}}}]
                path = Path(directory) / b["session_id"]
                path.write_text("\n".join(json.dumps(r) for r in rows))
                paths.append({**b, "expected_model": model, "path": path})
            usage = pilot_usage.summarize_sessions(paths)
        receipt = pilot_trials.score(m, usage)
        self.assertIn("assistant_error", usage["flags"])
        self.assertEqual(receipt["issues"], [])
        self.assertEqual(pilot_trials.compare(panel()[:2] + [receipt])["arms"]["mixed"]["total_cost_usd"], 0.5)
