#!/bin/sh
set -eu
exec "$(dirname -- "$0")/momograph-commit.sh" delivery
