#!/bin/sh
# The round operator stamps the digest after validating both sealed reviews.
set -eu
here=$(dirname -- "$0")
exec "$here/momograph-state.sh" approved
