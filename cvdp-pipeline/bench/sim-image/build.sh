#!/usr/bin/env bash
# Build the pinned CVDP sim image and record its image ID in image.lock.
#   cvdp-pipeline/bench/sim-image/build.sh [TAG]
# Extra args for `docker build` (e.g. --network host behind a proxy) go in $DOCKER_BUILD_ARGS.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TAG="${1:-cvdp-sim:siliconcrew-v1}"
DOCKER="${DOCKER:-docker}"
"$HERE/fetch_sources.sh"
# shellcheck disable=SC2086
$DOCKER build ${DOCKER_BUILD_ARGS:-} -t "$TAG" "$HERE"
ID="$($DOCKER image inspect "$TAG" --format '{{.Id}}')"
echo "[build] $TAG -> $ID"
echo "Record this in cvdp-pipeline/bench/bench.lock.json (sim_image.id) if you are re-pinning."
