# Score matched pilot trials

A trial is one execution of a case in one arm and replicate. Use one fresh pilot city, rig checkout and Pi session inventory per trial. The operator owns the inputs, session bindings and assessment. `score` and `compare` run offline.

## Freeze the series before launch

1. Register the case IDs, number of replicates per case and all three arms. For each case, pin the project baseline to a full Git commit ID, hash the exact request bytes, and freeze the checks and acceptance criteria. Keep an operator copy of the check harness, its revision, fixtures and scoring rules outside the worker checkout. Record the baseline results so a later regression can be distinguished from an existing failure.
2. Give all arms identical environment, tool versions, dependency locks, permissions, effort policy (including auto-thinking), drain policy, limits, retry rules, evaluator and intervention policy. Save the readbacks or their digests under `protocol.controls`. The five required control names appear in the example. Put additional case-specific controls in `case` and series-wide controls in `protocol`. Every field in these objects contributes to the fingerprint. Define the timing interval, intervention counting rule and regression window before launch. Counterbalance run order and keep its schedule with the operator evidence.
3. Save each arm's `preflight` output. Populate `protocol.arm_models` from its `role_models` object, keeping role names exactly as reported. `strong-only` uses the strong model everywhere, `worker-only` uses the candidate everywhere, and `mixed` uses the candidate only on `gc.implementation-worker`. Use the same candidate when freezing predictions in every arm. Use full provider/model IDs. A different candidate, including a Qwen candidate, starts a new three-arm series. If a provider reports a different backend name, establish its identity before launch and list it under `protocol.response_model_aliases[provider/model]` and in the collector binding. An alias must be exclusive to one model.
4. Pin `pack_version` and `pack_commit` from the installed pack and lock. Declare the roles that a successfully delivered case must exercise in `required_roles`, including the implementation worker and the planning/review roles the case requires. Generate and retain the case fingerprint **before** dispatch. The `fingerprint` command needs just `case_id`, `case` and `protocol`. Store this receipt with the host evidence. Each arm and replicate of that case uses the same fingerprint.

```sh
gc momotron pilot fingerprint --manifest preregistered-case.json > case-fingerprint.json
```

## Capture an execution

1. Check the clean project revision with `git rev-parse --verify 'HEAD^{commit}'` and compare the check harness, fixtures and resolved profile with the frozen records. Start the host clock at dispatch. Record the actual **workflow root bead ID** from the workflow launch/lineage. Cross-check it against `task-graph/provenance.json` when available. Keep the launch receipt and root metadata export even for a run that stops before planning. The input request, an implementation bead, a convoy, an arm label and the replicate number each identify something different.
2. Track each Gas City session's role and Pi session ID against that root in a host-owned launch ledger. Include planning, operator, workers, reviews, retries, repairs, aborted work and publication when enabled. At termination reconcile the complete rig inventory, including closed sessions, with the ledger. Bind each **original** Pi file once. A resumed session stays with its original root and role. A reused, shared or inherited transcript cannot be apportioned between trials. Keep trial-exclusive raw files private. The manifest contains only the public `{session_id, role}` projection of the reconciled ledger. The scorer requires the collector's ID/role set to match it exactly.
3. Record each human intervention as it happens using the frozen definition. Stop the host clock on the registered endpoint, including time spent waiting, retrying or handling a blockage according to that definition. Record this duration as `elapsed_seconds`. Concurrent sessions overlap, so adding their durations does not measure trial elapsed time.
4. Resolve the reviewed result to a full Git commit ID in the host checkout. Record which root metadata entry selected the commit, verify it exists with `git rev-parse --verify "$RESULT^{commit}"`, and verify the baseline is its ancestor with `git merge-base --is-ancestor "$BASE" "$RESULT"`. For a failed or blocked attempt with no result, use JSON `null` in both result fields and retain the failure/root evidence. A request that never became a workflow has no root and cannot supply a scored workflow receipt. Keep that launch failure in the operator's series log.

## Assess on the host

