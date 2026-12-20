#!/bin/sh
set -eu
exec uv run --no-project --script "$GC_PACK_DIR/assets/scripts/pilot.py" "$@"
