# Reviewed task graph format

The decomposer writes `task-graph/draft.md` as UTF-8 Markdown and freezes it against the exact requirements and plan files for a rig and workflow. Each reviewer reads the frozen `graph_path` and its sibling `requirements.md` and `plan.md`. Separate agent routes supply the `implementation` and `test-risk` lanes. The orchestrator holds the run flock across the approval check and materialization.

## Graph Markdown

Include exactly one `## Bead Creation Payload` heading followed by a fenced `yaml` or `yml` mapping. The keys, dependency targets, requirement IDs and finding IDs are case-sensitive. Identifiers use 1–128 ASCII letters, digits, dots, underscores or hyphens and start with a letter or digit. Keep text values such as numeric-looking IDs quoted. Use plain YAML with unique string keys. Each UTF-8 input file may be up to 4 MiB.

````markdown
# Build task graph

The implementation task precedes its integration test.

## Bead Creation Payload

```yaml
target_rig: backend
convoys:
  - key: delivery
    title: Deliver the change
    description: Implement and verify the requested behavior.
    beads:
      - key: implement
        title: Add the requested behavior
        type: task
        description: Implement the behavior specified in REQ-001.
        dependencies: []
        acceptance_criteria: [The handler returns the specified result.]
        verification: [uv run pytest tests/test_handler.py]
        requirements: [REQ-001]
        files: [src/handler.py]
      - key: integration-test
        title: Verify integration
        type: task
        description: Exercise the handler through its public entry point.
        dependencies: [implement]
        acceptance_criteria: [The public entry point passes the integration test.]
        verification: [uv run pytest tests/test_integration.py]
        requirements: [REQ-001]
```
````

Use one root convoy with at least one bead. Each bead requires `key`, `title`, `description`, `dependencies`, `acceptance_criteria`, `verification`, and `requirements`. The last four are lists of unique strings. Only `dependencies` may be empty. Dependencies name other beads in this convoy and form an acyclic graph. Optional `files` contains normalized repository-relative paths. Optional `type` defaults to `task` in the returned snapshot. Specify `type` explicitly when using the Gas City Markdown importer. Supported types are `task`, `feature`, `bug`, and `chore`. An optional payload `workflow` must match the workflow supplied to `freeze`.

## Canonical requirements and coverage

Build-basic requirements frontmatter supplies the canonical IDs, statuses and rationales in document order. For example, the relevant portion of a requirements file can read as follows.

```yaml
---
trace:
  coverage:
    - id: REQ-001
      status: covered
    - id: REQ-002
      status: out_of_scope
      rationale: The operator excluded the legacy adapter from this release.
---
```

The coverage statuses are `covered`, `not_applicable`, `deferred`, `blocked`, `out_of_scope`, and `superseded`. Every noncovered entry requires a nonblank `rationale`. A canonical noncovered entry carries through to the graph and has no assigned bead. A covered ID needs at least one assigned bead or an explicit noncovered entry in the graph payload. For requirements without `trace`, a frontmatter `requirements` or `requirement_ids` list supplies the IDs. These lists accept strings or mappings with `id` and default their IDs to `covered`.

For an opt-in model pilot, the decomposer also writes a separate `## Worker Predictions` heading in the graph Markdown, followed by one fenced YAML block as below. Copy the candidate exactly from `status.pilot_candidate` and use every task key exactly once. Outcomes are `unassisted`, `needs-help`, and `needs-replanning`. The graph digest covers these predictions and their reasons. The materializer reads the Bead Creation Payload for dispatch.

```yaml
candidate: magpie/codex/gpt-6.2-sol
tasks:
  parser:
    outcome: unassisted
    reason: The assignment pins the input, expected parse result, and regression check.
```

An optional payload `coverage` mapping records explicit dispositions by requirement ID. For example, `coverage: {REQ-003: {status: deferred, rationale: Waiting for the upstream contract.}}` accounts for an unassigned ID. An explicit `covered` entry requires a bead assignment. Status and assignment must agree. `approved(...)["coverage"]` supplies the final ordered list of `{id, status, rationale?}` records for decomposition frontmatter and the corresponding Markdown coverage table.

## Review reports

The CLI expects `task-graph/inbox/<digest>/implementation.json` and `task-graph/inbox/<digest>/test-risk.json`. Write a JSON object using the fields below. The underlying `submit` API also accepts the equivalent standalone YAML mapping. Copy all three SHA-256 strings from the freeze result. Each value is a lowercase 64-character hexadecimal string with no prefix. Replace the placeholders in this example with the returned values.

```yaml
digest: <digest>
requirements_digest: <requirements_digest>
plan_digest: <plan_digest>
lane: test-risk
verdict: revise
summary: The integration test misses the failure path.
findings:
  - id: TEST-1
    severity: blocker
    message: Exercise the handler when the upstream service times out.
```

`summary` is optional. `findings` is required and may be `[]` on `accept`. A `revise` verdict requires at least one finding. Each finding has a lane-local unique `id`, `severity` (`blocker` or `advisory`), and nonblank `message`. An `accept` report may contain advisory findings. A blocker requires `revise`. Both named lanes must accept the same latest revision. Each lane seals one report per revision. Retrying submission with the same bytes is idempotent.

A new graph accounts for every finding on the immediately preceding revision in the payload's `dispositions` list. Each entry identifies the lane and finding ID, gives a disposition of `addressed` or `deferred`, and explains it. A blocker requires `addressed`. A revision starts with no verdicts and needs two new reviews.

```yaml
dispositions:
  - lane: test-risk
    id: TEST-1
    disposition: addressed
    rationale: The integration-test bead now exercises an upstream timeout.
```

## Journal and Python API

The run directory contains `task-graph/journal/HEAD` and sequentially numbered event directories such as `task-graph/journal/00000001/`. A revision event contains `graph.md`, `requirements.md`, `plan.md`, and `manifest.json`. A review event contains `report.yaml` and `manifest.json`. Events preserve input bytes, including line endings. Each event manifest records its sequence and the preceding manifest's SHA-256. The revision manifest binds the rig, workflow and three file digests. A review manifest binds the lane, three digests, and report digest. Files are sealed read-only and published by directory rename after fsync. The journal is local to its trusted owner. `HEAD` checkpoints the last completed update. Verified complete events beyond that checkpoint are recovered on the next API call. Staging directories are outside the committed history.

Hold the run flock for all four calls. Values returned by the API are JSON-serializable.

| Call | Result |
| --- | --- |
| `freeze(root, draft, requirements, plan, rig, workflow)` | Publishes a revision and returns its snapshot. An exact retry against the latest revision returns the existing snapshot. |
| `submit(root, digest, lane, report)` | Seals a report and returns its fields plus `report_digest`. |
| `latest(root)` | Returns the recovered latest snapshot, or `None` before the first revision. Invalid or missing committed evidence raises `ValueError`. |
| `approved(root, digest, requirements, plan, rig, workflow)` | Returns the verified latest snapshot. A stale digest, different binding or missing acceptance raises `ValueError`. |

The snapshot contains `digest`, `requirements_digest`, `plan_digest`, `rig`, `workflow`, `revision` (starting at 1), `graph_path`, `convoy`, `tasks`, `coverage`, `reviews`, and `approved`. `convoy` contains exactly the reviewed root convoy’s `key`, `title`, and `description`. `tasks` preserves bead order and supplies `type` and `files` defaults. `reviews` maps each submitted lane to the parsed report plus `report_digest` and `report_path`. `approved` in a status snapshot describes verdicts on the frozen inputs. Materialization calls `approved(...)` to compare current input bytes, and uses the convoy, tasks, and coverage from that call under the same flock.
