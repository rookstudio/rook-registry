#!/usr/bin/env bash
# Verify every staged child registry with the launcher's native publication gate.
#
# This is the mandatory pre-release check: the launcher reads each modules/*.json entry, hashes the
# exact archive, extracts it with the confined archive policy, checks the manifest id/version/kind/
# host API/dependencies, inspects every managed DLL for the contract major, rejects host-owned
# assemblies and build metadata, verifies provenance and (unless --allow-unsigned is explicit)
# requires a version-3 publisher signature. No module code is loaded.
set -euo pipefail
cd "$(dirname "$0")/.."

usage() {
  cat >&2 <<'USAGE'
Usage: scripts/verify-packages.sh [--rl PATH] [--trust-key PEM] [--allow-unsigned] [--require-all]

  --rl PATH          Contract-3 launcher with `module registry check` (or RL_BINARY).
  --trust-key PEM    Publisher public key; defaults to keys/official-module-public.pem.
  --allow-unsigned   Accept unsigned packages for a local draft; never use for a release.
  --require-all      Fail when an enabled local registry has no packages/ directory.
USAGE
}

rl="${RL_BINARY:-}"
key="keys/official-module-public.pem"
allow_unsigned=0
require_all=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --rl)
      [ "$#" -ge 2 ] || { usage; exit 2; }
      rl="$2"; shift 2 ;;
    --trust-key)
      [ "$#" -ge 2 ] || { usage; exit 2; }
      key="$2"; shift 2 ;;
    --allow-unsigned) allow_unsigned=1; shift ;;
    --require-all) require_all=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'verify-packages: unknown argument %s\n' "$1" >&2; usage; exit 2 ;;
  esac
done

if [ -n "$rl" ] && [ ! -x "$rl" ]; then
  printf 'verify-packages: RL_BINARY %s is not executable; resolving another launcher\n' "$rl" >&2
  rl=""
fi
if [ -z "$rl" ]; then
  if command -v rl >/dev/null 2>&1; then
    rl="$(command -v rl)"
  elif [ -x ../rook/artifacts/rl-publish/rl ]; then
    rl=../rook/artifacts/rl-publish/rl
  elif [ -x ../../rook/artifacts/rl-publish/rl ]; then
    rl=../../rook/artifacts/rl-publish/rl
  fi
fi
[ -n "$rl" ] && [ -x "$rl" ] || {
  printf 'verify-packages: no rl with `module registry check`; build the launcher or pass --rl/RL_BINARY\n' >&2
  exit 1
}
"$rl" module registry check --help >/dev/null 2>&1 || {
  printf 'verify-packages: %s does not provide `module registry check`; use a current launcher build\n' "$rl" >&2
  exit 1
}
command -v jq >/dev/null || {
  printf 'verify-packages: jq is required\n' >&2
  exit 1
}

if [ "$allow_unsigned" -eq 0 ]; then
  [ -f "$key" ] || {
    printf 'verify-packages: publisher key %s is missing\n' "$key" >&2
    exit 1
  }
fi

checked=0
for dir in registries/*/; do
  [ -f "$dir/source.json" ] || continue
  if ! jq -e '
    ((has("developerOnly") | not) or (.developerOnly | type == "boolean"))
    and ((has("channel") | not) or (.channel == "developer"))
    and (
      (has("developerOnly") and .developerOnly)
      == (has("channel") and (.channel == "developer"))
    )
    and (
      ((has("channel") and (.channel == "developer")) | not)
      or (.enabled == false)
    )
  ' "$dir/source.json" >/dev/null; then
    printf 'verify-packages: %s has an invalid developer-only channel pairing\n' \
      "$dir/source.json" >&2
    exit 1
  fi
  if [ "$(jq -r '.external // false' "$dir/source.json")" = true ] \
      || [ "$(jq -r '.enabled != false' "$dir/source.json")" != true ] \
      || [ "$(jq -r '.developerOnly == true or .channel == "developer"' "$dir/source.json")" = true ]; then
    continue
  fi

  if [ ! -d "$dir/packages" ]; then
    if [ "$require_all" -eq 1 ]; then
      printf 'verify-packages: %s has no staged packages/\n' "$dir" >&2
      exit 1
    fi
    printf 'verify-packages: %s has no packages/; skipped\n' "$dir" >&2
    continue
  fi
  if [ -z "$(find "$dir/packages" -maxdepth 1 -type f -name '*.tar.gz' -print -quit)" ]; then
    if [ "$require_all" -eq 1 ]; then
      printf 'verify-packages: %s has an empty packages/ directory\n' "$dir" >&2
      exit 1
    fi
    continue
  fi

  args=(--no-color module registry check "$dir")
  if [ "$allow_unsigned" -eq 1 ]; then
    args+=(--allow-unsigned)
    # A present signature is still verified. Passing the key keeps a signed community package
    # valid in a structural gate; a missing key only permits the unsigned draft.
    if [ -f "$key" ]; then
      args+=(--trust-key "$key")
    fi
  else
    args+=(--trust-key "$key")
  fi
  if ! "$rl" "${args[@]}"; then
    printf 'verify-packages: %s failed the publication gate\n' "$dir" >&2
    exit 1
  fi
  checked=$((checked + 1))
done

printf 'verify-packages: checked %s registry package set(s)\n' "$checked"
