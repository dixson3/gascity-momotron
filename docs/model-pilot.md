# Run a role model trial

Use one disposable city and one fresh project clone per case, arm and repetition. Give each city a separate `GC_HOME` and Beads stores. Reuse that environment when resuming the same trial. Keep permissions, tool versions, effort policy, initial revision, request, checks and acceptance criteria fixed across arms. Record cache and local compute conditions as part of the protocol. Start with a localized bug, a multi-file change and a case with a faulty premise.

## Prepare the pilot city

1. Initialize a new Gas City with the Pi provider and `gc init --no-start`. Give the project rig the usual `gascity/roles` import under binding `gc`. Install the same locked version of `gascity-momotron` under binding `momotron` for every arm. The pack README has the import commands. Use the project clone at the preregistered base commit.
2. Add `"momotron-pilot.toml"` to the pilot's top-level `include` array in `city.toml`. If there is no array, add `include = ["momotron-pilot.toml"]` before the first TOML table. From the pilot city root, create the slot once. It binds the profile to this city directory.

   ```sh
   (set -C; printf '# momotron pilot city: %s\n' "$(pwd -P)" > momotron-pilot.toml)
   ```

3. Choose `strong-only`, `worker-only` or `mixed`. Set `RIG` to the pilot's rig name. Pin and re-read the role map before starting sessions. Keep the profile output with the trial evidence. The command checks the resolved roles, compiled routes and Pi catalog. Set `--strong` or `--worker` to exact provider-qualified catalog IDs to change the pair. Use the same pair across all three arms.

   ```sh
   ARM=mixed
   WORKER=magpie/codex/gpt-6.2-sol
   gc momotron pilot configure --rig "$RIG" --arm "$ARM" --worker "$WORKER" > profile.json
   gc momotron pilot preflight --rig "$RIG" --arm "$ARM" --worker "$WORKER"
   ```

   Pi controls thinking effort per turn. Keep its settings and extensions consistent and save observed effort when available. A requested model, a reported model and provider billing are distinct observations. Preflight establishes role configuration and catalog availability. Usage capture checks what the session reported.

## Dispatch and capture

Start the pilot city when ready to spend model time. Create a project-owned request bead from the exact case text. Dispatch it directly, so a Mayor conversation stays outside the measured build. Use the candidate ID even for `strong-only` so every planner predicts the same worker's ability.

```sh
gc sling "$RIG/gc.run-operator" "$REQUEST" --on build-reviewed-graph \
  --var "artifact_root=plans/$REQUEST/build" --var "pilot_candidate=$WORKER" \
  --var drain_policy=separate --var push=false --var open_pr=false
```

Record the workflow root and start/end times. Keep the rig exclusive to that trial. Record session IDs at launch and on retry, including failed attempts. After the last writer exits, inventory the rig from its Gas City session records and match the Pi UUIDs to original transcript files. `--transcripts` names the Pi transcript directory used by the pilot. `sessions.json` contains local paths and should stay private.

```sh
gc momotron pilot inventory --rig "$RIG" --arm "$ARM" --worker "$WORKER" \
  --transcripts "$PI_TRANSCRIPTS" > sessions.json
gc momotron pilot usage --sessions sessions.json > usage.json
```

Reconcile the inventory with launch and retry records, including keys retired by resets, auxiliary sessions and any out-of-band advice. Add a binding for each contributing exclusive session that a final GC listing cannot recover. Each binding requires `role`, `session_id`, `expected_model`, and `path`. Optional `started_at` and `finished_at` bound a whole session. Shared historical sessions cannot establish exclusive costs. `usage` returns flags, observed models, token counts and estimated or reported costs without including prompts. JSON `null` denotes missing cost. Check `complete` and `flags` in the output before interpreting an arm's spend. An empty local `gc costs` alone cannot establish zero spend.

## Compare outcomes

Run each case's preregistered independent checks against the exact baseline and result commits. Keep the evidence and record the operator's verdict, including failed or blocked runs. The scoring guide contains the manifest fields, a worked example and the matched comparison rules. [Trial scoring](pilot-trials.md)

```sh
gc momotron pilot fingerprint --manifest trial.json
gc momotron pilot score --manifest trial.json --sessions sessions.json --evidence checks.json > trial.score.json
gc momotron pilot compare evidence/*.score.json > comparison.json
```

To assess predictions, read `worker-predictions.json` from the archived feature branch. Independently record each task's initial observed model, outcome and evidence reference in `observations.json`. Copy `workflow` and `graph_digest` from the prediction file. For example, an entry under `tasks` could be `"parser": {"initial_model":"magpie/codex/gpt-6.2-sol","outcome":"needs-help","evidence":"checks/parser-repair.json"}`. Supply an `unobserved` entry with the reason if execution never reached a task. Use evidence that distinguishes an actual intervention from a routine tool failure. The join excludes counterfactual predictions from its accuracy denominator when another model performed the task.

```sh
gc momotron pilot assess --predictions worker-predictions.json --observations observations.json
```

Review misses alongside the task text and evidence. A change in the prerequisite contract is a candidate for replanning. A bounded task that repeatedly fails with a sound contract is a candidate for stronger implementation. Preserve these cases for the next routing decision.
