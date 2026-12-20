# gascity-momotron

`build-reviewed-graph` is a Gas City build formula for teams that want to review the exact task graph before creating implementation beads. It extends `build-basic` and uses Gas City's existing design, implementation, and review roles. All graph review and execution run inside Gas City.

[Compare the two delivery systems](docs/orchestration-roadmap.md) and see how this pack will qualify bpim server mode after the Momotron trials.

## Install

Use a city with Gas City 1.5.3, Beads 1.4.0, `jq`, and `uv` with managed Python 3.11 or newer. The pack command uses the pinned PyYAML dependency declared in `assets/scripts/graph.py`. Give the target project rig the standard `gascity/roles` import. The pack manifest pins the upstream build methodology.

From the city directory, install the pack under the `momotron` binding. Set `PACK_COMMIT` to the full commit of the release you want. The Git credentials used by Gas City need read access to this repository.

```sh
gc import add --name momotron --version "sha:${PACK_COMMIT:?set the released commit}" https://github.com/dixson3/gascity-momotron
gc import check
gc formula show build-reviewed-graph --rig betamax
```

Store the resulting city `pack.toml` and `packs.lock` in your city configuration repository or starter. After restoring them in a new city, `gc import install` installs the locked imports. Each in-progress graph run records its pack revision. Finish active reviewed builds before changing the pin.

## Start a reviewed build

From the city, supply a rig-owned request bead and a fresh artifact directory inside that rig. For example, with `BEAD_ID` set to an existing `betamax` request:

```sh
gc sling betamax/gc.run-operator "${BEAD_ID:?set a betamax work bead}" --on build-reviewed-graph \
  --var "artifact_root=plans/${BEAD_ID}/build"
```

The workflow produces requirements and an implementation plan, runs the standard plan review, and then runs the following steps.

1. The decomposer writes `task-graph/draft.md` with stable task keys, dependencies, requirement references, acceptance criteria, and verification steps. Freezing a revision stores the original Markdown and its two upstream inputs.
2. The implementation and test-risk reviewers each receive the frozen revision. Both submit findings against its graph, requirements, and plan digests. A request for changes sends the graph back for revision. The workflow allows up to three rounds. A revision must account for prior findings.
3. After both lanes accept, the materializer verifies the inputs, creates the tasks behind a release barrier, and reads back the actual task contents, dependencies, and convoy membership.
4. `archive-planning` commits the approved requirements, plan, review history, and both forms of the decomposition to the local feature branch `feature/momotron-<workflow-root-id>`. It releases the implementation tasks only after that commit succeeds. The branch starts at the rig's committed HEAD recorded when the graph is first frozen.
5. Workers base their checkouts on the planning commit and record their verified commit IDs. `integrate-delivery` combines those commits on the feature branch. The implementation review uses the integrated revision. A conflict leaves the archive and worker commits available for inspection.
6. After finalization, `archive-final` adds the implementation summary, review report, and factory-run report on top of the reviewed code. Optional publication uses this branch and final commit. With publishing disabled both commits remain in the rig's local Git repository.

## Find a tracked plan

Open `plans/index.md` on the feature branch or in the resulting PR. Each entry links to a per-plan `index.md` with relative links to the requirements, plan, graph reviews, and execution evidence. For the normal `plans/<request-bead-id>/build` working directory, the tracked bundle is `plans/<request-bead-id>/`. `decomposition.md` describes the work and bead mapping. `decomposition.yaml` contains the approved task payload with its original task keys and dependency edges. The index Markdown follows the OKF conventions used by YoshikoFlow. Upstream documents and frozen evidence retain their original bytes.

From the project repository, an operator can read the index without switching checkouts:

```sh
git show "feature/momotron-${WORKFLOW_ROOT_ID:?set the workflow root bead ID}:plans/index.md"
```

The workflow root records `gc.momotron.archive_branch`, `gc.momotron.planning_commit`, `gc.momotron.delivery_commit`, and `gc.momotron.final_commit`. The planning commit remains available if implementation stops. A run that stops before planning approval has only its local working artifacts.

## Inspect a run

The run's `artifact_root` contains the requirements, implementation plan, and standard `decomposition.md`. Its `task-graph/` directory contains the following records.

| Path | Contents |
| --- | --- |
| `journal/` | Frozen graph, requirements and plan snapshots, reviewer reports, and manifests identifying each revision. |
| `provenance.json` | Workflow ID, rig and pack commit. |
| `materialization.json` | Approved digest, review references, implementation convoy ID and task key to bead ID mapping. |

The archive selects the frozen journal, provenance, receipt, and build documents from this working directory. `draft.md`, `inbox/`, locks and transient files stay in the working directory. To inspect the current revision from a worker session, run `gc momotron graph --step "$STEP_ID" status` with its claimed workflow step ID. The workflow prompts supply the commands for each role. A run uses one root implementation convoy with a flat task dependency graph. The graph and review report formats are specified in [docs/graph-format.md](docs/graph-format.md).

## Run the role model pilot

The opt-in pilot compares three configurations on matched project tasks. `strong-only` assigns the strong model to every routed role. `worker-only` uses the candidate model throughout. `mixed` assigns the candidate to implementation and review fixes, with the strong model handling planning, decomposition, independent review and operations. The defaults are Astra and Sol. A separately registered Qwen model can be the worker in a second series.

Run `gc momotron pilot help` for the installed commands. Each measured trial has its own city, project clone and session inventory. The reviewed graph records predictions before implementation when started with `--var pilot_candidate=<provider/model>`. Predictions are archived as `worker-predictions.json` alongside the unchanged task YAML. Role defaults control execution. The operator runbook covers profile setup, usage capture, independent scoring and comparison. [Run the pilot](docs/model-pilot.md) · [Implementation plan](plans/model-role-pilot/plan.md)

## Verify the pack

From the pack checkout:

```sh
gc lint .
uv run --no-project --with PyYAML==6.0.3 python -m unittest discover -s tests
uv run tests/native_smoke.py --reference-city /path/to/installed/gascity-city
```

The smoke test reads the reference city's pack paths and creates a disposable city, rig, and embedded Beads stores. It cooks the real formula, submits a rejected revision, revises it, checks stale-input refusal, materializes the approved graph, retries the command, and validates the standard decomposition artifact. It supplies reviewer decisions directly, commits sample implementation work, and clones the final feature branch to verify the code and the indexed plan bundle together. It starts no model sessions.
