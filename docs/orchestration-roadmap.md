# Gas City and Momotron orchestration

**Design direction · 20 December 2026** · [Momotron comparison and delivery tracker](https://github.com/dixson3/momotron/issues/54) · [Pack qualification](https://github.com/dixson3/gascity-momotron/issues/1)

Keep two independent delivery systems. This pack executes inside Gas City using its own roles, formulas and supervisor. Momotron runs with PIM and acpx and will gain an optional controller service. Both should eventually support bpim as an authoritative issue store with full Beads Protocol (BDP) compliance and versioned Casefile extensions.

Develop and prove the new capabilities in Momotron, PIM and bpim first. Use the existing Gas City installation as an operational baseline. Once the comparison shows where Momotron has reached parity in orchestration, workforce management and human observability, bring the proven workflows back to this pack. The current native Beads installation remains supported.

## What each system contributes

| Concern | Gas City and this pack | PIM and Momotron |
| --- | --- | --- |
| Planning | The Mayor or a caller supplies a request. `build-reviewed-graph` extends `build-basic` with review of the exact decomposition before implementation. | The foreground session develops a plan. Reviewer and red-team packets evaluate a pinned subject. Revision dispositions explain changes. |
| Work and procedure | A convoy groups work beads. A v2 formula defines a workflow that can operate on the convoy. Control steps and work items have separate lifecycles. | The issue app represents work. Reusable process definitions, invocations, occurrences and attempts describe how it runs. Guidance and provenance connect decisions to evidence. |
| Workforce | The supervisor reconciles sessions. A deterministic dispatcher advances workflow control. Independent role pools can claim ready assignments. Packs define specialized roles. The harness and session provider can vary independently. | The current graph runtime launches a controller and a worker over acpx per run. The foreground session observes execution and relays human decisions. The standard worker path is serial within a run. |
| Recovery | Orders can recover orphaned assignments, detect repeat failures and remind operators about human gates. A recovered claim alone does not recover uncommitted files. | Leases fence stale controllers. Pending submissions, saved results and replay acknowledgments let a successor settle an interrupted attempt. A stopped controller needs another prompt. |
| Team use | The city dashboard, events, costs, mail and session inspection help operators manage multiple objectives. The pack archives reviewed plans alongside code. | Rendered plans, feedback, policy explanations, generation-specific guards and offline run verification help reviewers reconstruct why a result was accepted. |

The reference versions are Gas City 1.5.3, Beads 1.4.0, the [build pack](https://github.com/gastownhall/gascity-packs/blob/3b3b89f2011e06d84459aa7bea1552382f13930a/gascity/README.md), [this pack at 207d1e4](https://github.com/dixson3/gascity-momotron/tree/207d1e4), [Momotron 69d09a4](https://github.com/dixson3/momotron/blob/69d09a4/docs/graph-runtime.md), [PIM 98a48af](https://github.com/dixson3/pim/tree/98a48af) and [bpim c7cb878](https://github.com/dixson3/bpim/tree/c7cb878). The comparison describes mechanisms. We have yet to measure comparative reliability or cost.

## What the pack already preserves

1. The decomposer freezes the requirements, implementation plan and [task graph](graph-format.md). The implementation and test-risk reviewers evaluate the same revision. A revised graph must account for earlier findings.
2. The materializer verifies both decisions and the inputs, creates tasks behind a release barrier, then reads back their contents, dependencies and convoy membership. Its receipt maps stable task keys to bead IDs.
3. The planning commit records the approved work before release. Workers use that baseline and report verified commit IDs. Integration combines the commits for review. A conflict leaves the inputs available for investigation.
4. The final archive adds the reports and [plan index](../README.md#find-a-tracked-plan) on the feature branch. Publication is optional. Before planning approval, the working artifacts remain local.

These safeguards apply to this delivery procedure. A different workflow or direct store mutation needs its own enforcement. The next improvement is to preserve the same acceptance rules across every authorized path to completion.

## Proposed server mode

A **Casefile** keeps the original request, successive plans, worker attempts, human decisions and evidence together. A request can outlive an individual convoy, remediation workflow or worktree. A deployment chooses one orchestrator for a run. Enabling bpim should never launch a second controller or require two issue trackers to agree on completion.

| Authority | Owns |
| --- | --- |
| Gas City | Session lifecycle, capacity, routing, operational orders and workflow control. Internal coordination records can remain in city-managed storage. |
| This pack | The build method, review lanes, release barrier, worktree and integration steps, and links from the Git bundle to accepted evidence. |
| bpim | Authoritative work eligibility, case membership, atomic claim, fencing, accepted result, revision-specific decision and replay receipt. |
| Human or configured policy | Approval of the stated subject within its granted authority. A reviewer comment by itself cannot authorize a transition. |

For example, a worker tests commit A and the target branch advances. The integrated candidate is now B. Preserve the result for A, evaluate which checks apply to B, and require fresh qualifying evidence. If the controller dies after creating a PR, check the remote before retrying. Replaying the store acknowledgment cannot undo a duplicate external action.

### Compatibility boundaries

- **Protocol.** The [bpim prototype](https://github.com/dixson3/bpim/blob/c7cb878/README.md) implements a subset of Core reads and dedicated workflow operations. Require a [full conformance report](https://github.com/dixson3/bpim/issues/6) and separate [Casefile extension tests](https://github.com/dixson3/bpim/issues/7).
- **Client.** Test the actual `gc` and `bd` releases against the service. The [Beads HTTP and experimental BDP interfaces](https://github.com/gastownhall/beads/blob/d021f43ba/engdocs/design/bdp.md) differ. Prefer a supported Gas City provider interface if available at qualification time. Otherwise verify the pinned client’s server protocol, routing and required operations. Refuse unsupported combinations before writing.
- **Workflow.** Gas City continues to compile `build-reviewed-graph`. In a direct validator check, bpim accepted its Beads `checks.toml` fixture and rejected this pack’s source. Its [native process subset](https://github.com/dixson3/bpim/blob/c7cb878/docs/issue-3-definitions.md#momotron-adaptation) also omits behavior required by Momotron’s original task definition. Serving the resulting work records and compiling a formula are separate capabilities.

## When to resume pack development

First use the [Momotron trial](https://github.com/dixson3/momotron/issues/54) to compare local execution, supervised Momotron on bpim and Gas City on native Beads. Include controller and worker loss, restart, disputed claims, stale approvals, failed integration, authorized remediation and offline inspection. Record recovery, unattended progress, throughput, cost per accepted change and the time for a second operator to locate the next safe action. Set thresholds before running the trial. Publish failures and the decision to proceed.

| Follow-on | Evidence required |
| --- | --- |
| [1 · Qualify the rig](https://github.com/dixson3/gascity-momotron/issues/1) | After [bpim server qualification](https://github.com/dixson3/bpim/issues/8), run the same reviewed build on native Beads and bpim. Preserve IDs, ownership and receipts across a disconnect. Document remaining native dependencies and rollback. |
| [2 · Enforce closure and verify evidence](https://github.com/dixson3/gascity-momotron/issues/2) | Trace requirements to the delivered commit. Refuse stale evidence and unauthorized closure. Verify the record in a clean checkout without the live city or server. |
| [3 · Support operator handoff](https://github.com/dixson3/gascity-momotron/issues/3) | Extend the plan index with live status, decisions and evidence. Repeat the trial with a second human. Report which gaps belong to this pack, the provider or upstream Gas City. |

The [role model pilot](model-pilot.md) measures the effect of model assignment. Keep model and concurrency budgets comparable during the orchestration trial so a model change cannot explain a recovery or cost difference.
