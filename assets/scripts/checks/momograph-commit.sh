#!/bin/sh
# Validate durable Git evidence from the rig's store. Dispatcher supplies
# GC_STORE_PATH even when the worker uses a separate checkout.
set -eu
phase=$1
root=$(bd show "${GC_BEAD_ID:?missing check subject}" --json | jq -er '(if type == "array" then .[0] else . end).metadata["gc.root_bead_id"] | select(length > 0)')
meta=$(bd show "$root" --json | jq -ec '(if type == "array" then .[0] else . end).metadata')
branch=$(printf '%s' "$meta" | jq -er '.["gc.momotron.archive_branch"]')
[ "$branch" = "feature/momotron-$root" ]
oid=$(printf '%s' "$meta" | jq -er --arg key "gc.momotron.${phase}_commit" '.[$key] | select(type == "string" and test("^([a-f0-9]{40}|[a-f0-9]{64})$"))')
repo=${GC_STORE_PATH:-${BEADS_DIR%/.beads}}
git -C "$repo" merge-base --is-ancestor "$oid" "refs/heads/$branch"
case $phase in
  planning|final) git -C "$repo" cat-file -e "$oid:plans/index.md" ;;
esac
if [ "$phase" = planning ]; then
  [ "$(printf '%s' "$meta" | jq -er '.["gc.momotron.released_commit"]')" = "$oid" ]
fi
if [ "$phase" = final ]; then
  [ "$(git -C "$repo" rev-parse --verify "refs/heads/$branch")" = "$oid" ]
fi
