#!/usr/bin/env bash
# Build and sign every per-publisher registry plus the root index. The key stays outside git.
set -euo pipefail
cd "$(dirname "$0")/.."
key=${1:-}
[ -n "$key" ] && [ -f "$key" ] && grep -q 'PRIVATE KEY' "$key" || {
  printf 'Usage: %s /secure/registry-private.pem [build-registry-set args]\n' "$0" >&2
  exit 1
}
shift
./scripts/build-registry-set.py --key "$key" "$@"
