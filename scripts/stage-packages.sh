#!/usr/bin/env bash
# Distribute module archives from a build output into the per-publisher registry directories.
#
# The archive's first path segment is its module id. A registry directory named after the id wins;
# otherwise the directory whose modules/*.json declares that id receives it, so a multi-module
# publisher such as the account providers needs no extra case here. Unknown ids are reported and
# left alone, so a new game needs one source.json rather than a hardcoded case.
#
# After copying an archive, its module.json must agree with the central entry. A version bump
# fails by default; pass --update to rewrite the entry's version and package.url from the archive
# manifest while keeping every other field.
set -euo pipefail
cd "$(dirname "$0")/.."

usage() {
  printf 'Usage: %s [--update] <package-directory>  (for example ../rook-games/games/minecraft/artifacts/modules)\n' "$0" >&2
}

update=0
source=
for arg in "$@"; do
  case "$arg" in
    --update) update=1 ;;
    -h|--help) usage; exit 0 ;;
    -*) printf 'stage-packages: unknown option %s\n' "$arg" >&2; usage; exit 2 ;;
    *)
      [ -z "$source" ] || { usage; exit 2; }
      source=$arg
      ;;
  esac
done
[ -n "$source" ] || { usage; exit 1; }
[ -d "$source" ] || {
  printf 'stage-packages: no package directory at %s\n' "$source" >&2
  exit 1
}
command -v jq >/dev/null || {
  printf 'stage-packages: jq is required\n' >&2
  exit 1
}

