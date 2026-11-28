#!/usr/bin/env bash
# Copy the launcher gate's separately published game packages into this registry's static tree.
set -euo pipefail
cd "$(dirname "$0")/.."
source=${1:-../launcher/artifacts/game-modules}
[ -d "$source" ] || {
  printf 'stage-packages: no package directory at %s\n' "$source" >&2
  exit 1
}
mkdir -p packages
rm -f packages/*.tar.gz
count=0
for archive in "$source"/*.tar.gz; do
  [ -f "$archive" ] || continue
  cp "$archive" packages/
  count=$((count + 1))
done
[ "$count" -gt 0 ] || {
  printf 'stage-packages: no .tar.gz packages in %s\n' "$source" >&2
  exit 1
}
printf 'stage-packages: staged %s archive(s) in packages/\n' "$count"