Use an operator-controlled, clean detached checkout of the exact result. Run the frozen checks against it with the same fixture and runtime used for the baseline. Inspect the baseline-to-result diff and independently judge each acceptance criterion. An evaluator can use blinded trial codes and attach the arm after recording the decision. Workflow summaries, prediction rationales and model-authored review approvals do not establish the operator verdict.

Preserve command lines, harness revision, exit statuses, baseline/result check evidence, criterion observations, regression count, intervention log, timestamps, verified session lineage and failure explanation in a private immutable evidence file or indexed bundle. If using a bundle, hash its index and record the hashes of its members in the index. Have the independent evaluator record the workflow root, case/arm/replicate, frozen fingerprint, exact baseline and result in the verdict. Record a public artifact reference and the SHA-256 of the evidence bytes. The CLI verifies those bytes. The operator verifies their origin and contents.

Use `accepted` only when every named check and criterion passes, an exact result exists and regressions are zero. Use `failed` for a terminal unsuccessful outcome and `blocked` when a recorded external dependency or execution obstacle prevented completion. Give either a reason. Record every check and criterion as `pass`, `fail` or `not_run`, including on a blockage. Record `regressions: null` when the operator could not assess them.

For task prediction accuracy, read `worker-predictions.json` from the **planning commit**. Its `workflow`, `graph_digest`, `candidate` and `tasks` by frozen task key identify the prediction set. In a separate operator observations file, copy `workflow` and `graph_digest`, then provide one `tasks[key]` object for every frozen key with `initial_model`, `outcome` and a sanitized `evidence` reference. Trace each key through the decomposition's bead mapping, session ledger, actual worker model and host checks. Record `unassisted` for verified completion by the initial worker alone, `needs-help` for actual assistance, `needs-replanning` for an assignment that required changed scope or decomposition, and `unobserved` with an explanation where evidence is missing. A strong-only execution does not measure a candidate worker's unassisted ability. The assessment counts a match only when the observed initial model equals the predicted candidate and an outcome was observed. Keep this task-level report alongside the independent case verdict.

```sh
gc momotron pilot assess --predictions worker-predictions.json --observations task-observations.json > task-assessment.json
```

## Sanitized manifest example

This complete offline example emits a mixed-arm manifest for an export-order case blocked during planning. Its IDs, revisions, hashes and evidence label are illustrative. In a real trial, source the arm matrix from the three preflights and the session roster from the verified host ledger. The example expands the repeated role assignments in Python so each of the three model policies is visible.

```sh
uv run --no-project python - <<'PY' > manifest.json
import hashlib
import json

strong = "magpie/codex/gpt-6.2-astra"
worker = "magpie/codex/gpt-6.2-sol"
implementation = "gc.implementation-worker"
roles = (
    "gc.design-author", "gc.design-implementation-reviewer", "gc.design-test-risk-reviewer",
    "gc.gap-analyst", "gc.implementation-reviewer", implementation, "gc.publisher",
    "gc.requirements-planner", "gc.review-synthesizer", "gc.run-operator", "gc.task-decomposer",
)
protocol = {
    "pack_version": "0.2.1-pilot", "pack_commit": "7eac" * 10,
    "case_ids": ["export-order"], "replicates": 1,
    "arm_models": {
        "strong-only": dict.fromkeys(roles, strong), "worker-only": dict.fromkeys(roles, worker),
        "mixed": {role: worker if role == implementation else strong for role in roles},
    },
    "required_roles": ["gc.design-author", "gc.implementation-reviewer", implementation],
    "controls": {
        "environment": "runner-image-42, gc 1.5.3, fixture-pack-18, evaluator-suite@14e2c7b",
        "permissions": "local writes, offline test network", "effort_policy": "fixed medium",
        "drain_policy": "separate", "limits": "30 minutes per case, one retry per step",
        "timing": "dispatch to terminal root", "interventions": "one per manual repair or resume",
        "regression_window": "host suite at terminal revision",
    },
}
case = {
    "baseline_revision": "8df2" * 10, "request_sha256": "2a09" * 16,
    "checks": {"unit": "make test", "exports": "host-check export-order --fixture unicode-12"},
    "criteria": {"ties": "Equal sort keys preserve input order in the CSV export."},
}
m = {"case_id": "export-order", "protocol": protocol, "case": case}
# Equivalent to `gc momotron pilot fingerprint --manifest preregistered-case.json`.
fingerprint = hashlib.sha256(json.dumps(m, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
m.update(arm="mixed", replicate=1, workflow_id="export-wisp-n4t", result_revision=None,
         sessions=[{"role": "gc.run-operator", "session_id": "5034c992-b7e3-48a4-967b-fcb6ab5122df"}],
         elapsed_seconds=182, human_interventions=1)
m["verdict"] = {
    "operator": "host-eval-02", "decision": "blocked", "reason": "Rig fixture volume unavailable on retry.",
    "workflow_id": "export-wisp-n4t", "case_id": "export-order", "arm": "mixed", "replicate": 1,
    "baseline_revision": case["baseline_revision"], "result_revision": None, "protocol_sha256": fingerprint,
    "checks": {"unit": "not_run", "exports": "not_run"}, "criteria": {"ties": "not_run"}, "regressions": None,
    "evidence": "export-order/mixed-1/host-index.json", "evidence_sha256": "6db1" * 16,
}
print(json.dumps(m, indent=2))
PY
```

