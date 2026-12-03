#!/usr/bin/env bash
# Fetch the sim-image tool sources at the refs in sources.lock and verify each commit SHA.
# Idempotent: an existing checkout at the right commit is reused; a wrong one is an error.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"
grep -v '^\s*#' sources.lock | while read -r name dest url ref commit; do
  [ -z "${name:-}" ] && continue
  if [ ! -d "$dest/.git" ]; then
    mkdir -p "$(dirname "$dest")"
    if [[ "$ref" =~ ^[0-9a-f]{7,40}$ ]]; then   # ref is a commit: full clone, then check it out
      git clone -q "$url" "$dest" && git -C "$dest" checkout -q "$commit"
    else
      git clone -q --depth 1 --branch "$ref" "$url" "$dest"
    fi
  fi
  got="$(git -C "$dest" rev-parse HEAD)"
  if [ "$got" != "$commit" ]; then
    echo "[fetch_sources] $name: expected $commit, got $got" >&2; exit 1
  fi
  echo "[fetch_sources] $name @ $ref = $commit OK"
done

# Python wheels for the image (Ubuntu 24.04 = CPython 3.12), hash-checked against the lockfile.
python3 -m pip download -q --require-hashes --no-deps -r requirements.lock.txt -d src/wheels \
  --python-version 3.12 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 --platform any \
  --only-binary=:all:
rm -f src/wheels/cocotbext_pcie-*.whl
SETUPTOOLS_USE_DISTUTILS=local python3 -m pip wheel -q --no-deps --use-pep517 src/cocotbext-pcie -w src/wheels
echo "[fetch_sources] wheels: $(ls src/wheels | wc -l) files in src/wheels"
