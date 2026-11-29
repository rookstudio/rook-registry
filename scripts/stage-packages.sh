#!/usr/bin/env bash
# Distribute module archives from a build output into the per-publisher registry directories.
#
# The archive's first path segment is its module id. A registry directory named after the id wins;
# otherwise the directory whose modules/*.json declares that id receives it, so a multi-module
# publisher such as the account providers needs no extra case here. Unknown ids are reported and
# left alone, so a new game needs one source.json rather than a hardcoded case.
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
command -v jq >/dev/null || {
  printf 'stage-packages: jq is required\n' >&2
  exit 1
}

registry_for() {
  local module_id=$1 dir manifest
  if [ -f "registries/$module_id/source.json" ]; then
    printf '%s\n' "$module_id"
    return 0
  fi
  for dir in registries/*/; do
    [ -f "$dir/source.json" ] || continue
    for manifest in "$dir"modules/*.json; do
      [ -f "$manifest" ] || continue
      if [ "$(jq -r '.id // empty' "$manifest")" = "$module_id" ]; then
        basename "$dir"
        return 0
      fi
    done
  done
  return 1
}

count=0
skipped=0
for archive in "$source"/*.tar.gz; do
  [ -f "$archive" ] || continue
  id=$(tar -tzf "$archive" | sed -n '1s#/.*##p')
  registry=$(registry_for "${id:-}") || registry=""
  if [ -z "$id" ] || [ -z "$registry" ]; then
    printf 'stage-packages: no registry for %s (%s), skipped\n' "${id:-unknown}" "$archive" >&2
    skipped=$((skipped + 1))
    continue
  fi
  mkdir -p "registries/$registry/packages"
  cp "$archive" "registries/$registry/packages/"
  count=$((count + 1))
done

[ "$count" -gt 0 ] || {
  printf 'stage-packages: no matching .tar.gz packages in %s\n' "$source" >&2
  exit 1
}
printf 'stage-packages: staged %s archive(s), skipped %s\n' "$count" "$skipped"
