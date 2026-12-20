#!/bin/sh
set -eu
here=$(dirname -- "$0")
exec "$here/momograph-state.sh" materialized
