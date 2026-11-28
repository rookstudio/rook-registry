#!/usr/bin/env bash
# Distribute module archives from a build output into the per-publisher registry directories.
#
# The archive's first path segment is its module id; the registry directory whose source id matches
# receives it. Unknown ids are reported and left alone, so a new game needs one source.json rather
# than a hardcoded case here.
set -euo pipefail
cd "$(dirname "$0")/.."
source=${1:-}
[ -n "$source" ] || {
  printf 'Usage: %s <package-directory>  (for example ../rook-games/games/minecraft/artifacts/modules)\n' "$0" >&2
  exit 1
}
[ -d "$source" ] || {
  printf 'stage-packages: no package directory at %s\n' "$source" >&2
  exit 1
}

count=0
skipped=0
for archive in "$source"/*.tar.gz; do
  [ -f "$archive" ] || continue
  id=$(tar -tzf "$archive" | sed -n '1s#/.*##p')
  if [ -z "$id" ] || [ ! -f "registries/$id/source.json" ]; then
    printf 'stage-packages: no registry for %s (%s), skipped\n' "${id:-unknown}" "$archive" >&2
    skipped=$((skipped + 1))
    continue
  fi
  mkdir -p "registries/$id/packages"
  cp "$archive" "registries/$id/packages/"
  count=$((count + 1))
done

[ "$count" -gt 0 ] || {
  printf 'stage-packages: no matching .tar.gz packages in %s\n' "$source" >&2
  exit 1
}
printf 'stage-packages: staged %s archive(s), skipped %s\n' "$count" "$skipped"
