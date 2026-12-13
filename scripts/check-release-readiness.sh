#!/usr/bin/env bash
# Offline release-readiness gate: the tracked-tree gate plus the metadata quality audit.
#
# Runs scripts/gate.sh (which never rewrites tracked files and needs no private key) and
# scripts/check-quality.py, including the quality script's negative self-test. It never signs,
# publishes or touches the network. Prints one RELEASE READINESS line and exits non-zero when
# either step fails.
set -euo pipefail
cd "$(dirname "$0")/.."

# The native package gate needs a launcher. Prefer a workspace publish build, then PATH, so a
# local readiness run uses the launcher built beside this checkout; an explicit RL_BINARY always
# wins.
if [ -z "${RL_BINARY:-}" ]; then
  if [ -x ../rook/artifacts/rl-publish/rl ]; then
    RL_BINARY=../rook/artifacts/rl-publish/rl
  elif [ -x ../../rook/artifacts/rl-publish/rl ]; then
    RL_BINARY=../../rook/artifacts/rl-publish/rl
  elif command -v rl >/dev/null 2>&1; then
    RL_BINARY="$(command -v rl)"
  fi
  if [ -n "${RL_BINARY:-}" ]; then
    export RL_BINARY
    printf 'readiness: using RL_BINARY=%s\n' "$RL_BINARY"
  fi
fi

status=0
if ! ./scripts/gate.sh; then
  status=1
fi
if ! python3 scripts/check-quality.py; then
  status=1
fi
if ! python3 scripts/check-quality.py --self-test; then
  status=1
fi

if [ "$status" -ne 0 ]; then
  printf 'RELEASE READINESS RED\n' >&2
  exit 1
fi
printf 'RELEASE READINESS GREEN\n'
