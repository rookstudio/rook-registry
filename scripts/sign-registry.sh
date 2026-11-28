#!/usr/bin/env bash
# Backwards-compatible entry point: build and sign the complete registry set.
set -euo pipefail
cd "$(dirname "$0")/.."
exec ./scripts/sign-registry-set.sh "$@"
