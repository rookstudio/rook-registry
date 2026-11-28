#!/usr/bin/env bash
# Generate and sign registry.json with an ECDSA P-256 private key. The key stays outside git.
set -euo pipefail
cd "$(dirname "$0")/.."
key=${1:-}
[ -f "$key" ] && grep -q 'PRIVATE KEY' "$key" || {
  printf 'Usage: %s /secure/registry-private.pem\n' "$0" >&2
  exit 1
}
shift
./scripts/build-registry.py --key "$key" "$@"
