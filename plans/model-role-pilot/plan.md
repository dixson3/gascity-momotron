---
okf_version: '0.2'
title: Role model pilot for reviewed builds
---

# Role model pilot for reviewed builds

## Decision and scope

Use Gas City to measure which assignments an economical worker can complete after independent planning and review. Start with three matched arms: Astra throughout, Sol throughout, and Astra planning/review with Sol implementation. The two model IDs are configuration inputs. Run an additional matched series to evaluate Qwen. Use a disposable pilot city and one project rig per active trial. Production feature routing continues to use the existing reviewed build.

## Implementation

1. Configure native model defaults on the pilot rig’s routed roles and read the resolved configuration back before dispatch. Record which roles belong to each arm and identify the candidate worker independently of the selected arm. Use the same permissions, effort policy and execution mode across arms.
2. Add an opt-in prediction section to the frozen graph Markdown. Require one prediction and rationale for every approved task key before workers start. Preserve the standalone bead creation YAML and keep model predictions out of dispatch.
3. Collect sanitized model and usage receipts for trial-exclusive Pi sessions. Check observed model identity against the requested role selection. Treat missing or unpriced usage explicitly and account for failed and retried work.
4. Score matched trials against independently checked commits. Compare first-hand outcomes, regressions, elapsed time, human interventions, and total spend per accepted change. Keep failed cases and zero-accept arms visible. Separate later Qwen series and report sample sizes.
5. Validate with fixtures, native Gas City formula resolution and an offline end-to-end run. Publish the tested revision and update the city import lock. Run paid workload trials separately, after a usable capture path is established.

## Acceptance

- A normal build accepts its existing graph. A pilot build refuses a missing or mismatched prediction, including on retry. Predictions survive in the Git planning archive and both reviewers see the original bytes.
- The pilot operator can prepare and verify each arm in an isolated city and collect and compare trial receipts using the installed pack command. An unavailable route, model mismatch, duplicate evidence, unknown cost or unmatched starting conditions cannot silently yield a favorable result.
- Tests exercise actual temporary repositories and disposable city state plus synthetic Pi usage events. No production role or user preference changes are necessary to install the pack.

## Verification record

The native disposable build exercised rejection of missing predictions, independent graph review, worker release and a fresh single-branch clone. The installed pack command assessed the predictions from that clone. A separate three-arm fixture exercised Pi receipt collection, host evidence digests and matched scoring through the Gas City command. The tests use synthetic model responses. The pilot's cost and quality results will come from separately authorized workload trials.

## Follow-up decision

Use observed mistakes in predictions to decide whether the next change belongs in the assignment, model routing, or escalation logic. Per-task model dispatch and automatic handoff require additional evidence and a separate decision. Related upstream work is tracked in [Momotron #38](https://github.com/dixson3/momotron/issues/38) through [#44](https://github.com/dixson3/momotron/issues/44).
