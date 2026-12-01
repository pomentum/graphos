#!/usr/bin/env bash
# Scan the whole git history for secrets with gitleaks (CI runs this too).
#
# Runs a pinned gitleaks image offline, on a read-only mount of the checkout, and
# redacts what it finds. A known false positive goes into .gitleaksignore with a
# comment that says why. Needs Docker and a full clone (`fetch-depth: 0` in CI).
#
# Usage:
#   scripts/check-secrets.sh                 → scan every commit reachable from any ref
#   scripts/check-secrets.sh --log-opts=HEAD → only what HEAD reaches (any gitleaks flag)

set -euo pipefail

IMAGE="ghcr.io/gitleaks/gitleaks@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f"  # v8.30.1

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# git-bash on Windows: docker needs the Windows form of the path.
MOUNT="$(cd "$ROOT" && (pwd -W 2>/dev/null || pwd))"

if [[ -f "$ROOT/.git" ]]; then
    echo "!! $ROOT is a git worktree (.git is a file): the scan needs the repository itself." >&2
    echo "   Run it from the main checkout, or from a clone." >&2
    exit 2
fi

ARGS=("$@")
if (( ${#ARGS[@]} == 0 )); then
    ARGS=(--log-opts="--all")
fi

OUT="$(mktemp)"
trap 'rm -f "$OUT"' EXIT

# --network none: nothing is sent anywhere. safe.directory: the mount belongs to
# another user inside the container. MSYS_NO_PATHCONV: git-bash must not rewrite /repo.
set +e
MSYS_NO_PATHCONV=1 docker run --rm --network none \
    -v "$MOUNT:/repo:ro" \
    -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/repo \
    "$IMAGE" git /repo --redact --no-banner "${ARGS[@]}" 2>&1 | tee "$OUT"
status=${PIPESTATUS[0]}
set -e

# A scan that read nothing (a shallow clone, a bad mount) must not count as a pass.
if [[ $status -eq 0 ]] && ! grep -Eq '[1-9][0-9]* commits scanned' "$OUT"; then
    echo "!! gitleaks scanned no commits: is this a full clone?" >&2
    exit 1
fi
exit "$status"
