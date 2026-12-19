#!/usr/bin/env bash
# Build and publish the official registry: module archives become immutable GitHub release
# assets, while the index, revocations, relay directory and relay revocation feed are published
# to the static `registry` branch. The launcher reads those documents over a plain CDN; it never
# calls the GitHub API.
#
# Usage: scripts/release-registry.sh <tag> [--key PEM] [--public-key PEM]
#          [--relay-key PEM] [--relay-public-key PEM] [--repo owner/name] [--branch NAME]
#          [--pack-feed PIN] [--pack-feed-dir DIR] [--pack-feed-repo owner/name]
# Packages must already be staged under registries/*/packages/. The relay directory and relay
# revocation feed are built from relays/source.json and relays/revoked.json and signed with the
# registry key unless --relay-key overrides it; a missing source skips that document with a
# warning.
#
# The recipe-pack feed is signed pack data, not a package kind. A tagged release imports it from
# the immutable modules release asset named by --pack-feed (default feeds/recipes.json), verifies
# the archive digest, the feed signature and every pack digest, and copies the feed to
# recipe-packs/ on the registry branch. --pack-feed-dir imports an already extracted feed for an
# offline or manual release.
set -euo pipefail
cd "$(dirname "$0")/.."

tag=${1:-}
[ -n "$tag" ] || {
  printf 'Usage: %s <tag> [--key PEM] [--public-key PEM] [--relay-key PEM] [--relay-public-key PEM] [--repo owner/name] [--branch NAME] [--pack-feed PIN] [--pack-feed-dir DIR] [--pack-feed-repo owner/name]\n' "$0" >&2
  exit 2
}
shift

key=""
public_key="keys/official-registry-public.pem"
relay_key=""
relay_public_key=""
revocation_public_key="keys/official-revocation-public.pem"
pack_public_key="keys/official-module-public.pem"
pack_feed="feeds/recipes.json"
pack_feed_given=0
pack_feed_dir=""
pack_feed_repo="rookstudio/rook-modules"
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
    --pack-feed)
      [ "$#" -ge 2 ] || { printf 'release-registry: --pack-feed needs a pin path\n' >&2; exit 2; }
      pack_feed="$2"
      pack_feed_given=1
      shift 2
      ;;
    --pack-feed-dir)
      [ "$#" -ge 2 ] || { printf 'release-registry: --pack-feed-dir needs a feed directory\n' >&2; exit 2; }
      pack_feed_dir="$2"
      shift 2
      ;;
    --pack-feed-repo)
      [ "$#" -ge 2 ] || { printf 'release-registry: --pack-feed-repo needs owner/name\n' >&2; exit 2; }
      pack_feed_repo="$2"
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
feed_scratch=""
previous_scratch=""
worktree=""
cleanup() {
  [ -z "$worktree" ] || {
    git worktree remove --force "$worktree" >/dev/null 2>&1 || rm -rf "$worktree"
  }
  [ -z "$relay_scratch" ] || rm -rf "$relay_scratch"
  [ -z "$feed_scratch" ] || rm -rf "$feed_scratch"
  [ -z "$previous_scratch" ] || rm -rf "$previous_scratch"
}
trap cleanup EXIT

command -v gh >/dev/null || { printf 'release-registry: gh is required\n' >&2; exit 1; }
command -v curl >/dev/null || { printf 'release-registry: curl is required\n' >&2; exit 1; }
command -v python3 >/dev/null || { printf 'release-registry: python3 is required\n' >&2; exit 1; }
command -v openssl >/dev/null || { printf 'release-registry: openssl is required\n' >&2; exit 1; }
command -v tar >/dev/null || { printf 'release-registry: tar is required\n' >&2; exit 1; }

verify_official_key() {
  local role=$1 path=$2 expected=$3 actual
  [ -f "$path" ] || {
    printf 'release-registry: official %s public key %s is missing\n' "$role" "$path" >&2
    exit 1
  }
  if ! actual=$(openssl pkey -pubin -in "$path" -pubout 2>/dev/null \
      | sha256sum | cut -d' ' -f1); then
    printf 'release-registry: official %s public key %s could not be normalized\n' \
      "$role" "$path" >&2
    exit 1
  fi
  [ "$actual" = "$expected" ] || {
    printf 'release-registry: official %s public key %s has sha256 %s, expected %s\n' \
      "$role" "$path" "$actual" "$expected" >&2
    exit 1
  }
}

# The release tree is untrusted input until the official public keys match their published
# fingerprints; a tag cannot swap a key file to sign a forged index, revocation list or package.
if [ "$repo" = "rookstudio/rook-registry" ]; then
  verify_official_key "registry" "$public_key" \
    "a22393037c961f0c3066d21d07c73ad275f1a38e30c1a3b7bdc5b245454e7f6f"
  verify_official_key "module" "$pack_public_key" \
    "4d441e2f5f99e67aac00bc0c2cc6d7c5573899c7ac80a1c6434cac9a93ee5dca"
  verify_official_key "revocation" "$revocation_public_key" \
    "1531b7d1a51d3df8b67071f4dfff87ff09b58015958d49f3fec1e940febda11e"
