#!/usr/bin/env bash
# Build and publish the official registry: module archives become immutable GitHub release
# assets, while the index, revocations, relay directory and relay revocation feed are published
# to the static `registry` branch. The launcher reads those documents over a plain CDN; it never
# calls the GitHub API.
#
# Usage: scripts/release-registry.sh <tag> [--key PEM] [--public-key PEM]
#          [--relay-key PEM] [--relay-public-key PEM] [--repo owner/name] [--branch NAME]
# Packages must already be staged under registries/*/packages/. The relay directory and relay
# revocation feed are built from relays/source.json and relays/revoked.json and signed with the
# registry key unless --relay-key overrides it; a missing source skips that document with a
# warning.
set -euo pipefail
cd "$(dirname "$0")/.."

tag=${1:-}
[ -n "$tag" ] || {
  printf 'Usage: %s <tag> [--key PEM] [--public-key PEM] [--relay-key PEM] [--relay-public-key PEM] [--repo owner/name] [--branch NAME]\n' "$0" >&2
  exit 2
}
shift

key=""
public_key="keys/official-registry-public.pem"
relay_key=""
relay_public_key=""
revocation_public_key="keys/official-revocation-public.pem"
repo="rookstudio/rook-registry"
branch="registry"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --key)
      [ "$#" -ge 2 ] || { printf 'release-registry: --key needs a path\n' >&2; exit 2; }
      key="$2"
      shift 2
      ;;
    --public-key)
      [ "$#" -ge 2 ] || { printf 'release-registry: --public-key needs a path\n' >&2; exit 2; }
      public_key="$2"
      shift 2
      ;;
    --relay-key)
      [ "$#" -ge 2 ] || { printf 'release-registry: --relay-key needs a path\n' >&2; exit 2; }
      relay_key="$2"
      shift 2
      ;;
    --relay-public-key)
      [ "$#" -ge 2 ] || { printf 'release-registry: --relay-public-key needs a path\n' >&2; exit 2; }
      relay_public_key="$2"
      shift 2
      ;;
    --repo)
      [ "$#" -ge 2 ] || { printf 'release-registry: --repo needs owner/name\n' >&2; exit 2; }
      repo="$2"
      shift 2
      ;;
    --branch)
      [ "$#" -ge 2 ] || { printf 'release-registry: --branch needs a name\n' >&2; exit 2; }
      branch="$2"
      shift 2
      ;;
    *)
      printf 'release-registry: unknown argument %s\n' "$1" >&2
      exit 2
      ;;
  esac
done

[ -n "$relay_key" ] || relay_key="$key"
[ -n "$relay_public_key" ] || relay_public_key="$public_key"

relay_scratch=""
worktree=""
cleanup() {
  [ -z "$worktree" ] || {
    git worktree remove --force "$worktree" >/dev/null 2>&1 || rm -rf "$worktree"
  }
  [ -z "$relay_scratch" ] || rm -rf "$relay_scratch"
}
trap cleanup EXIT

command -v gh >/dev/null || { printf 'release-registry: gh is required\n' >&2; exit 1; }
command -v python3 >/dev/null || { printf 'release-registry: python3 is required\n' >&2; exit 1; }
command -v openssl >/dev/null || { printf 'release-registry: openssl is required\n' >&2; exit 1; }

if [ -n "$key" ]; then
  [ -f "$key" ] && grep -q 'PRIVATE KEY' "$key" || {
    printf 'release-registry: %s is not a private key\n' "$key" >&2
    exit 1
  }
  [ -f "$public_key" ] || {
    printf 'release-registry: public key %s is missing\n' "$public_key" >&2
    exit 1
  }
  expected=$(openssl pkey -pubin -in "$public_key" -outform DER | sha256sum | cut -d' ' -f1)
  actual=$(openssl pkey -in "$key" -pubout 2>/dev/null | openssl pkey -pubin -outform DER | sha256sum | cut -d' ' -f1)
  [ "$expected" = "$actual" ] || {
    printf 'release-registry: %s does not match %s\n' "$key" "$public_key" >&2
    exit 1
  }
else
  printf 'release-registry: no --key; publishing unsigned documents\n' >&2
fi
[ -f revocations.json ] || {
  printf 'release-registry: revocations.json is required for a published registry\n' >&2
  exit 1
}
[ -f "$revocation_public_key" ] || {
  printf 'release-registry: revocation public key %s is missing\n' "$revocation_public_key" >&2
  exit 1
}
if ! python3 - revocations.json "$revocation_public_key" <<'PY'
import base64
import json
import os
import subprocess
import sys
import tempfile

path, public_key = sys.argv[1:3]
document = json.load(open(path))
canonical = (
    f"{document['kind']}\n{document['schemaVersion']}\n"
    f"{document['issuedAt']}\n{document['expiresAt']}\n"
).encode()
with tempfile.NamedTemporaryFile(delete=False) as handle:
    handle.write(canonical)
    canonical_path = handle.name
with tempfile.NamedTemporaryFile(delete=False) as handle:
    handle.write(base64.b64decode(document["signature"]))
    signature_path = handle.name
try:
    result = subprocess.run(
        ["openssl", "dgst", "-sha256", "-verify", public_key,
         "-signature", signature_path, canonical_path],
        capture_output=True,
    )
    if result.returncode != 0:
        sys.exit(1)
finally:
    os.unlink(canonical_path)
    os.unlink(signature_path)
PY
then
  printf 'release-registry: revocations.json failed signature verification\n' >&2
  exit 1