workdir=$(mktemp -d "${TMPDIR:-/tmp}/rook-stage-packages.XXXXXX")
tmp_package=""
tmp_entry=""
cleanup() {
  [ -z "$tmp_package" ] || rm -f -- "$tmp_package"
  [ -z "$tmp_entry" ] || rm -f -- "$tmp_entry"
  rm -rf -- "$workdir"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

registry_is_active() {
  local dir=$1 source id
  source="$dir/source.json"
  [ -f "$source" ] || return 1
  jq -e '.tier == "official" and (.external // false) == false' "$source" >/dev/null || return 1
  [ "$(jq -r '.enabled != false' "$source")" = true ] || return 1
  [ "$(jq -r '.developerOnly == true' "$source")" != true ] || return 1
  [ "$(jq -r '.channel // empty' "$source")" != developer ] || return 1
  id=$(jq -r '.id // empty' "$source")
  [ "$id" != dev ] || return 1
  [ "$(basename "$dir")" != dev ] || return 1
}

registry_for() {
  local module_id=$1 dir manifest
  if [ -f "registries/$module_id/source.json" ]; then
    if ! registry_is_active "registries/$module_id"; then
      printf 'stage-packages: registry %s is not an active local official source; skipping %s\n' \
        "$module_id" "$module_id" >&2
      return 1
    fi
    printf '%s\n' "$module_id"
    return 0
  fi
  for dir in registries/*/; do
    [ -f "$dir/source.json" ] || continue
    registry_is_active "${dir%/}" || continue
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

module_is_excluded() {
  local module_id=$1 dir manifest
  [ -n "$module_id" ] || return 1
  if [ -f "registries/$module_id/source.json" ] && ! registry_is_active "registries/$module_id"; then
    return 0
  fi
  for dir in registries/*/; do
    [ -f "$dir/source.json" ] || continue
    registry_is_active "${dir%/}" && continue
    for manifest in "$dir"modules/*.json; do
      [ -f "$manifest" ] || continue
      if [ "$(jq -r '.id // empty' "$manifest")" = "$module_id" ]; then
        return 0
      fi
    done
  done
  return 1
}

# Rewrite only version and package.url, preserving field order and the rest of the entry.
update_entry() {
  local entry=$1 version=$2 url=$3
  tmp_entry=$(mktemp "$(dirname "$entry")/.$(basename "$entry").XXXXXX") || return 1
  if ! jq --indent 2 --arg version "$version" --arg url "$url" \
      '.version = $version | .package.url = $url' "$entry" >"$tmp_entry"; then
    rm -f -- "$tmp_entry"
    tmp_entry=""
    return 1
  fi
  if ! mv -- "$tmp_entry" "$entry"; then
    rm -f -- "$tmp_entry"
    tmp_entry=""
    return 1
  fi
  tmp_entry=""
}

count=0
skipped=0
excluded=0
for archive in "$source"/*.tar.gz; do
  [ -f "$archive" ] || continue
  id=$(tar -tzf "$archive" | sed -n '1s#/.*##p')
  registry=$(registry_for "${id:-}") || registry=""
  if [ -z "$id" ] || [ -z "$registry" ]; then
    if module_is_excluded "${id:-}"; then
      excluded=$((excluded + 1))
    fi
    printf 'stage-packages: no registry for %s (%s), skipped\n' "${id:-unknown}" "$archive" >&2
    skipped=$((skipped + 1))
    continue
  fi

  entry="registries/$registry/modules/$id.json"
  [ -f "$entry" ] || {
    printf 'stage-packages: %s has no central entry at %s\n' "$archive" "$entry" >&2
    exit 1
  }

  archive_manifest="$workdir/manifest.json"
  if ! tar -xOzf "$archive" "$id/module.json" >"$archive_manifest"; then
    printf 'stage-packages: %s has no %s/module.json\n' "$archive" "$id" >&2
    exit 1
  fi
  archive_id=$(jq -r '.id // empty' "$archive_manifest")
  archive_version=$(jq -r '.version // empty' "$archive_manifest")
  archive_url=$(jq -r '.package.url // empty' "$archive_manifest")

  [ "$archive_id" = "$id" ] || {
    printf 'stage-packages: %s declares id %s, expected %s\n' \
      "$archive" "${archive_id:-unknown}" "$id" >&2
    exit 1
  }
  [ -n "$archive_version" ] || {
    printf 'stage-packages: %s/module.json has no version\n' "$id" >&2
    exit 1
  }

  entry_id=$(jq -r '.id // empty' "$entry")
  entry_version=$(jq -r '.version // empty' "$entry")
  [ "$entry_id" = "$id" ] || {
    printf 'stage-packages: %s declares id %s, expected %s\n' \
      "$entry" "${entry_id:-unknown}" "$id" >&2
    exit 1
  }

  update_needed=0
  new_url=""
  if [ "$archive_version" != "$entry_version" ]; then
    if [ "$update" -eq 1 ]; then
      update_needed=1
      new_url=${archive_url:-packages/$(basename "$archive")}
    else
      printf 'stage-packages: version mismatch for %s: archive %s, registry %s; rerun with --update\n' \
        "$id" "$archive_version" "$entry_version" >&2
      exit 1
    fi
  fi

  dest_dir="registries/$registry/packages"
  mkdir -p "$dest_dir"
  tmp_package=$(mktemp "$dest_dir/.$(basename "$archive").XXXXXX")
  if ! cp -- "$archive" "$tmp_package"; then
    printf 'stage-packages: failed to copy %s\n' "$archive" >&2
    exit 1
  fi
  if [ "$update_needed" -eq 1 ]; then
    update_entry "$entry" "$archive_version" "$new_url" || {
      printf 'stage-packages: failed to update %s\n' "$entry" >&2
      exit 1
    }
    printf 'stage-packages: updated %s from %s to %s\n' \
      "$entry" "$entry_version" "$archive_version"
  fi
  mv -- "$tmp_package" "$dest_dir/$(basename "$archive")"
  tmp_package=""
  count=$((count + 1))
done

if [ "$count" -eq 0 ]; then
  if [ "$excluded" -gt 0 ] && [ "$skipped" -eq "$excluded" ]; then
    printf 'stage-packages: staged 0 archive(s), skipped %s excluded archive(s)\n' "$excluded"
    exit 0
  fi
  printf 'stage-packages: no matching .tar.gz packages in %s\n' "$source" >&2
  exit 1
fi
printf 'stage-packages: staged %s archive(s), skipped %s\n' "$count" "$skipped"