fi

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
if ! python3 scripts/verify-revocation-v2.py revocations.json "$revocation_public_key"; then
  printf 'release-registry: revocations.json failed signature verification (schema 2)\n' >&2
  exit 1
fi
revocation_domain=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["domain"])' revocations.json) || {
  printf 'release-registry: could not read revocations.json domain\n' >&2
  exit 1
}
if [ "$revocation_domain" != "rook" ]; then
  printf 'release-registry: revocations.json domain %s does not match canonical domain rook\n' \
    "$revocation_domain" >&2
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

# Import the signed recipe-pack feed before any release or branch effect. The feed is pinned by a
# modules release asset digest, so a bad download, a tampered archive or a missing signature fails
# the release before a tag is created. The archive is scratch only: only recipe-packs/ documents
# reach the registry branch.
if [ -n "$pack_feed_dir" ] && [ "$pack_feed_given" -eq 1 ]; then
  printf 'release-registry: pass either --pack-feed or --pack-feed-dir, not both\n' >&2
  exit 2
fi
[ -f "$pack_public_key" ] || {
  printf 'release-registry: module public key %s is missing\n' "$pack_public_key" >&2
  exit 1
}

feed_dir=""
if [ -n "$pack_feed_dir" ]; then
  [ -d "$pack_feed_dir" ] || {
    printf 'release-registry: pack feed directory %s is missing\n' "$pack_feed_dir" >&2
    exit 1
  }
  feed_dir=$(cd "$pack_feed_dir" && pwd -P)
  printf 'release-registry: importing the pack feed from %s\n' "$feed_dir" >&2
else
  [ -f "$pack_feed" ] || {
    printf 'release-registry: pack feed pin %s is missing; pass --pack-feed or --pack-feed-dir\n' "$pack_feed" >&2
    exit 1
  }
  if ! pin=$(python3 - "$pack_feed" <<'PY'
import json
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
try:
    document = json.loads(path.read_text(encoding="utf-8"))
except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
    sys.exit(f"release-registry: {path}: {error}")
if not isinstance(document, dict):
    sys.exit(f"release-registry: {path}: pin must be an object")
expected = ["asset", "id", "release", "schemaVersion", "sha256"]
if sorted(document) != expected:
    sys.exit(
        f"release-registry: {path}: pin must carry exactly "
        + ", ".join(expected)
    )
if document["schemaVersion"] != 1 or isinstance(document["schemaVersion"], bool):
    sys.exit(f"release-registry: {path}: schemaVersion must be 1")
if document["id"] != path.stem:
    sys.exit(f"release-registry: {path}: id must be {path.stem!r}")
if (
    not isinstance(document["release"], str)
    or re.fullmatch(r"(?:modules|feed)-v[0-9A-Za-z][0-9A-Za-z._-]*", document["release"]) is None
):
    sys.exit(f"release-registry: {path}: release must be a modules-v* or feed-v* tag")
if (
    not isinstance(document["asset"], str)
    or re.fullmatch(r"recipe-packs-[0-9A-Za-z._-]+\.tar\.gz", document["asset"]) is None
):
    sys.exit(f"release-registry: {path}: asset must be a recipe-packs-*.tar.gz basename")
if (
    not isinstance(document["sha256"], str)
    or re.fullmatch(r"[0-9a-f]{64}", document["sha256"]) is None
):
    sys.exit(f"release-registry: {path}: sha256 must be 64 lowercase hex characters")
if document["sha256"] == "0" * 64:
    sys.exit(
        f"release-registry: {path}: this pin is an unpinned template; "
        "pin the immutable feed release asset digest before a registry tag"
    )
print("\t".join([document["release"], document["asset"], document["sha256"]]))
PY
  ); then
    exit 1
  fi
  IFS=$'\t' read -r feed_release feed_asset feed_digest <<< "$pin"

  feed_scratch=$(mktemp -d "${TMPDIR:-/tmp}/rook-pack-feed.XXXXXX")
  download="$feed_scratch/download"
  extract="$feed_scratch/extract"
  mkdir -p "$download" "$extract"

  # The tagged registry workflow authenticates with a repository-scoped token, which cannot read
  # another repository. The modules release asset is public, so fetch its canonical URL with curl
  # and bind it by digest; no token and no cross-repository API call.
  feed_url="https://github.com/$pack_feed_repo/releases/download/$feed_release/$feed_asset"
  archive="$download/$feed_asset"
  curl --fail --location --proto '=https' --tlsv1.2 --retry 3 --silent --show-error \
    --output "$archive" "$feed_url"
  [ -f "$archive" ] || {
    printf 'release-registry: %s did not download %s from %s\n' "$feed_release" "$feed_asset" "$pack_feed_repo" >&2
    exit 1
  }
  downloaded=$(find "$download" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort)
  [ "$downloaded" = "$feed_asset" ] || {
    printf 'release-registry: the pack feed download carried unexpected files: %s\n' "$downloaded" >&2
    exit 1
  }
  actual=$(sha256sum "$archive" | cut -d' ' -f1)
  [ "$actual" = "$feed_digest" ] || {
    printf 'release-registry: %s digest %s does not match the pin %s\n' "$feed_asset" "$actual" "$feed_digest" >&2
    exit 1
  }

  # Reject unsafe archive members before extraction: exactly one recipe-packs/ directory with flat
  # regular files, no links, no absolute or parent-relative names, no nested directories.
  if ! python3 - "$archive" <<'PY'
