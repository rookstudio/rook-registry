#!/usr/bin/env bash
# Offline gate for the registry sources.
#
# Validates every registries/*/source.json and modules/*.json, checks that staged archives exist
# when a packages/ directory is present, and builds every child registry unsigned into a temporary
# copy with scripts/build-registry.py. The tracked tree is never rewritten, and the gate needs
# neither the release key nor network access.
set -euo pipefail
cd "$(dirname "$0")/.."

failed=0
warn() { printf 'gate: warning: %s\n' "$*" >&2; }
fail() { printf 'gate: error: %s\n' "$*" >&2; failed=1; }

command -v jq >/dev/null || { printf 'gate: jq is required\n' >&2; exit 1; }
command -v python3 >/dev/null || { printf 'gate: python3 is required\n' >&2; exit 1; }

issued_at=2026-01-01T00:00:00Z
expires_days=90
work=$(mktemp -d "${TMPDIR:-/tmp}/rook-registry-gate.XXXXXX")
trap 'rm -rf "$work"' EXIT

shopt -s nullglob
sources=(registries/*/source.json)
[ "${#sources[@]}" -gt 0 ] || {
  printf 'gate: no registries/*/source.json found\n' >&2
  exit 1
}

declare -A skip_build=()
declare -A seen=()

for source_path in "${sources[@]}"; do
  registry_dir=${source_path%/source.json}
  registry_dir=${registry_dir#registries/}

  if ! jq -e '
    (.id | type == "string" and length > 0) and
    (.displayName | type == "string" and length > 0) and
    (.publisher | type == "string" and length > 0)
  ' "$source_path" >/dev/null; then
    fail "$source_path: id, displayName and publisher are required strings"
    continue
  fi

  source_id=$(jq -r '.id' "$source_path")
  [ "$source_id" = "$registry_dir" ] ||
    fail "$source_path: id '$source_id' does not match directory '$registry_dir'"

  if [ "$(jq -r '.external // false' "$source_path")" = true ]; then
    [ -n "$(jq -r '.url // empty' "$source_path")" ] ||
      fail "$source_path: external registry needs a url"
    skip_build[$registry_dir]=external
  elif [ "$(jq -r '.enabled // true' "$source_path")" != true ]; then
    skip_build[$registry_dir]=disabled
  elif [ ! -d "registries/$registry_dir/packages" ]; then
    skip_build[$registry_dir]=packages
    warn "registries/$registry_dir: packages/ is not staged; archive and child build checks skipped"
  fi
done

for module in registries/*/modules/*.json; do
  registry_dir=$(basename "$(dirname "$(dirname "$module")")")

  if ! jq -e '
    (.id | type == "string" and length > 0) and
    (.version | type == "string" and test("^[0-9]+\\.[0-9]+\\.[0-9]+(-[0-9A-Za-z.-]+)?$")) and
    (.kind == "game" or .kind == "extension") and
    (.package | type == "object") and
    (.package.url | type == "string" and length > 0) and
    (.minHostApi | type == "number" and . >= 1 and . == floor)
  ' "$module" >/dev/null; then
    fail "$module: id, version, kind, package.url and minHostApi are required and must be valid"
    continue
  fi

  module_id=$(jq -r '.id' "$module")
  module_version=$(jq -r '.version' "$module")
  key="$registry_dir/$module_id@$module_version"
  if [ -n "${seen[$key]:-}" ]; then
    fail "$module: duplicate $module_id@$module_version in registries/$registry_dir"
  else
    seen[$key]=$module
  fi

  package_url=$(jq -r '.package.url' "$module")
  case "$package_url" in
    http://*|https://*|file://*) continue ;;
  esac

  if [ -d "registries/$registry_dir/packages" ]; then
    [ -f "registries/$registry_dir/$package_url" ] ||
      fail "$module: archive registries/$registry_dir/$package_url is missing"
  fi
done

for source_path in "${sources[@]}"; do
  registry_dir=${source_path%/source.json}
  registry_dir=${registry_dir#registries/}

  case "${skip_build[$registry_dir]:-}" in
    external|disabled|packages) continue ;;
  esac

  stage="$work/$registry_dir"
  mkdir -p "$stage"
  cp -a "registries/$registry_dir/source.json" "$stage/source.json"
  if [ -d "registries/$registry_dir/modules" ]; then
    cp -a "registries/$registry_dir/modules" "$stage/modules"
  fi
  if [ -d "registries/$registry_dir/packages" ]; then
    cp -a "registries/$registry_dir/packages" "$stage/packages"
  fi

  registry_name=$(jq -r '.registryName // empty' "$source_path")
  if [ -z "$registry_name" ]; then
    registry_name="$(jq -r '.displayName' "$source_path") module registry"
  fi

  if ! python3 scripts/build-registry.py --dir "$stage" \
      --name "$registry_name" --issued-at "$issued_at" --expires-days "$expires_days" \
      --out registry.json >/dev/null; then
    fail "registries/$registry_dir: child registry build failed"
  fi
done

# One canonicalizer across publishers and the release registry. Compare the sibling copies when
# the workspace has them; a standalone checkout still gates its own sources.
for sibling in ../rook-games ../rook-modules; do
  [ -f "$sibling/scripts/build-registry.py" ] || continue
  cmp -s scripts/build-registry.py "$sibling/scripts/build-registry.py" ||
    fail "$sibling/scripts/build-registry.py differs from the registry canonicalizer"
done

if [ "$failed" -ne 0 ]; then
  printf 'REGISTRY GATE RED\n' >&2
  exit 1
fi
printf 'REGISTRY GATE GREEN\n'
