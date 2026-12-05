#!/usr/bin/env bash
# Run the same checks as .github/workflows/ci.yml, locally, before merging.
#
#   scripts/premerge.sh              # check the current checkout
#   scripts/premerge.sh 142          # check PR #142 merged onto latest main
#   scripts/premerge.sh --no-frontend
#
# With a PR number it builds origin/main + the PR head in a throwaway git
# worktree, so what's tested is what main would look like after the merge,
# and your working tree is never touched.
#
# Needs: python deps from requirements.txt, node 20 + npm, and iverilog on PATH
# (some fast-lane tests need it). bubblewrap and terraform are optional: those
# checks are skipped, and the summary says so, when the binary is missing.
# Exit code is non-zero if any check that ran failed.
set -uo pipefail

RUN_FRONTEND=1
PR=""
for arg in "$@"; do
  case "$arg" in
    --no-frontend) RUN_FRONTEND=0 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) PR="$arg" ;;
  esac
done

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"
WT=""
cleanup() {
  if [ -n "$WT" ]; then
    cd "$ROOT" && git worktree remove --force "$WT" >/dev/null 2>&1
  fi
}
trap cleanup EXIT

if [ -n "$PR" ]; then
  echo "== Building origin/main + PR #$PR in a temporary worktree"
  git fetch -q origin main "pull/$PR/head:refs/premerge/pr-$PR" || exit 1
  WT="$(mktemp -d)/premerge-$PR"
  git worktree add -q --detach "$WT" origin/main || exit 1
  cd "$WT"
  if ! git -c user.name=premerge -c user.email=premerge@localhost \
       merge -q --no-edit "refs/premerge/pr-$PR"; then
    echo "FAIL: PR #$PR does not merge cleanly onto main"; exit 1
  fi
else
  # The suite rewrites tests/fixtures/ and this script restores it afterwards,
  # which would also wipe any uncommitted fixture edits of yours. Refuse instead.
  if [ -n "$(git status --porcelain -- tests/fixtures/)" ]; then
    echo "tests/fixtures/ has uncommitted changes; commit or stash them first"
    echo "(or pass a PR number to test in a throwaway worktree)."
    exit 1
  fi
fi

declare -a RESULTS
FAILED=0
step() {  # step "<name>" <command...>
  local name="$1"; shift
  echo; echo "== $name"
  local t0=$SECONDS
  if "$@"; then RESULTS+=("PASS  $name ($((SECONDS-t0))s)")
  else RESULTS+=("FAIL  $name ($((SECONDS-t0))s)"); FAILED=1; fi
}
skip() { RESULTS+=("SKIP  $1 ($2)"); }

export PYTHONPATH=.

# --- backend job ---
step "backend: fast unit tests" \
  python -m pytest -m 'not requires_eda and not slow and not requires_services' -q

if command -v bwrap >/dev/null && bwrap --unshare-all --ro-bind / / --proc /proc --dev /dev true 2>/dev/null; then
  step "backend: native sandbox (bwrap)" \
    env NATIVE_SANDBOX=bwrap python -m pytest -q tests/test_native_sandbox.py -rs
else
  skip "backend: native sandbox (bwrap)" "bwrap missing or user namespaces blocked"
fi

step "backend: stdcell bootstrap" bash -c \
  'python scripts/bootstrap_stdcells.py --workspace . --platform asap7 &&
   python scripts/bootstrap_stdcells.py --workspace . --platform sky130hd'
step "backend: post-synth smoke" python scripts/ci_postsynth_smoke.py

# Tests rewrite checked-in fixture workspaces; put them back (they were clean
# at start, checked above).
git checkout -- tests/fixtures/ 2>/dev/null

# --- frontend job ---
if [ "$RUN_FRONTEND" = 1 ]; then
  # Always a clean install from the tested lockfile, as CI does.
  step "frontend: npm ci" bash -c 'cd frontend && npm ci'
  step "frontend: vitest" bash -c 'cd frontend && npm run test'
  step "frontend: production build" bash -c 'cd frontend && npm run build'
else
  skip "frontend" "--no-frontend"
fi

# --- terraform-fmt job ---
if command -v terraform >/dev/null; then
  step "terraform fmt" terraform -chdir=deploy/terraform fmt -check -recursive
else
  skip "terraform fmt" "terraform not installed"
fi

echo; echo "== Summary${PR:+ (PR #$PR merged onto main)}"
printf '%s\n' "${RESULTS[@]}"
exit $FAILED