fi

# Build the relay directory and revocation feed before any upload so a bad source or signature
# never creates a release. Both sources are optional: a checkout without either still publishes
# the registry documents, with a warning.
relay_document=""
relay_revocations=""
if [ -f relays/source.json ] || [ -f relays/revoked.json ]; then
  relay_scratch=$(mktemp -d "${TMPDIR:-/tmp}/rook-relay-directory.XXXXXX")
  if [ -n "$relay_key" ]; then
    [ -f "$relay_key" ] && grep -q 'PRIVATE KEY' "$relay_key" || {
      printf 'release-registry: %s is not a relay private key\n' "$relay_key" >&2
      exit 1
    }
    [ -f "$relay_public_key" ] || {
      printf 'release-registry: relay public key %s is missing\n' "$relay_public_key" >&2
      exit 1
    }
  fi
fi

if [ -f relays/source.json ]; then
  relay_document="$relay_scratch/relays.json"
  if [ -n "$relay_key" ]; then
    relay_build=(--source relays/source.json --out "$relay_document"
      --key "$relay_key" --public-key "$relay_public_key")
  else
    printf 'release-registry: no relay key; publishing an unsigned relay directory\n' >&2
    relay_build=(--source relays/source.json --out "$relay_document")
  fi
  python3 scripts/build-relay-directory.py "${relay_build[@]}"
else
  printf 'release-registry: warning: relays/source.json is absent; skipping the relay directory\n' >&2
fi

if [ -f relays/revoked.json ]; then
  relay_revocations="$relay_scratch/relay-revocations.json"
  if [ -n "$relay_key" ]; then
    revocation_build=(--source relays/revoked.json --out "$relay_revocations"
      --key "$relay_key" --public-key "$relay_public_key")
  else
    printf 'release-registry: no relay key; publishing an unsigned relay revocation feed\n' >&2
    revocation_build=(--source relays/revoked.json --out "$relay_revocations")
  fi
  python3 scripts/build-relay-revocations.py "${revocation_build[@]}"
else
  printf 'release-registry: warning: relays/revoked.json is absent; skipping the relay revocation feed\n' >&2
fi

assets=()
while IFS= read -r -d '' archive; do
  assets+=("$archive")
done < <(find registries -path '*/packages/*.tar.gz' -type f -print0 | sort -z)
[ "${#assets[@]}" -gt 0 ] || {
  printf 'release-registry: no staged packages under registries/*/packages\n' >&2
  exit 1
}

if gh release view "$tag" --repo "$repo" >/dev/null 2>&1; then
  printf 'release-registry: release %s already exists; publish a new tag so package bytes stay immutable\n' "$tag" >&2
  exit 1
fi

package_base="https://github.com/$repo/releases/download/$tag"
build=(--package-base-url "$package_base")
if [ -n "$key" ]; then
  build+=(--key "$key")
fi
./scripts/build-registry-set.py "${build[@]}"

gh release create "$tag" "${assets[@]}" --repo "$repo" \
  --title "Rook module registry $tag" \
  --notes "Module archives pinned by the official registry index."

# Publish only the documents, not the staged packages, so the branch stays small. An existing
# branch gains one commit; the first release creates it without rewriting another history.
worktree=$(mktemp -d)

if git fetch --quiet origin "$branch" 2>/dev/null; then
  git worktree add --detach "$worktree" FETCH_HEAD >/dev/null
else
  git worktree add --detach "$worktree" HEAD >/dev/null
  git -C "$worktree" checkout --orphan "$branch" >/dev/null 2>&1
fi

find "$worktree" -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +
cp index.json "$worktree/index.json"
if [ -f revocations.json ]; then
  cp revocations.json "$worktree/revocations.json"
fi
if [ -n "$relay_document" ]; then
  cp "$relay_document" "$worktree/relays.json"
fi
if [ -n "$relay_revocations" ]; then
  cp "$relay_revocations" "$worktree/relay-revocations.json"
fi
for registry in registries/*/registry.json; do
  [ -f "$registry" ] || continue
  id=$(basename "$(dirname "$registry")")
  mkdir -p "$worktree/registries/$id"
  cp "$registry" "$worktree/registries/$id/registry.json"
done

git -C "$worktree" add -A
if git -C "$worktree" diff --cached --quiet; then
  printf 'release-registry: registry branch already matches %s\n' "$tag"
else
  git -C "$worktree" commit -m "release: publish registry $tag" >/dev/null
  git -C "$worktree" push origin "HEAD:refs/heads/$branch"
fi

printf 'published %s registry\n' "$tag"
printf 'index: https://raw.githubusercontent.com/%s/%s/index.json\n' "$repo" "$branch"
printf 'mirror: https://cdn.jsdelivr.net/gh/%s@%s/index.json\n' "$repo" "$branch"
if [ -n "$relay_document" ]; then
  printf 'relays: https://raw.githubusercontent.com/%s/%s/relays.json\n' "$repo" "$branch"
  printf 'relay mirror: https://cdn.jsdelivr.net/gh/%s@%s/relays.json\n' "$repo" "$branch"
fi
if [ -n "$relay_revocations" ]; then
  printf 'relay revocations: https://raw.githubusercontent.com/%s/%s/relay-revocations.json\n' "$repo" "$branch"
  printf 'relay revocation mirror: https://cdn.jsdelivr.net/gh/%s@%s/relay-revocations.json\n' "$repo" "$branch"
fi