import sys
import tarfile

path = sys.argv[1]
try:
    archive = tarfile.open(path)
except (OSError, tarfile.TarError) as error:
    sys.exit(f"release-registry: {path}: {error}")
with archive:
    members = archive.getmembers()
if not members:
    sys.exit(f"release-registry: {path}: archive is empty")
files = []
seen = set()
for member in members:
    name = member.name
    if "\0" in name or name.startswith("/"):
        sys.exit(f"release-registry: {path}: unsafe member {name!r}")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        sys.exit(f"release-registry: {path}: unsafe member {name!r}")
    if parts[0] != "recipe-packs":
        sys.exit(f"release-registry: {path}: member {name!r} is outside recipe-packs/")
    if member.issym() or member.islnk():
        sys.exit(f"release-registry: {path}: member {name!r} is a link")
    if member.isdir():
        if parts != ["recipe-packs"]:
            sys.exit(f"release-registry: {path}: nested directory {name!r} is not allowed")
        continue
    if not member.isfile():
        sys.exit(f"release-registry: {path}: member {name!r} is not a regular file")
    if len(parts) != 2:
        sys.exit(f"release-registry: {path}: nested member {name!r} is not allowed")
    if parts[1] in seen:
        sys.exit(f"release-registry: {path}: duplicate member {name!r}")
    seen.add(parts[1])
    files.append(parts[1])
if not files:
    sys.exit(f"release-registry: {path}: archive carries no feed files")
PY
  then
    exit 1
  fi
  tar -xzf "$archive" -C "$extract" --no-same-owner
  feed_dir="$extract/recipe-packs"
  [ -d "$feed_dir" ] || {
    printf 'release-registry: %s did not extract recipe-packs/\n' "$feed_asset" >&2
    exit 1
  }
fi

python3 scripts/verify-pack-feed.py --feed "$feed_dir" --public-key "$pack_public_key" >&2

assets=()
while IFS= read -r -d '' archive; do
  assets+=("$archive")
done < <(find registries -path '*/packages/*.tar.gz' -type f -print0 | sort -z)
[ "${#assets[@]}" -gt 0 ] || {
  printf 'release-registry: no staged packages under registries/*/packages\n' >&2
  exit 1
}

# The publication gate is mandatory and runs before the tag, release or registry branch changes.
# It reads every archive with the launcher's own manifest, ABI, packaging and signature rules; a
# plain tar listing or JSON schema check is not enough to publish executable module code.
printf 'release-registry: verifying staged packages with the native publication gate\n' >&2
./scripts/verify-packages.sh --trust-key "$pack_public_key" --require-all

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

# The registry is monotonic. Compare the freshly built child registries with the last published
# branch before creating a release: an existing module may move forward, or be republished with the
# same bytes, but it may not go backwards or change bytes under an unchanged version. The branch is
# the source of truth and the comparison is read-only, so a refusal leaves the release and branch
# untouched.
published_sha=$(git ls-remote --heads origin "$branch" | awk 'NR == 1 { print $1 }')
if [ -n "$published_sha" ]; then
  git fetch --quiet origin "$branch"
  previous_scratch=$(mktemp -d "${TMPDIR:-/tmp}/rook-registry-previous.XXXXXX")
  git archive --format=tar FETCH_HEAD registries | tar -x -C "$previous_scratch"
  python3 scripts/check-registry-versions.py \
    --previous "$previous_scratch" --current .
fi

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
rm -rf "$worktree/recipe-packs"
mkdir -p "$worktree/recipe-packs"
cp -a "$feed_dir/." "$worktree/recipe-packs/"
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
printf 'recipe packs: https://raw.githubusercontent.com/%s/%s/recipe-packs/index.json\n' "$repo" "$branch"
printf 'recipe pack mirror: https://cdn.jsdelivr.net/gh/%s@%s/recipe-packs/index.json\n' "$repo" "$branch"
