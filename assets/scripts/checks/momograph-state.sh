#!/bin/sh
# Dispatcher checks run with a restricted PATH and city-scoped HOME. Use only
# bd and jq here. The mutating command independently verifies the full archive.
set -eu
phase=$1
root=$(bd show "${GC_BEAD_ID:?missing check subject}" --json | jq -er '(if type == "array" then .[0] else . end).metadata["gc.root_bead_id"] | select(length > 0)')
if ! bd show "$root" --json | jq -e --arg phase "$phase" '
  (if type == "array" then .[0] else . end).metadata as $m |
  $m["gc.momotron.revision"] as $digest |
  ($digest | type == "string" and test("^(sha256:)?[0-9a-f]{64}$")) and
  ($m["gc.momotron.approved"] == $digest) and
  ($phase == "approved" or ($phase == "materialized" and
     $m["gc.momotron.materialized"] == $digest and
     ($m["gc.input_convoy_id"] | type == "string" and length > 0) and
     $m["gc.input_convoy_id"] == $m["gc.build.implementation_convoy_id"]))' >/dev/null; then
  echo "Reviewed graph has not reached $phase on $root" >&2
  exit 1
fi