## Usage and comparison

The separate, private `sessions.json` passed to the collector lists `{path, session_id, role, expected_model}` for each original transcript. Optional `started_at` and `finished_at` are timezone-aware bounds. Use `public_models` for additional discloseable model IDs and `response_model_aliases` for verified backend aliases. For the example run, the single binding would be:

```json
[{"path":"/private/pilot/mixed-1/original.jsonl","session_id":"5034c992-b7e3-48a4-967b-fcb6ab5122df","role":"gc.run-operator","expected_model":"magpie/codex/gpt-6.2-astra"}]
```

`score(manifest: dict, usage: dict) -> dict` takes the public trial manifest and `pilot_usage.summarize_sessions(sessions)`. The collector returns `complete` (boolean), `cost_usd` (nonnegative USD or `null`), `sessions`, `flags` and `wall_seconds`. Each collected session identifies `session_id`, `role`, `expected_model`, `observed_models` (provider/model to usage-record count), and optional response-model observations. Exact requested and observed models must match the frozen role assignment. The usage receipt has no native workflow field. The independently captured host roster links its Pi IDs to the actual workflow. An empty roster is admissible for a blockage before the first session and yields unknown spend and missing model evidence.

```sh
gc momotron pilot usage --sessions sessions.json > usage.json
gc momotron pilot score --manifest manifest.json --sessions sessions.json --evidence host-index.json > mixed-1.receipt.json
gc momotron pilot compare strong-1.receipt.json worker-1.receipt.json mixed-1.receipt.json > series.json
```

Keep the manifest and evidence labels sanitized, since a receipt includes its manifest and sanitized collector output. Keep the raw transcripts, paths and detailed host logs private. `compare(receipts: list[dict]) -> dict` checks each score again and requires exactly one receipt for every preregistered case × replicate × arm. It rejects duplicate cells, roots or Pi IDs, changed series settings and per-case mismatches. Include every scheduled failure in the series. Replacing a failed attempt with a later successful retry changes the experiment.

Read `trials` for individual decisions, reasons and evidence issues, and `arms` for attempts, accepted/failed/blocked counts, acceptance rate, total elapsed seconds, human interventions, known regressions and unassessed regression counts. Acceptance rate is accepted trials divided by scheduled trials in that arm. An accepted case in the cost metric means one accepted case-replicate. The separate `case_count` counts distinct workloads. Total spend includes every priced attempt, including failures and blockages. An unknown cost makes both total spend and spend per accepted case unknown for that arm. With zero accepts, total spend can be known while spend per accepted case is `null`.

A fully observed failed run contributes evidence about the assigned arm. Incomplete telemetry, unverified models or missing role coverage leave descriptive outcomes visible and set `model_comparable` false. Numeric spend remains visible when its source could measure it. Use `spend_comparable` for total-spend comparisons and `cost_per_accept_comparable` for spend per accepted case. Report the three flags, sample sizes and zero-accept arms with any quoted aggregate.
