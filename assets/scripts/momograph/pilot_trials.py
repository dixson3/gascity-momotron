"""Operator-side scoring of frozen, matched pilot trials. No rig or provider access."""

import hashlib
import json
import math
import re
from copy import deepcopy
from decimal import Decimal

from .pilot_profiles import ARMS, ROLES, WORKER_ROLE

SCHEMA = "momotron.pilot-score.v1"
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _object(value, name):
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{name} must be a nonempty object")
    return value


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{name} must be nonempty text without surrounding whitespace")
    return value


def _pattern(value, pattern, name):
    if not pattern.fullmatch(_text(value, name)):
        raise ValueError(f"invalid {name}")


def _integer(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _number(value, name):
    if type(value) not in (int, float) or value < 0 or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite nonnegative number")
    return value


def _labels(mapping, name):
    for key, label in _object(mapping, name).items():
        _text(key, f"{name} key")
        _text(label, f"{name}.{key}")
    return mapping


def _digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def protocol_fingerprint(manifest):
    """Digest of the preregistered series, the case identity and its fixed inputs."""
    return _digest({key: manifest[key] for key in ("case_id", "case", "protocol")})


def _validate_arm_models(protocol, arm):
    arms = _object(protocol.get("arm_models"), "arm_models")
    if set(arms) != set(ARMS) or _text(arm, "arm") not in arms:
        raise ValueError("the pilot requires strong-only, worker-only and mixed arms")
    for name, roles in arms.items():
        if set(_labels(roles, f"arm_models.{name}")) != set(ROLES):
            raise ValueError("all arms must declare the reviewed-build role map")
    strong = arms["strong-only"][WORKER_ROLE]
    worker = arms["worker-only"][WORKER_ROLE]
    if strong == worker or not all(re.fullmatch(r"[^/\s]+/[^\s]+", m) for m in (strong, worker)):
        raise ValueError("use distinct provider-qualified strong and worker models")
    for role in ROLES:
        actual = (arms["strong-only"][role], arms["worker-only"][role], arms["mixed"][role])
        if actual != (strong, worker, worker if role == WORKER_ROLE else strong):
            raise ValueError(f"incorrect planned arm assignment for {role}")
    aliases = protocol.get("response_model_aliases", {})
    if not isinstance(aliases, dict) or aliases.keys() - {strong, worker}:
        raise ValueError("response_model_aliases must be keyed by a planned model")
    used = {strong, worker}
    for names in aliases.values():
        if not isinstance(names, list):
            raise ValueError("list verified provider response aliases for each model")
        for name in names:
            if _text(name, "response alias") in used:
                raise ValueError("ambiguous provider response alias")
            used.add(name)
    required = protocol.get("required_roles")
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        raise ValueError("required_roles must list the roles needed for an accepted delivery")
    required_set = set(required)
    if not required_set <= set(ROLES) or len(required_set) != len(required):
        raise ValueError("unknown or duplicate required role")
    if WORKER_ROLE not in required_set or len(required_set) < 2:
        raise ValueError("required roles must include worker and non-worker assignments")


def _validate_protocol(manifest):
    protocol = _object(manifest.get("protocol"), "protocol")
    _text(protocol.get("pack_version"), "pack_version")
    _pattern(protocol.get("pack_commit"), OID, "pack_commit")
    controls = _object(protocol.get("controls"), "controls")
    for name in ("environment", "permissions", "effort_policy", "drain_policy", "limits"):
        _text(controls.get(name), f"controls.{name}")
    cases = protocol.get("case_ids")
    if not isinstance(cases, list) or not cases:
        raise ValueError("protocol.case_ids must list the planned cases")
    for case_id in cases:
        _text(case_id, "case_id")
    if len(set(cases)) != len(cases) or _text(manifest.get("case_id"), "case_id") not in cases:
        raise ValueError("invalid case roster or unplanned case_id")
    if _integer(manifest.get("replicate"), "replicate", 1) > _integer(protocol.get("replicates"), "replicates", 1):
        raise ValueError("replicate exceeds the planned replicate count")
    _validate_arm_models(protocol, manifest.get("arm"))
    case = _object(manifest.get("case"), "case")
    _pattern(case.get("baseline_revision"), OID, "baseline_revision")
    _pattern(case.get("request_sha256"), SHA256, "request_sha256")
    for group in ("checks", "criteria"):
        _labels(case.get(group), f"case.{group}")


def _validate_verdict(manifest, fingerprint):
    workflow_id = _text(manifest.get("workflow_id"), "workflow_id")
    verdict = _object(manifest.get("verdict"), "operator verdict")
    _text(verdict.get("operator"), "independent operator")
    _text(verdict.get("evidence"), "operator evidence reference")
    _pattern(verdict.get("evidence_sha256"), SHA256, "evidence_sha256")
    decision = verdict.get("decision")
    if decision not in ("accepted", "failed", "blocked"):
        raise ValueError("decision must be accepted, failed or blocked")
    if "result_revision" not in manifest:
        raise ValueError("result_revision must be recorded, including null when no result exists")
    result = manifest["result_revision"]
    if result is not None or decision == "accepted":
        _pattern(result, OID, "result_revision")
    identity = {"case_id": manifest["case_id"], "arm": manifest["arm"], "replicate": manifest["replicate"],
                "workflow_id": workflow_id, "baseline_revision": manifest["case"]["baseline_revision"],
                "result_revision": result, "protocol_sha256": fingerprint}
    for key, value in identity.items():
        if key not in verdict or type(verdict[key]) is not type(value) or verdict[key] != value:
            raise ValueError(f"operator verdict does not match {key}")
    for group in ("checks", "criteria"):
        results = _object(verdict.get(group), f"verdict.{group}")
        if results.keys() != manifest["case"][group].keys():
            raise ValueError(f"operator verdict must cover the declared {group}")
        for status in results.values():
            if status not in ("pass", "fail", "not_run") or (decision == "accepted" and status != "pass"):
                raise ValueError(f"invalid {group} result for {decision} verdict")
    if decision != "accepted":
        _text(verdict.get("reason"), "failure or blockage reason")
    regressions = verdict.get("regressions")
    if "regressions" not in verdict:
        raise ValueError("record regressions, or null if unassessed")
    if regressions is not None or decision == "accepted":
        _integer(regressions, "regressions")
    if decision == "accepted" and regressions:
        raise ValueError("an accepted result must have zero regressions")
    _number(manifest.get("elapsed_seconds"), "elapsed_seconds")
    _integer(manifest.get("human_interventions"), "human_interventions")


def _evaluate_usage(manifest, usage):
    _object(usage, "usage")
    if type(usage.get("complete")) is not bool or "cost_usd" not in usage:
        raise ValueError("usage requires complete (boolean) and cost_usd (number or null)")
    cost = usage["cost_usd"]
    if cost is not None:
        _number(cost, "cost_usd")
    if "workflow_id" in usage and usage["workflow_id"] != manifest["workflow_id"]:
        raise ValueError("usage is not bound to this workflow_id")
    sessions = manifest.get("sessions")
    if not isinstance(sessions, list):
        raise ValueError("sessions must list the operator's exclusive session bindings")
    expected_models = manifest["protocol"]["arm_models"][manifest["arm"]]
    bound = {}
    for binding in sessions:
        if not isinstance(binding, dict) or binding.keys() != {"session_id", "role"}:
            raise ValueError("each public session binding must contain only session_id and role")
        session = _text(binding.get("session_id"), "session_id")
        role = _text(binding.get("role"), "session role")
        if role not in expected_models or session in bound:
            raise ValueError("invalid role or duplicate session binding")
        bound[session] = role
    reasons = []
    if not usage["complete"]:
        reasons.append("incomplete_usage")
    observed = usage.get("sessions")
    if not isinstance(observed, list):
        raise ValueError("usage.sessions must list the collected sessions")
    seen = set()
    model_mismatch = False
    unobserved = not bound
    for item in observed:
        _object(item, "collected session")
        session = _text(item.get("session_id"), "collected session_id")
        if session not in bound or session in seen or item.get("role") != bound[session]:
            raise ValueError("collected session does not match a unique trial binding")
        seen.add(session)
        expected = expected_models[bound[session]]
        if item.get("expected_model") != expected:
            model_mismatch = True
        models = item.get("observed_models")
        if not isinstance(models, dict):
            raise ValueError("collected session requires observed_models counts")
        if not models or "unknown" in models:
            unobserved = True
        for model, count in models.items():
            _integer(count, "observed model count", 1)
            if model not in (expected, "unknown"):
                model_mismatch = True
        responses = item.get("response_models", {})
        if not isinstance(responses, dict):
            raise ValueError("collected session response_models must be a count map")
        aliases = manifest["protocol"].get("response_model_aliases", {}).get(expected, [])
        if responses.keys() - {expected, *aliases}:
            reasons.append("unverified_response_model")
    if set(bound) != seen:
        raise ValueError("usage omits a bound session")
    if model_mismatch:
        reasons.append("wrong_model")
    if unobserved:
        reasons.append("missing_model_evidence")
    required_roles = manifest["protocol"]["required_roles"]
    if manifest["verdict"]["decision"] == "accepted" and not set(required_roles).issubset(bound.values()):
        reasons.append("missing_required_roles")
    return sorted(set(reasons))


def score(manifest: dict, usage: dict) -> dict:
    """Bind an independent host assessment to one scheduled trial and its usage."""
    _object(manifest, "manifest")
    _validate_protocol(manifest)
    fingerprint = protocol_fingerprint(manifest)
    _validate_verdict(manifest, fingerprint)
    reasons = _evaluate_usage(manifest, usage)
    return {"schema": SCHEMA, "manifest": deepcopy(manifest), "usage": deepcopy(usage),
            "protocol_sha256": fingerprint, "model_comparable": not reasons, "issues": reasons}


def _arm_summary(rows):
    verdicts = [r["manifest"]["verdict"] for r in rows]
    accepted = sum(v["decision"] == "accepted" for v in verdicts)
    known_costs = [Decimal(str(r["usage"]["cost_usd"])) for r in rows
                   if r["usage"]["cost_usd"] is not None]
    total = sum(known_costs, Decimal(0)) if len(known_costs) == len(rows) else None
    return {
        "attempts": len(rows), "accepted": accepted,
        "failed": sum(v["decision"] == "failed" for v in verdicts),
        "blocked": sum(v["decision"] == "blocked" for v in verdicts),
        "accepted_rate": accepted / len(rows),
        "total_cost_usd": float(total) if total is not None else None,
        "cost_per_accepted_case_usd": float(total / accepted) if total is not None and accepted else None,
        "unknown_cost_attempts": len(rows) - len(known_costs),
        "elapsed_seconds": sum(r["manifest"]["elapsed_seconds"] for r in rows),
        "human_interventions": sum(r["manifest"]["human_interventions"] for r in rows),
        "known_regressions": sum(v["regressions"] for v in verdicts if v["regressions"] is not None),
        "unassessed_regression_attempts": sum(v["regressions"] is None for v in verdicts),
        "model_comparable": all(r["model_comparable"] for r in rows),
    }


def compare(receipts: list[dict]) -> dict:
    """Summarize every scheduled cell. Ambiguous provenance or unmatched settings fail closed."""
    if not isinstance(receipts, list) or not receipts:
        raise ValueError("provide the scored receipts for one complete series")
    trials, cases, workflows, sessions = {}, {}, set(), set()
    protocol = None
    for supplied in receipts:
        if not isinstance(supplied, dict) or supplied.get("schema") != SCHEMA:
            raise ValueError("expected a scored pilot trial receipt")
        row = score(_object(supplied.get("manifest"), "manifest"), _object(supplied.get("usage"), "usage"))
        if row != supplied:
            raise ValueError("receipt differs from its recomputed score")
        m = row["manifest"]
        if protocol is None:
            protocol = m["protocol"]
        elif _digest(m["protocol"]) != _digest(protocol):
            raise ValueError("receipts have mismatched trial protocols")
        case_id = m["case_id"]
        if cases.setdefault(case_id, row["protocol_sha256"]) != row["protocol_sha256"]:
            raise ValueError(f"mismatched settings for case {case_id}")
        key = (case_id, m["replicate"], m["arm"])
        if key in trials or m["workflow_id"] in workflows:
            raise ValueError("duplicate trial cell or workflow root")
        workflows.add(m["workflow_id"])
        ids = {s["session_id"] for s in m["sessions"]}
        if not sessions.isdisjoint(ids):
            raise ValueError("session bound to multiple trials")
        sessions.update(ids)
        trials[key] = row
    assert protocol is not None  # receipts is nonempty
    arms = protocol["arm_models"]
    expected_count = len(protocol["case_ids"]) * protocol["replicates"] * len(arms)
    if len(trials) != expected_count:
        raise ValueError(f"incomplete matched panel: {len(trials)} of {expected_count} planned trial cells")
    summaries = {arm: _arm_summary([row for key, row in trials.items() if key[2] == arm]) for arm in arms}
    details = []
    for (case_id, replicate, arm), row in sorted(trials.items()):
        m, verdict = row["manifest"], row["manifest"]["verdict"]
        details.append({"case_id": case_id, "replicate": replicate, "arm": arm, "workflow_id": m["workflow_id"],
                        "decision": verdict["decision"], "reason": verdict.get("reason"),
                        "cost_usd": row["usage"]["cost_usd"],
                        "elapsed_seconds": m["elapsed_seconds"], "human_interventions": m["human_interventions"],
                        "regressions": verdict["regressions"], "issues": row["issues"]})
    comparable = all(summary["model_comparable"] for summary in summaries.values())
    spend_comparable = comparable and all(s["total_cost_usd"] is not None for s in summaries.values())
    return {"protocol": deepcopy(protocol), "case_fingerprints": cases, "case_count": len(cases),
            "model_comparable": comparable, "spend_comparable": spend_comparable,
            "cost_per_accept_comparable": spend_comparable and all(s["accepted"] for s in summaries.values()),
            "arms": summaries, "trials": details}
