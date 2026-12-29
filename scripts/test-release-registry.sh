#!/usr/bin/env bash
# Hermetic end-to-end test for scripts/release-registry.sh.
#
# The harness builds a throwaway repository with two staged registries and an external route, generates
# ECDSA P-256 registry, revocation and module keys with openssl, builds a one-pack signed
# recipe-pack feed fixture together with its pinned modules release archive, points `origin` at a
# bare local remote and puts fake `gh` and `curl` first in PATH. It then runs the real release
# script for test tags and checks:
#
#   * every staged archive reaches the release payload;
#   * the registry branch carries index.json, every child registry, revocations.json, relays.json,
#     relay-revocations.json, the exact recipe-packs/ feed files, and no package bytes;
#   * every document's in-band signature is extracted to `<document>.sig` and verified with
#     openssl against the matching test public key, including the feed signature against the
#     module key;
#   * the feed is fetched from the public modules release URL with curl, never a cross-repository
#     API call, and `--pack-feed-dir` performs no download;
#   * published package URLs and digests match the staged archives, every feed digest matches its
#     pack bytes, and the downloaded archive digest matches feeds/recipes.json;
#   * release-level failures (template pin, wrong digest, unsafe archive members, wrong signing
#     key) are refused before any release or branch effect;
#   * private key material never reaches the output or the registry branch;
#   * the verifier refuses a tampered digest, an extra file, a symlink, an uppercase digest, a
#     missing signature and invalid base64;
#   * a repeated tag is refused as immutable without changing the branch or generated index;
#   * a later distinct tag appends one commit and keeps the earlier release assets intact;
#   * an offline `--pack-feed-dir` release imports the same feed without a download.
#
# Nothing touches the network or a real GitHub remote. The temporary tree is always removed.
set -euo pipefail
cd "$(dirname "$0")/.."

for tool in git openssl python3 tar sha256sum cmp stat; do
  command -v "$tool" >/dev/null || {
    printf 'test-release-registry: %s is required\n' "$tool" >&2
    exit 1
  }
done

work=$(mktemp -d "${TMPDIR:-/tmp}/rook-registry-release-e2e.XXXXXX")
work=$(cd "$work" && pwd -P)
mkdir -p "$work/tmp"
export TMPDIR="$work/tmp"
cleanup() { rm -rf "$work"; }
trap cleanup EXIT

# Isolate git from user and system configuration: a global commit-signing setup or hook must not
# change the release result. The fixture repository sets its own identity.
export GIT_CONFIG_GLOBAL=/dev/null
export GIT_CONFIG_SYSTEM=/dev/null
export GIT_TERMINAL_PROMPT=0

repo="$work/repo"
remote="$work/remote.git"
fakebin="$work/bin"
assets="$work/assets"
mkdir -p "$repo/scripts" "$repo/keys" "$repo/registries" "$repo/relays" \
  "$work/private" "$fakebin" "$assets"

die() {
  printf 'test-release-registry: error: %s\n' "$*" >&2
  exit 1
}

cp -a scripts/. "$repo/scripts/"
cp .gitignore "$repo/.gitignore"

assert_p256() {
  openssl pkey "$@" -text -noout 2>/dev/null | grep -q 'NIST CURVE: P-256' ||
    die "generated key $* is not an ECDSA P-256 key"
}

openssl ecparam -name prime256v1 -genkey -noout -out "$work/private/registry.pem" 2>/dev/null
openssl pkey -in "$work/private/registry.pem" -pubout -out "$repo/keys/official-registry-public.pem" 2>/dev/null
openssl ecparam -name prime256v1 -genkey -noout -out "$work/private/revocation.pem" 2>/dev/null
openssl pkey -in "$work/private/revocation.pem" -pubout -out "$repo/keys/official-revocation-public.pem" 2>/dev/null
openssl ecparam -name prime256v1 -genkey -noout -out "$work/private/module.pem" 2>/dev/null
openssl pkey -in "$work/private/module.pem" -pubout -out "$repo/keys/official-module-public.pem" 2>/dev/null
openssl ecparam -name prime256v1 -genkey -noout -out "$work/private/module-wrong.pem" 2>/dev/null
openssl ecparam -name prime256v1 -genkey -noout -out "$work/private/update.pem" 2>/dev/null
openssl pkey -in "$work/private/update.pem" -pubout -out "$work/private/update-public.pem" 2>/dev/null
openssl ecparam -name prime256v1 -genkey -noout -out "$work/private/update-previous.pem" 2>/dev/null
openssl pkey -in "$work/private/update-previous.pem" -pubout -out "$work/private/update-previous-public.pem" 2>/dev/null
update_previous_anchor_sha256=$(openssl pkey -pubin -in "$work/private/update-previous-public.pem" -pubout 2>/dev/null | sha256sum | cut -d' ' -f1)
cat > "$work/host-release.json" <<'JSON'
{
  "schemaVersion": 1,
  "kind": "rook.release-inventory",
  "releaseId": "rook-host-linux-x64",
  "rid": "linux-x64",
  "entries": [
    {
      "id": "library",
      "version": "1.0.0"
    }
  ]
}
JSON
: > "$work/fake-inventory-tool"
cat > "$work/fake-official-addons-builder.sh" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
mode=${1:-}
shift
fallback=${FAKE_OFFICIAL_BUILDER_FAIL:-0}
[ "$fallback" = 1 ] && {
  printf 'fake official-addons builder: deliberate failure\n' >&2
  exit 1
}
out=""
channel=""
generation=""
rid=""
inventory=""
module_trust_key=""
registry_trust_key=""
rotation=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --out) out=$2; shift 2 ;;
    --channel) channel=$2; shift 2 ;;
    --generation) generation=$2; shift 2 ;;
    --rid) rid=$2; shift 2 ;;
    --inventory) inventory=$2; shift 2 ;;
    --module-trust-key) module_trust_key=$2; shift 2 ;;
    --registry-trust-key) registry_trust_key=$2; shift 2 ;;
    --update-previous-key|--update-previous-public-key|--update-previous-anchor-sha256)
      rotation=1; shift 2 ;;
    --*) shift 2 ;;
    *) shift ;;
  esac
done
printf '%s %s %s %s\n' "$mode" "${channel:-}" "${generation:-}" "$rid" >> "${FAKE_OFFICIAL_LOG:-/dev/null}"
[ -n "$module_trust_key" ] && [ -n "$registry_trust_key" ] || {
  printf 'fake official-addons builder: module and registry trust keys are required\n' >&2
  exit 2
}
case "$mode" in
  build)
    [ -n "$out" ] && [ -n "$channel" ] && [ -n "$generation" ] && [ -n "$rid" ]
    mkdir -p "$out/official-addons/$channel/$rid"
    inventory="$out/official-addons/$channel/$rid/inventory.v1.json"
    python3 - "$inventory" "$channel" "$generation" "$rid" <<'PY'
import json
import sys

path, channel, generation, rid = sys.argv[1:5]
document = {
    "schemaVersion": 1,
    "kind": "rook.official-addons",
    "channel": channel,
    "generation": int(generation),
    "rid": rid,
    "entries": [],
    "signature": "fake",
}
with open(path, "w", encoding="utf-8", newline="\n") as output:
    json.dump(document, output, indent=2)
    output.write("\n")
PY
    printf 'fake-signature\n' > "$inventory.sig"
    if [ "$rotation" -eq 1 ]; then
      printf 'fake-next-signature\n' > "$inventory.sig.next"
    fi
    ;;
  verify)
    [ -n "$inventory" ] && [ -f "$inventory" ] && [ -f "$inventory.sig" ]
    if [ "$rotation" -eq 1 ]; then
      [ -f "$inventory.sig.next" ]
    fi
    ;;
  *)
    printf 'fake official-addons builder: unknown mode %s\n' "$mode" >&2
    exit 2
    ;;
esac
SH
chmod +x "$work/fake-official-addons-builder.sh"

assert_p256 -in "$work/private/registry.pem"
assert_p256 -pubin -in "$repo/keys/official-registry-public.pem"
assert_p256 -in "$work/private/revocation.pem"
assert_p256 -pubin -in "$repo/keys/official-revocation-public.pem"
assert_p256 -in "$work/private/module.pem"
assert_p256 -pubin -in "$repo/keys/official-module-public.pem"
assert_p256 -in "$work/private/module-wrong.pem"
assert_p256 -in "$work/private/update.pem"
assert_p256 -pubin -in "$work/private/update-public.pem"
assert_p256 -in "$work/private/update-previous.pem"
assert_p256 -pubin -in "$work/private/update-previous-public.pem"

pem_body_prefix() { grep -v '^-----' "$1" | tr -d '\n' | cut -c1-40; }
registry_secret=$(pem_body_prefix "$work/private/registry.pem")
revocation_secret=$(pem_body_prefix "$work/private/revocation.pem")
module_secret=$(pem_body_prefix "$work/private/module.pem")
update_secret=$(pem_body_prefix "$work/private/update.pem")
update_previous_secret=$(pem_body_prefix "$work/private/update-previous.pem")

make_registry() {
  local id=$1 kind=$2 label=$3 dir payload
  dir="$repo/registries/$id"
  payload="$work/fixture-$id"
  mkdir -p "$dir/modules" "$dir/packages" "$payload"
  printf '{"id":"%s","version":"1.0.0"}\n' "$id" > "$payload/module.json"
  tar -C "$payload" -czf "$dir/packages/$id-1.0.0.tar.gz" module.json
  cat > "$dir/source.json" <<JSON
{
  "id": "$id",
  "displayName": "$id registry",
  "publisher": "Release Harness",
  "tier": "official",
  "tags": ["$label"],
  "homepage": "https://example.invalid/$id"
}
JSON
  cat > "$dir/modules/$id.json" <<JSON
{
  "id": "$id",
  "version": "1.0.0",
  "kind": "$kind",
  "displayName": "$id module",
  "summary": "A staged $id module used by the release harness.",
  "project": {
    "id": "harness.tools",
    "name": "Harness tools",
    "credits": [{ "name": "Harness team", "role": "Maintainer" }],
    "support": "https://example.invalid/help",
    "maintenance": "experimental"
  },
  "package": {
    "url": "packages/$id-1.0.0.tar.gz"
  },
  "minHostApi": 2,
  "license": "MPL-2.0"
}
JSON
}

make_registry alpha game game
make_registry beta extension extension
printf '%s' 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=' \
  | base64 -d > "$work/fixture-beta/logo.png"
logo_sha=$(sha256sum "$work/fixture-beta/logo.png" | cut -d' ' -f1)
tar -C "$work/fixture-beta" -czf "$repo/registries/beta/packages/beta-1.0.0.tar.gz" module.json logo.png
sed -i '/"name": "Harness tools"/a\    "logo": "logo.png",' "$repo/registries/beta/modules/beta.json"

# The publisher hosts its own package and the authority-signed document. Only the
# route and reviewed metadata travel through the central release.
indie="$repo/registries/indie"
mkdir -p "$indie" "$work/publisher/modules"
review_indie() {
  local digest=$1
  cat > "$work/publisher/modules/indie.json" <<JSON
{
  "id": "indie", "version": "1.0.0", "kind": "extension", "minHostApi": 5,
  "displayName": "Indie tools", "summary": "Organize local files.", "license": "MIT",
  "source": "https://example.org/indie/source",
  "project": {
    "id": "indie", "name": "Indie tools", "publisher": "Indie Studio",
    "credits": [{"name":"Sam","role":"Maintainer"}], "support": "https://example.org/indie/help"
  },
  "package": {"url": "https://example.org/indie/indie-1.0.0.tar.gz", "sha256": "$digest"}
}
JSON
  python3 "$repo/scripts/build-registry.py" --dir "$work/publisher" \
    --name "Indie Studio" --out "$indie/reviewed.json" --key "$work/private/registry.pem" >/dev/null
  cat > "$indie/source.json" <<JSON
{
  "id": "indie", "displayName": "Indie tools", "publisher": "Indie Studio",
  "tier": "community", "enabled": true, "external": true, "tags": ["tools"],
  "url": "https://example.org/indie/registry.json",
  "sha256": "$(sha256sum "$indie/reviewed.json" | cut -d' ' -f1)"
}
JSON
}
review_indie "$(printf original | sha256sum | cut -d' ' -f1)"
mkdir -p "$work/community-package/indie" "$work/submitted"
printf '{"id":"indie","version":"1.0.0"}\n' >"$work/community-package/indie/module.json"
tar -C "$work/community-package" -czf "$work/submitted/indie-1.0.0.tar.gz" indie
"$repo/scripts/stage-packages.sh" "$work/submitted"
[ ! -d "$indie/packages" ] || die 'external package entered official staging'

# A package whose archive manifest disagrees with its central entry is refused before any copy.
mkdir -p "$work/bad-package/alpha"
printf '{"id":"alpha","version":"9.9.9"}\n' >"$work/bad-package/alpha/module.json"
tar -C "$work/bad-package" -czf "$work/submitted/alpha-9.9.9.tar.gz" alpha
if "$repo/scripts/stage-packages.sh" "$work/submitted" >/dev/null 2>&1; then
  die 'mismatched package manifest was staged'
fi
[ ! -e "$repo/registries/alpha/packages/alpha-9.9.9.tar.gz" ] ||
  die 'invalid package was copied into the registry'
[ -z "$(find "$repo/registries/alpha/packages" -maxdepth 1 -name '.alpha-9.9.9.tar.gz.*' -print -quit)" ] ||
  die 'invalid package left a temporary file'
rm -f "$work/submitted/alpha-9.9.9.tar.gz"

# A developer-only source must stay out of normal release assets, child documents and the
# public root index even if its packages are staged in the release checkout.
make_registry dev extension developer
python3 - "$repo/registries/dev/source.json" <<'PY'
import json
import sys

path = sys.argv[1]
document = json.load(open(path, encoding="utf-8"))
document["enabled"] = False
document["channel"] = "developer"
document["developerOnly"] = True
open(path, "w", encoding="utf-8").write(json.dumps(document, indent=2) + "\n")
PY

cat > "$repo/relays/source.json" <<'JSON'
{
  "ttlDays": 10,
  "relays": [
    { "url": "https://relay.example.invalid/", "region": "eu" }
  ]
}
JSON
cat > "$repo/relays/revoked.json" <<'JSON'
{
  "ttlDays": 10,
  "revoked": []
}
JSON

# Build a one-entry signed revocation document with the throwaway revocation key. The release
# script only verifies it, so the signature and the public key must already agree.
revoked_sha=$(printf 'a%.0s' {1..64})
revoked_input="$work/revocations-input.json"
cat > "$revoked_input" <<JSON
[
  {
    "id": "alpha",
    "version": "1.0.0",
    "sha256": "$revoked_sha",
    "reason": "release harness withdrawal — 撤回"
  }
]
JSON
"$repo/scripts/build-revocations.sh" \
  --key "$work/private/revocation.pem" \
  --public-key "$repo/keys/official-revocation-public.pem" \
  --revoked "$revoked_input" >/dev/null

# Signed recipe-pack feed fixture: one external pack, an index over its exact bytes, a detached
# DER signature encoded as base64, and a modules release archive whose digest the pin records.
feed_tag=feed-v2026-12-09.1
feed_asset="recipe-packs-$feed_tag.tar.gz"
feed_source="$work/feed"
feed_dir="$feed_source/recipe-packs"
feed_releases="$work/feed-releases"
feed_pack_id=external-demo
mkdir -p "$feed_dir" "$feed_releases/$feed_tag"
cat > "$feed_dir/$feed_pack_id.json" <<JSON
{
  "schema": 1,
  "kind": "game-pack",
  "id": "$feed_pack_id",
  "version": "1.2.3",
  "displayName": "External demo pack",
  "game": {
    "storageKey": "$feed_pack_id"
  }
}
JSON
python3 - "$feed_dir" <<'PY'
import hashlib
import json
import pathlib
import sys

feed = pathlib.Path(sys.argv[1])
pack = json.loads((feed / "external-demo.json").read_bytes())
raw = (feed / "external-demo.json").read_bytes()
index = {
    "schema": 1,
    "packs": [
        {
            "id": pack["id"],
            "version": pack["version"],
            "sha256": hashlib.sha256(raw).hexdigest(),
            "file": "external-demo.json",
        }
    ],
}
(feed / "index.json").write_text(
    json.dumps(index, indent=2, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n"
)
PY
openssl dgst -sha256 -sign "$work/private/module.pem" \
  -out "$work/feed-index.sig.der" "$feed_dir/index.json"
base64 -w0 "$work/feed-index.sig.der" > "$feed_dir/index.sig"
printf '\n' >> "$feed_dir/index.sig"
tar -C "$feed_source" -czf "$feed_releases/$feed_tag/$feed_asset" recipe-packs
feed_digest=$(sha256sum "$feed_releases/$feed_tag/$feed_asset" | cut -d' ' -f1)
mkdir -p "$repo/feeds"
cat > "$repo/feeds/recipes.json" <<JSON
{
  "schemaVersion": 1,
  "id": "recipes",
  "release": "$feed_tag",
  "asset": "$feed_asset",
  "sha256": "$feed_digest"
}
JSON

git -C "$repo" init -q
git -C "$repo" symbolic-ref HEAD refs/heads/main
git -C "$repo" config user.name "Release Harness"
git -C "$repo" config user.email "release-harness@example.invalid"
git -C "$repo" config commit.gpgsign false
git -C "$repo" config tag.gpgsign false
git -C "$repo" add -A
# Staged archives are gitignored in normal development; a release tree commits them explicitly.
git -C "$repo" add -f registries/alpha/packages/alpha-1.0.0.tar.gz \
  registries/beta/packages/beta-1.0.0.tar.gz \
  registries/dev/packages/dev-1.0.0.tar.gz
git -C "$repo" commit -qm "fixture"
git init -q --bare "$remote"
git -C "$repo" remote add origin "$remote"
git -C "$repo" push -q origin main

cat > "$fakebin/gh" <<'SH'
#!/usr/bin/env bash
# Offline stand-in for the GitHub CLI. `release view` reports only tags this run created;
# `release create` copies the named assets into a local directory instead of uploading them.
set -u
printf '%s\n' "$*" >> "$GH_LOG"
case "${1:-}" in
  release)
    case "${2:-}" in
      view)
        tag=${3:-}
        [ -n "$tag" ] || { printf 'fake gh: release view needs a tag\n' >&2; exit 2; }
        shift 3
        repo_count=0
        while [ "$#" -gt 0 ]; do
          case "$1" in
            --repo)
              [ "$#" -ge 2 ] || exit 2
              [ "$2" = "test/repo" ] || {
                printf 'fake gh: unexpected release view repository %s\n' "$2" >&2
                exit 2
              }
              repo_count=$((repo_count + 1))
              shift 2
              ;;
            -*)
              printf 'fake gh: unexpected flag %s in release view\n' "$1" >&2
              exit 2
              ;;
            *)
              printf 'fake gh: unexpected argument %s in release view\n' "$1" >&2
              exit 2
              ;;
          esac
        done
        [ "$repo_count" -eq 1 ] || {
          printf 'fake gh: release view must pass exactly one --repo test/repo\n' >&2
          exit 2
        }
        if [ -f "$GH_TAGS" ] && grep -qxF -- "$tag" "$GH_TAGS"; then
          exit 0
        fi
        exit 1
        ;;
      create)
        shift 2
        tag=${1:-}
        [ -n "$tag" ] || { printf 'fake gh: release create needs a tag\n' >&2; exit 2; }
        shift
        if [ -f "$GH_TAGS" ] && grep -qxF -- "$tag" "$GH_TAGS"; then
          printf 'fake gh: release %s already exists\n' "$tag" >&2
          exit 1
        fi
        mkdir -p "$GH_ASSETS/$tag"
        repo_count=0
        while [ "$#" -gt 0 ]; do
          case "$1" in
            --repo)
              [ "$#" -ge 2 ] || exit 2
              [ "$2" = "test/repo" ] || {
                printf 'fake gh: unexpected repository %s\n' "$2" >&2
                exit 2
              }
              repo_count=$((repo_count + 1))
              shift 2
              ;;
            --title|--notes)
              [ "$#" -ge 2 ] || exit 2
              shift 2
              ;;
            --)
              shift
              ;;
            -*)
              printf 'fake gh: unexpected flag %s\n' "$1" >&2
              exit 2
              ;;
            *)
              [ -f "$1" ] || {
                printf 'fake gh: asset %s is missing\n' "$1" >&2
                exit 1
              }
              name=$(basename -- "$1")
              if [ -e "$GH_ASSETS/$tag/$name" ]; then
                printf 'fake gh: duplicate asset %s\n' "$name" >&2
                exit 1
              fi
              cp -- "$1" "$GH_ASSETS/$tag/"
              shift
              ;;
          esac
        done
        [ "$repo_count" -eq 1 ] || {
          printf 'fake gh: release create must pass exactly one --repo test/repo\n' >&2
          exit 2
        }
        printf '%s\n' "$tag" >> "$GH_TAGS"
        ;;
      *)
        printf 'fake gh: unsupported release command %s\n' "${2:-}" >&2
        exit 2
        ;;
    esac
    ;;
  *)
    printf 'fake gh: unsupported command %s\n' "${1:-}" >&2
    exit 2
    ;;
esac
SH
chmod +x "$fakebin/gh"

cat > "$fakebin/curl" <<'SH'
#!/usr/bin/env bash
# Offline stand-in for curl: maps the public modules release URL to the fixture archive and logs
# the invocation. The release must never need a cross-repository API token.
set -u
printf '%s\n' "$*" >> "$CURL_LOG"
out=""
url=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --output)
      [ "$#" -ge 2 ] || { printf 'fake curl: --output needs a path\n' >&2; exit 2; }
      out=$2
      shift 2
      ;;
    --proto|--retry)
      [ "$#" -ge 2 ] || { printf 'fake curl: %s needs a value\n' "$1" >&2; exit 2; }
      shift 2
      ;;
    --fail|--location|--tlsv1.2|--silent|--show-error)
      shift
      ;;
    -*)
      printf 'fake curl: unexpected flag %s\n' "$1" >&2
      exit 2
      ;;
    *)
      [ -z "$url" ] || { printf 'fake curl: more than one URL\n' >&2; exit 2; }
      url=$1
      shift
      ;;
  esac
done
case "$url" in
  https://github.com/rookstudio/rook-modules/releases/download/*)
    tail=${url#https://github.com/rookstudio/rook-modules/releases/download/}
    ;;
  *)
    printf 'fake curl: unexpected feed URL %s\n' "$url" >&2
    exit 22
    ;;
esac
[ -n "$out" ] || { printf 'fake curl: no --output path\n' >&2; exit 2; }
src="$CURL_FEEDS/$tail"
[ -f "$src" ] || { printf 'fake curl: feed asset %s is missing\n' "$src" >&2; exit 22; }
cp -- "$src" "$out"
SH
chmod +x "$fakebin/curl"

# The release harness exercises release mechanics, not the native package checker. Stand in for
# `rl module registry check`; the real checker has its own unit and platform-gate coverage. Set
# FAKE_RL_REJECT=1 to prove a rejected package stops the release before any tag or branch effect.
cat > "$fakebin/rl" <<'SH'
#!/usr/bin/env bash
set -u
case "$*" in
  *"module registry check --help") exit 0 ;;
  *"module registry verify --help") exit 0 ;;
  *"module registry check"*)
    if [ "${FAKE_RL_REJECT:-0}" = 1 ]; then
      printf 'fake rl: package rejected\n' >&2
      exit 1
    fi
    exit 0
    ;;
  *"module registry verify"*)
    printf '%s\n' "$*" >> "${RL_BINARY_LOG:-/dev/null}"
    if [ "${FAKE_RL_REJECT:-0}" = 1 ]; then
      printf 'fake rl: registry rejected\n' >&2
      exit 1
    fi
    exit 0
    ;;
esac
exit 0
SH
chmod +x "$fakebin/rl"
: > "$work/gh.log"
: > "$work/gh.tags"
: > "$work/curl.log"
: > "$work/official.log"
: > "$work/rl.log"

release_in_repo() {
  local repo_arg=$1 tag=$2
  shift 2
  (
    cd "$repo" &&
      PATH="$fakebin:$PATH" \
      GH_LOG="$work/gh.log" \
      GH_TAGS="$work/gh.tags" \
      GH_ASSETS="$assets" \
      CURL_LOG="$work/curl.log" \
      CURL_FEEDS="$feed_releases" \
      RL_BINARY="$fakebin/rl" \
      RL_BINARY_LOG="$work/rl.log" \
      FAKE_RL_REJECT="${FAKE_RL_REJECT:-0}" \
      FAKE_OFFICIAL_BUILDER_FAIL="${FAKE_OFFICIAL_BUILDER_FAIL:-0}" \
      FAKE_OFFICIAL_LOG="$work/official.log" \
      ./scripts/release-registry.sh "$tag" \
        --key "$work/private/registry.pem" \
        --public-key keys/official-registry-public.pem \
        --repo "$repo_arg" \
        --branch registry \
        "$@"
  )
}

release() {
  local tag=$1
  shift
  release_in_repo "test/repo" "$tag" "$@"
}

branch_ref=refs/heads/registry

assert_file_has_no_key_material() {
  local file=$1 label=${2:-$1}
  grep -aqF -- 'PRIVATE KEY' "$file" && die "$label contains a private key marker"
  [ -z "$registry_secret" ] || {
    grep -aqF -- "$registry_secret" "$file" && die "$label contains registry key material"
  }
  [ -z "$revocation_secret" ] || {
    grep -aqF -- "$revocation_secret" "$file" && die "$label contains revocation key material"
  }
  [ -z "$module_secret" ] || {
    grep -aqF -- "$module_secret" "$file" && die "$label contains module key material"
  }
  [ -z "$update_secret" ] || {
    grep -aqF -- "$update_secret" "$file" && die "$label contains update key material"
  }
  [ -z "$update_previous_secret" ] || {
    grep -aqF -- "$update_previous_secret" "$file" && die "$label contains previous update key material"
  }
  return 0
}

assert_assets() {
  local tag=$1 dir expected actual archive name file
  dir="$assets/$tag"
  [ -d "$dir" ] || die "$tag: fake gh never received a release"
  expected=$(python3 - "$repo" <<'PY'
import pathlib
import sys

repo = pathlib.Path(sys.argv[1])
names = []
for directory in sorted((repo / "registries").iterdir()):
    source = directory / "source.json"
    if not source.is_file():
        continue
    import json
    document = json.loads(source.read_text(encoding="utf-8"))
    active = (
        document.get("id") == directory.name
        and document.get("id") != "dev"
        and document.get("enabled", True) is not False
        and document.get("developerOnly") is not True
        and document.get("channel") != "developer"
        and document.get("external") is not True
    )
    if not active:
        continue
    names.extend(sorted(path.name for path in (directory / "packages").glob("*.tar.gz")))
print("\n".join(sorted(names)))
PY
  )
  [ -n "$expected" ] || die "the fixture staged no active package archives"
  actual=$(find "$dir" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort)
  if [ "$actual" != "$expected" ]; then
    printf 'test-release-registry: %s release payload mismatch\n' "$tag" >&2
    diff -u <(printf '%s\n' "$expected") <(printf '%s\n' "$actual") >&2 || true
    die "$tag: release payload does not carry exactly the active staged archives"
  fi
  [ ! -e "$dir/dev-1.0.0.tar.gz" ] || die "$tag: disabled developer package was published as a release asset"
  while IFS= read -r -d '' archive; do
    name=$(basename -- "$archive")
    cmp -s -- "$archive" "$dir/$name" || die "$tag: asset $name differs from the staged archive"
  done < <(find "$repo/registries" -path '*/packages/*.tar.gz' -type f \
    ! -path "$repo/registries/dev/*" -print0 | sort -z)
  while IFS= read -r -d '' file; do
    assert_file_has_no_key_material "$file" "$tag/$file"
  done < <(find "$dir" -mindepth 1 -maxdepth 1 -type f -print0)
}

expected_branch_documents() {
  local official=${1:-0} rotation=${2:-0} rid=${3:-linux-x64}
  shift 3 2>/dev/null || shift $#
  printf '%s\n' \
    index.json \
    recipe-packs/external-demo.json \
    recipe-packs/index.json \
    recipe-packs/index.sig \
    registries/alpha/registry.json \
    "registries/beta/media/$logo_sha" \
    registries/beta/registry.json \
    registries/indie/reviewed.json \
    relay-revocations.json \
    relays.json \
    revocations.json
  if [ "$official" -eq 1 ]; then
    printf '%s\n' \
      "official-addons/stable/$rid/inventory.v1.json" \
      "official-addons/stable/$rid/inventory.v1.json.sig"
    if [ "$rotation" -eq 1 ]; then
      printf '%s\n' "official-addons/stable/$rid/inventory.v1.json.sig.next"
    fi
  fi
  local extra_rid
  for extra_rid in "$@"; do
    printf '%s\n' \
      "official-addons/stable/$extra_rid/inventory.v1.json" \
      "official-addons/stable/$extra_rid/inventory.v1.json.sig"
  done
}

assert_branch_documents() {
  local official=${1:-0} rotation=${2:-0} rid=${3:-linux-x64}
  shift 3 2>/dev/null || shift $#
  local expected actual path
  expected=$(expected_branch_documents "$official" "$rotation" "$rid" "$@" | sort)
  actual=$(git --git-dir="$remote" ls-tree -r --name-only "$branch_ref" | sort)
  if [ "$actual" != "$expected" ]; then
    printf 'test-release-registry: registry branch content mismatch\n' >&2
    diff -u <(expected_branch_documents "$official" "$rotation" "$rid" "$@" | sort) \
      <(printf '%s\n' "$actual") >&2 || true
    die "the registry branch does not carry exactly the expected documents"
  fi
  if git --git-dir="$remote" ls-tree -r --name-only "$branch_ref" | grep -q '^registries/dev/'; then
    die "the registry branch published a disabled developer child registry"
  fi
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    git --git-dir="$remote" show "$branch_ref:$path" > "$work/branch-blob"
    assert_file_has_no_key_material "$work/branch-blob" "registry branch $path"
  done <<< "$actual"
}

verify_branch() {
  local tag=$1 tree path documents signatures
  tree=$(git --git-dir="$remote" ls-tree -r --name-only "$branch_ref")
  rm -rf "$work/published"
  mkdir -p "$work/published"
  while IFS= read -r path; do
    mkdir -p "$work/published/$(dirname -- "$path")"
    git --git-dir="$remote" show "$branch_ref:$path" > "$work/published/$path"
  done <<< "$tree"

  python3 - "$work/published" \
    "$repo/keys/official-registry-public.pem" \
    "$repo/keys/official-revocation-public.pem" \
    "$repo/keys/official-module-public.pem" \
    "$repo" "$tag" <<'PY'
import base64
import hashlib
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

published = Path(sys.argv[1])
registry_key = Path(sys.argv[2])
revocation_key = Path(sys.argv[3])
module_key = Path(sys.argv[4])
repo = Path(sys.argv[5])
tag = sys.argv[6]
errors = []


def check(condition, message):
    if not condition:
        errors.append(message)


def csharp(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + f".{moment.microsecond:06d}0+00:00"


def canonical_index(document):
    lines = [
        document["kind"],
        str(document["schemaVersion"]),
        document["name"],
        csharp(document["issuedAt"]),
        csharp(document["expiresAt"]),
    ]
    for entry in sorted(document["registries"], key=lambda item: item["id"]):
        lines.append("\t".join([
            entry["id"], entry["displayName"], entry["url"], entry["publisher"],
            entry["tier"], (entry.get("sha256") or "").lower(),
            ",".join(sorted(entry.get("tags") or [])), entry.get("homepage") or "",
        ]))
    return ("\n".join(lines) + "\n").encode("utf-8")


def canonical_registry(document):
    lines = [
        document["kind"],
        str(document["schemaVersion"]),
        document["name"],
        csharp(document["issuedAt"]),
        csharp(document["expiresAt"]),
    ]
    for entry in sorted(document["modules"], key=lambda item: (item["id"], item["version"])):
        dependencies = ",".join(
            f"{dependency['id']}={dependency['range']}"
            for dependency in sorted(
                entry.get("dependencies") or [],
                key=lambda item: (item["id"], item["range"]),
            )
        )
        package = entry["package"]
        lines.append("\t".join([
            entry["id"], entry["version"], entry["kind"], entry["displayName"],
            entry["summary"], package["url"], package["sha256"].lower(),
            "true" if entry.get("optional", False) else "false",
            "true" if entry.get("default", False) else "false",
            entry.get("group") or "", str(entry.get("minHostApi", 1)), dependencies,
            ",".join(sorted(entry.get("tags") or [])), entry.get("homepage") or "",
            entry.get("source") or "", entry.get("license") or "",
            ",".join(sorted(entry.get("platforms") or [])),
            ",".join(sorted(entry.get("triggers") or [])),
        ]))
    return ("\n".join(lines) + "\n").encode("utf-8")


def canonical_revocations(document):
    def q(value):
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    entries = ",".join(
        "{" + f'"id":{q(e["id"])},"reason":{q(e["reason"])},"sha256":{q(e["sha256"]) if e.get("sha256") is not None else "null"},"version":{q(e["version"]) if e.get("version") is not None else "null"}' + "}"
        for e in document["revoked"]
    )
    unsigned = (
        "{"
        f'"domain":{q(document["domain"])},'
        f'"expiresAt":{q(document["expiresAt"])},'
        f'"issuedAt":{q(document["issuedAt"])},'
        f'"kind":{q(document["kind"])},'
        f'"revoked":[{entries}],'
        f'"schemaVersion":{document["schemaVersion"]},'
        f'"sequence":{document["sequence"]},'
        f'"signatureAlgorithm":{q(document["signatureAlgorithm"])},'
        f'"signer":{q(document["signer"])}'
        "}"
    ).encode("utf-8")
    return b"rook.module.revocation.v2\n" + unsigned


def canonical_relays(document):
    lines = [
        document["kind"],
        f"schemaVersion={document['schemaVersion']}",
        f"issuedAt={document['issuedAt']}",
        f"expiresAt={document['expiresAt']}",
    ]
    for relay in document["relays"]:
        lines.append(f"relay={relay['url']}")
        lines.append(f"region={relay.get('region', '')}")
        lines.append(f"contact={relay.get('contact', '')}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def canonical_relay_revocations(document):
    lines = [
        document["kind"],
        f"schemaVersion={document['schemaVersion']}",
        f"issuedAt={document['issuedAt']}",
        f"expiresAt={document['expiresAt']}",
    ]
    lines.extend(f"revoked={url}" for url in document["revoked"])
    return ("\n".join(lines) + "\n").encode("utf-8")


def der_length(value):
    if value < 0x80:
        return bytes([value])
    encoded = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(encoded)]) + encoded


def der_integer(raw):
    raw = raw.lstrip(b"\x00") or b"\x00"
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return b"\x02" + der_length(len(raw)) + raw


def raw_to_der(raw):
    if len(raw) != 64:
        raise ValueError(f"an ES256 signature is 64 bytes, not {len(raw)}")
    body = der_integer(raw[:32]) + der_integer(raw[32:])
    return b"\x30" + der_length(len(body)) + body


def verify(relative, document, canonical, public_key, *, raw_p1363):
    signature = document.get("signature")
    if not isinstance(signature, str) or not signature:
        errors.append(f"{relative}: signature is missing")
        return
    try:
        if raw_p1363:
            decoded = base64.urlsafe_b64decode(
                signature + "=" * (-len(signature) % 4)
            )
            decoded = raw_to_der(decoded)
        else:
            decoded = base64.b64decode(signature, validate=True)
    except (ValueError, base64.binascii.Error) as error:
        errors.append(f"{relative}: signature is not valid base64: {error}")
        return

    signature_path = published / relative
    signature_path = signature_path.with_name(signature_path.name + ".sig")
    signature_path.write_bytes(decoded)
    if signature_path.stat().st_size == 0:
        errors.append(f"{relative}.sig is empty")
        return

    with tempfile.TemporaryDirectory() as directory:
        canonical_path = Path(directory) / "canonical"
        canonical_path.write_bytes(canonical)
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", str(public_key),
             "-signature", str(signature_path), str(canonical_path)],
            capture_output=True,
        )
    if result.returncode != 0:
        errors.append(
            f"{relative}.sig does not verify: "
            + result.stderr.decode("utf-8", "replace").strip()
        )
    else:
        print(f"signature: {relative}.sig OK")


def load(relative):
    path = published / relative
    if not path.is_file():
        errors.append(f"{relative} is missing from the registry branch")
        return None
    return json.loads(path.read_text(encoding="utf-8"))


index = load("index.json")
if index is not None:
    check(index.get("kind") == "re.module-registry-index", "index has the wrong kind")
    check(index.get("schemaVersion") == 2, "index must use schema 2")
    check(index.get("signatureAlgorithm") == "ecdsa-p256-sha256",
          "index uses an unexpected signature algorithm")
    verify("index.json", index, canonical_index(index), registry_key, raw_p1363=False)
    path = "registries/indie/reviewed.json"
    review = load(path)
    verify(path, review, canonical_registry(review), registry_key, raw_p1363=False)
    route = next((item for item in index["registries"] if item["id"] == "indie"), None)
    check(route and route["tier"] == "community" and route["publisher"] == "Indie Studio"
          and route["url"] == "https://example.org/indie/registry.json"
          and route["sha256"] == hashlib.sha256((published / path).read_bytes()).hexdigest(),
          "the external route must keep the reviewed publisher, URL and child digest")
    check((published / path).read_bytes() == (repo / path).read_bytes(),
          "the release rewrote an external child")

child_paths = sorted(published.glob("registries/*/registry.json"))
check(len(child_paths) == 2, f"expected 2 child registries, found {len(child_paths)}")
for child_path in child_paths:
    relative = child_path.relative_to(published).as_posix()
    child = load(relative)
    if child is None:
        continue
    check(child.get("kind") == "re.module-registry", f"{relative} has the wrong kind")
    check(child.get("schemaVersion") == 3, f"{relative} must use registry schema 3")
    verify(relative, child, canonical_registry(child), registry_key, raw_p1363=False)

    registry_id = child_path.parent.name
    if index is not None:
        entry = next(
            (item for item in index.get("registries", []) if item.get("id") == registry_id),
            None,
        )
        check(entry is not None, f"index does not route registry {registry_id}")
        if entry is not None:
            check(
                entry.get("sha256") == hashlib.sha256(child_path.read_bytes()).hexdigest(),
                f"index digest for {registry_id} does not match the child document",
            )

    for module in child.get("modules", []):
        # Both offers share a project. The signature and whole-child pin above are
        # verified independently of the builder, using the unchanged v3 columns.
        check(module.get("project") == {
            "id": "harness.tools", "name": "Harness tools",
            "credits": [{"name": "Harness team", "role": "Maintainer"}],
            "support": "https://example.invalid/help", "maintenance": "experimental",
            **({"logo": "logo.png"} if registry_id == "beta" else {}),
        }, f"{registry_id}: lost or changed project metadata")
        package = module.get("package") or {}
        url = package.get("url", "")
        prefix = f"https://github.com/test/repo/releases/download/{tag}/"
        check(url.startswith(prefix), f"{registry_id}: package url {url!r} is not tag-rooted")
        name = url.rsplit("/", 1)[-1]
        archive = repo / "registries" / registry_id / "packages" / name
        check(archive.is_file(), f"{registry_id}: staged archive {name} is missing")
        if archive.is_file():
            check(
                package.get("sha256") == hashlib.sha256(archive.read_bytes()).hexdigest(),
                f"{registry_id}: package digest for {name} does not match",
            )

revocations = load("revocations.json")
if revocations is not None:
    check(revocations.get("schemaVersion") == 2, "revocations must use schema 2")
    check(revocations.get("domain") == "rook", "revocations must use canonical domain rook")
    check(revocations.get("kind") == "re.module-revocations",
          "revocations has the wrong kind")
    verify("revocations.json", revocations, canonical_revocations(revocations),
           revocation_key, raw_p1363=False)

relays = load("relays.json")
if relays is not None:
    check(relays.get("kind") == "rook-relay-directory", "relays has the wrong kind")
    verify("relays.json", relays, canonical_relays(relays), registry_key, raw_p1363=True)

relay_revocations = load("relay-revocations.json")
if relay_revocations is not None:
    check(relay_revocations.get("kind") == "rook-relay-revocations",
          "relay revocations has the wrong kind")
    verify("relay-revocations.json", relay_revocations,
           canonical_relay_revocations(relay_revocations), registry_key, raw_p1363=True)

feed_root = published / "recipe-packs"
feed_expected = {"index.json", "index.sig"}
if not feed_root.is_dir():
    errors.append("recipe-packs/ is missing from the registry branch")
else:
    feed_names = {path.name for path in feed_root.iterdir()}
    index_path = feed_root / "index.json"
    signature_path = feed_root / "index.sig"
    if not index_path.is_file() or not signature_path.is_file():
        errors.append("recipe-packs/ is missing index.json or index.sig")
    else:
        index_bytes = index_path.read_bytes()
        try:
            feed_index = json.loads(index_bytes)
        except ValueError as error:
            errors.append(f"recipe-packs/index.json is invalid: {error}")
            feed_index = None
        if isinstance(feed_index, dict):
            check(feed_index.get("schema") == 1, "feed index schema is not 1")
            packs = feed_index.get("packs")
            check(isinstance(packs, list) and len(packs) == 1,
                  "feed index does not list exactly one pack")
            ids = set()
            for entry in packs if isinstance(packs, list) else []:
                if not isinstance(entry, dict):
                    errors.append("feed index entry is not an object")
                    continue
                pack_id = entry.get("id")
                name = entry.get("file")
                check(isinstance(pack_id, str) and pack_id not in ids,
                      f"feed index repeats or loses pack id {pack_id!r}")
                if isinstance(pack_id, str):
                    ids.add(pack_id)
                if not isinstance(name, str):
                    errors.append("feed index entry has no file")
                    continue
                feed_expected.add(name)
                pack_path = feed_root / name
                check(pack_path.is_file(), f"recipe-packs/{name} is missing")
                if pack_path.is_file():
                    raw = pack_path.read_bytes()
                    check(entry.get("sha256") == hashlib.sha256(raw).hexdigest(),
                          f"recipe-packs/{name} digest does not match the index")
                    try:
                        pack = json.loads(raw)
                    except ValueError as error:
                        errors.append(f"recipe-packs/{name} is invalid: {error}")
                    else:
                        check(pack.get("id") == pack_id,
                              f"recipe-packs/{name} id does not match the index")
                        check(pack.get("version") == entry.get("version"),
                              f"recipe-packs/{name} version does not match the index")
        try:
            signature = base64.b64decode(
                signature_path.read_text(encoding="ascii").strip(), validate=True
            )
        except (ValueError, base64.binascii.Error, UnicodeDecodeError) as error:
            errors.append(f"recipe-packs/index.sig is not base64: {error}")
        else:
            with tempfile.TemporaryDirectory() as directory:
                signature_file = Path(directory) / "index.sig"
                signature_file.write_bytes(signature)
                result = subprocess.run(
                    ["openssl", "dgst", "-sha256", "-verify", str(module_key),
                     "-signature", str(signature_file), str(index_path)],
                    capture_output=True,
                )
            if result.returncode != 0:
                errors.append(
                    "recipe-packs/index.sig does not verify with the module public key"
                )
            else:
                print("signature: recipe-packs/index.sig OK")
    check(feed_names == feed_expected,
          "recipe-packs/ does not carry exactly the indexed feed files")

if errors:
    for message in errors:
        print(f"test-release-registry: error: {message}", file=sys.stderr)
    sys.exit(1)
PY

  documents=$(find "$work/published" -name '*.json' -type f | wc -l)
  signatures=$(find "$work/published" -name '*.sig' -type f | wc -l)
  feed_documents=$(find "$work/published/recipe-packs" -name '*.json' -type f 2>/dev/null | wc -l)
  [ "$documents" -gt 1 ] || die "the registry branch published no documents"
  # Each in-band document carries its own signature field; the feed adds one detached index.sig
  # for all of its pack documents. A rotation adds an optional detached .sig.next beside the
  # inventory, which is not counted by the *.sig glob above.
  [ "$signatures" -eq "$((documents - feed_documents + 1))" ] ||
    die "published $documents documents (${feed_documents} feed) but only $signatures .sig files"
}

assert_no_key_material() {
  local file
  for file in "$@"; do
    assert_file_has_no_key_material "$file" "output $file"
  done
}

assert_gh_invocations() {
  local tag=$1 line count
  grep -qxF -- "release view $tag --repo test/repo" "$work/gh.log" ||
    die "the release script did not invoke 'gh release view $tag --repo test/repo'"
  line=$(grep -F -- "release create $tag " "$work/gh.log" | head -n 1 || true)
  [ -n "$line" ] || die "the release script did not invoke 'gh release create $tag'"
  count=$(printf '%s\n' "$line" | grep -oF -- '--repo test/repo' | wc -l || true)
  [ "$count" -eq 1 ] || die "gh release create did not pass exactly one --repo test/repo"
}

assert_feed_download() {
  local expected="https://github.com/rookstudio/rook-modules/releases/download/$feed_tag/$feed_asset"
  grep -qF -- "$expected" "$work/curl.log" ||
    die "the release did not fetch $expected with curl"
  grep -qF -- '--fail --location --proto =https --tlsv1.2 --retry 3' "$work/curl.log" ||
    die "the feed download did not use the hardened curl flags"
  grep -qF -- 'release download' "$work/gh.log" &&
    die "the release attempted a cross-repository gh release download"
  return 0
}

download_count() { wc -l < "$work/curl.log"; }

assert_feed_pin() {
  local release asset digest
  read -r release asset digest < <(python3 - "$repo/feeds/recipes.json" <<'PY'
import json
import sys

document = json.loads(open(sys.argv[1], encoding="utf-8").read())
print(document["release"], document["asset"], document["sha256"])
PY
)
  [ "$release" = "$feed_tag" ] || die "the fixture pin release is $release, not $feed_tag"
  [ "$asset" = "$feed_asset" ] || die "the fixture pin asset is $asset, not $feed_asset"
  [ "$digest" = "$feed_digest" ] || die "the pin digest does not match the fixture archive"
  [ "$(sha256sum "$feed_releases/$release/$asset" | cut -d' ' -f1)" = "$digest" ] ||
    die "the pinned feed archive digest does not match the archive"
}

verify_feed() {
  python3 "$repo/scripts/verify-pack-feed.py" \
    --feed "$1" --public-key "$repo/keys/official-module-public.pem"
}

expect_feed_rejected() {
  local label=$1 dir=$2
  if verify_feed "$dir" >/dev/null 2>&1; then
    die "the feed verifier accepted $label"
  fi
}

feed_case="$work/feed-case"
reset_feed_case() {
  rm -rf "$feed_case"
  cp -a "$feed_dir" "$feed_case"
}

verify_feed "$feed_dir" >/dev/null || die "the fixture feed failed verification"

reset_feed_case
printf ' ' >> "$feed_case/external-demo.json"
expect_feed_rejected "a tampered pack digest" "$feed_case"

reset_feed_case
: > "$feed_case/unlisted.json"
expect_feed_rejected "an unlisted feed file" "$feed_case"

reset_feed_case
ln -s index.json "$feed_case/link.json"
expect_feed_rejected "a symlink feed entry" "$feed_case"

reset_feed_case
python3 - "$feed_case/index.json" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
document = json.loads(path.read_bytes())
document["packs"][0]["sha256"] = document["packs"][0]["sha256"].upper()
path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n")
PY
expect_feed_rejected "an uppercase digest" "$feed_case"

reset_feed_case
rm "$feed_case/index.sig"
expect_feed_rejected "a missing signature" "$feed_case"

reset_feed_case
printf 'not base64!\n' > "$feed_case/index.sig"
expect_feed_rejected "invalid signature base64" "$feed_case"
rm -rf "$feed_case"

tag=registry-v2026-12-09.1
if ! release "$tag" --pack-feed feeds/recipes.json > "$work/run.out" 2> "$work/run.err"; then
  printf 'test-release-registry: release %s failed\n' "$tag" >&2
  cat "$work/run.out" "$work/run.err" >&2
  exit 1
fi
assert_no_key_material "$work/run.out" "$work/run.err"

assert_assets "$tag"
assert_feed_pin
assert_branch_documents
verify_branch "$tag"
assert_gh_invocations "$tag"
assert_feed_download

# A revocation entry tampered after signing must fail before any release, tag or branch effect.
cp "$repo/revocations.json" "$work/revocations.original.json"
python3 - "$repo/revocations.json" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
document = json.loads(path.read_bytes())
document["revoked"][0]["reason"] = "tampered after signing"
path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n")
PY
branch_before=$(git --git-dir="$remote" rev-parse "$branch_ref")
tags_before=$(wc -l < "$work/gh.tags")
creates_before=$(grep -cF -- "release create registry-vbad-revocation.1 " "$work/gh.log" || true)
set +e
release registry-vbad-revocation.1 --pack-feed-dir "$feed_dir" \
  > "$work/tampered-revocation.out" 2> "$work/tampered-revocation.err"
tampered_status=$?
set -e
cp "$work/revocations.original.json" "$repo/revocations.json"
[ "$tampered_status" -ne 0 ] || die "a tampered revocation entry was accepted"
grep -qF -- "failed signature verification" "$work/tampered-revocation.err" || {
  printf 'test-release-registry: tampered revocation entry: missing verification error\n' >&2
  cat "$work/tampered-revocation.out" "$work/tampered-revocation.err" >&2
  die "the tampered revocation entry did not fail for the expected reason"
}
[ "$(git --git-dir="$remote" rev-parse "$branch_ref")" = "$branch_before" ] ||
  die "the tampered revocation entry moved the registry branch"
[ "$(wc -l < "$work/gh.tags")" -eq "$tags_before" ] ||
  die "the tampered revocation entry created a release"
[ "$(grep -cF -- "release create registry-vbad-revocation.1 " "$work/gh.log" || true)" = "$creates_before" ] ||
  die "the tampered revocation entry invoked gh release create"
assert_no_key_material "$work/tampered-revocation.out" "$work/tampered-revocation.err"

# Under the official repository identity, a key file taken from the tagged tree with a different
# fingerprint is refused before any release-side tool runs.
openssl ecparam -name prime256v1 -genkey -noout -out "$work/private/substitute.pem" 2>/dev/null
openssl pkey -in "$work/private/substitute.pem" -pubout \
  -out "$work/private/substitute-public.pem" 2>/dev/null
branch_before=$(git --git-dir="$remote" rev-parse "$branch_ref")
tags_before=$(wc -l < "$work/gh.tags")
gh_before=$(wc -l < "$work/gh.log")
curl_before=$(download_count)
set +e
release_in_repo "rookstudio/rook-registry" registry-vbad-official.1 \
  --public-key "$work/private/substitute-public.pem" \
  > "$work/official.out" 2> "$work/official.err"
official_status=$?
set -e
[ "$official_status" -ne 0 ] || die "an official repository release accepted a substituted key"
grep -qF -- "official registry public key" "$work/official.err" &&
  grep -qF -- "a22393037c961f0c3066d21d07c73ad275f1a38e30c1a3b7bdc5b245454e7f6f" \
    "$work/official.err" || {
  printf 'test-release-registry: official key substitution: missing fingerprint error\n' >&2
  cat "$work/official.out" "$work/official.err" >&2
  die "the official key substitution did not fail for the expected reason"
}
[ "$(git --git-dir="$remote" rev-parse "$branch_ref")" = "$branch_before" ] ||
  die "the official key substitution moved the registry branch"
[ "$(wc -l < "$work/gh.tags")" -eq "$tags_before" ] ||
  die "the official key substitution created a release"
[ "$(wc -l < "$work/gh.log")" -eq "$gh_before" ] ||
  die "the official key substitution invoked gh before verifying the key"
[ "$(download_count)" -eq "$curl_before" ] ||
  die "the official key substitution invoked curl before verifying the key"
assert_no_key_material "$work/official.out" "$work/official.err"

pins_root="$work/pins"

make_pin() {
  local dir=$1 release_tag=$2 asset=$3 digest=$4
  mkdir -p "$dir"
  cat > "$dir/recipes.json" <<JSON
{
  "schemaVersion": 1,
  "id": "recipes",
  "release": "$release_tag",
  "asset": "$asset",
  "sha256": "$digest"
}
JSON
  printf '%s\n' "$dir/recipes.json"
}

make_bad_archive() {
  local archive=$1 mode=$2
  python3 - "$archive" "$mode" <<'PY'
import io
import sys
import tarfile

path, mode = sys.argv[1], sys.argv[2]
data = b'{"schema":1,"kind":"game-pack","id":"bad","version":"1.0.0","game":{"storageKey":"bad"}}\n'


def add(tar, name, kind="file"):
    info = tarfile.TarInfo(name)
    if kind == "file":
        info.size = len(data)
        info.mode = 0o644
        tar.addfile(info, io.BytesIO(data))
    elif kind == "sym":
        info.type = tarfile.SYMTYPE
        info.linkname = "index.json"
        info.mode = 0o777
        tar.addfile(info)
    elif kind == "hard":
        info.type = tarfile.LNKTYPE
        info.linkname = "recipe-packs/index.json"
        info.mode = 0o644
        tar.addfile(info)


with tarfile.open(path, "w:gz") as tar:
    if mode == "parent":
        add(tar, "recipe-packs/../evil.json")
    elif mode == "absolute":
        add(tar, "/recipe-packs/index.json")
    elif mode == "symlink":
        add(tar, "recipe-packs/link.json", "sym")
    elif mode == "hardlink":
        add(tar, "recipe-packs/hard.json", "hard")
    elif mode == "nested":
        add(tar, "recipe-packs/sub/index.json")
    elif mode == "outside":
        add(tar, "evil/index.json")
    else:
        raise SystemExit(f"unknown mode {mode}")
PY
}

expect_feed_failure() {
  local label=$1 tag=$2 expected=$3 pin=$4
  local branch_before tags_before index_before status
  branch_before=$(git --git-dir="$remote" rev-parse "$branch_ref")
  tags_before=$(wc -l < "$work/gh.tags")
  index_before=$(sha256sum "$repo/index.json" | cut -d' ' -f1)
  set +e
  release "$tag" --pack-feed "$pin" > "$work/fail.out" 2> "$work/fail.err"
  status=$?
  set -e
  [ "$status" -ne 0 ] || die "$label was accepted"
  grep -qF -- "$expected" "$work/fail.err" || {
    printf 'test-release-registry: %s: missing error %s\n' "$label" "$expected" >&2
    cat "$work/fail.out" "$work/fail.err" >&2
    die "$label did not fail for the expected reason"
  }
  [ "$(git --git-dir="$remote" rev-parse "$branch_ref")" = "$branch_before" ] ||
    die "$label moved the registry branch"
  [ "$(wc -l < "$work/gh.tags")" -eq "$tags_before" ] || die "$label created a release"
  [ ! -d "$assets/$tag" ] || die "$label published assets"
  [ "$(sha256sum "$repo/index.json" | cut -d' ' -f1)" = "$index_before" ] ||
    die "$label rebuilt the generated index"
  assert_no_key_material "$work/fail.out" "$work/fail.err"
}

expect_version_failure() {
  local label=$1 tag=$2 expected=$3
  local branch_before tags_before creates_before status
  branch_before=$(git --git-dir="$remote" rev-parse "$branch_ref")
  tags_before=$(wc -l < "$work/gh.tags")
  creates_before=$(grep -cF -- "release create $tag " "$work/gh.log" || true)
  set +e
  release "$tag" --pack-feed-dir "$feed_dir" > "$work/version-fail.out" 2> "$work/version-fail.err"
  status=$?
  set -e
  [ "$status" -ne 0 ] || die "$label was accepted"
  grep -qF -- "$expected" "$work/version-fail.err" || {
    printf 'test-release-registry: %s: missing error %s\n' "$label" "$expected" >&2
    cat "$work/version-fail.out" "$work/version-fail.err" >&2
    die "$label did not fail for the expected reason"
  }
  [ "$(git --git-dir="$remote" rev-parse "$branch_ref")" = "$branch_before" ] ||
    die "$label moved the registry branch"
  [ "$(wc -l < "$work/gh.tags")" -eq "$tags_before" ] || die "$label created a release"
  [ ! -d "$assets/$tag" ] || die "$label published assets"
  [ "$(grep -cF -- "release create $tag " "$work/gh.log" || true)" = "$creates_before" ] ||
    die "$label invoked gh release create"
  assert_no_key_material "$work/version-fail.out" "$work/version-fail.err"
}

template_pin=$(make_pin "$pins_root/template" "$feed_tag" "$feed_asset" "$(printf '0%.0s' {1..64})")
curl_before=$(download_count)
expect_feed_failure "template pin" registry-vbad-template.1 "unpinned template" "$template_pin"
[ "$(download_count)" -eq "$curl_before" ] ||
  die "the template pin triggered a feed download"

wrong_digest_pin=$(make_pin "$pins_root/wrong-digest" "$feed_tag" "$feed_asset" "$(printf '1%.0s' {1..64})")
expect_feed_failure "wrong pin digest" registry-vbad-digest.1 \
  "does not match the pin" "$wrong_digest_pin"

for mode in parent absolute symlink hardlink nested outside; do
  bad_tag="modules-vbad-$mode.1"
  bad_asset="recipe-packs-$bad_tag.tar.gz"
  mkdir -p "$feed_releases/$bad_tag"
  make_bad_archive "$feed_releases/$bad_tag/$bad_asset" "$mode"
  bad_digest=$(sha256sum "$feed_releases/$bad_tag/$bad_asset" | cut -d' ' -f1)
  bad_pin=$(make_pin "$pins_root/archive-$mode" "$bad_tag" "$bad_asset" "$bad_digest")
  case "$mode" in
    parent|absolute) expected="unsafe member" ;;
    symlink|hardlink) expected="is a link" ;;
    nested) expected="nested member" ;;
    outside) expected="outside recipe-packs/" ;;
  esac
  expect_feed_failure "archive $mode" "registry-vbad-$mode.1" "$expected" "$bad_pin"
done

wrong_feed_source="$work/wrong-feed"
mkdir -p "$wrong_feed_source"
cp -a "$feed_dir" "$wrong_feed_source/recipe-packs"
openssl dgst -sha256 -sign "$work/private/module-wrong.pem" \
  -out "$work/wrong-index.sig.der" "$wrong_feed_source/recipe-packs/index.json"
base64 -w0 "$work/wrong-index.sig.der" > "$wrong_feed_source/recipe-packs/index.sig"
printf '\n' >> "$wrong_feed_source/recipe-packs/index.sig"
wrong_tag=modules-vbad-signature.1
wrong_asset="recipe-packs-$wrong_tag.tar.gz"
mkdir -p "$feed_releases/$wrong_tag"
tar -C "$wrong_feed_source" -czf "$feed_releases/$wrong_tag/$wrong_asset" recipe-packs
wrong_feed_digest=$(sha256sum "$feed_releases/$wrong_tag/$wrong_asset" | cut -d' ' -f1)
wrong_key_pin=$(make_pin "$pins_root/wrong-key" "$wrong_tag" "$wrong_asset" "$wrong_feed_digest")
expect_feed_failure "wrong feed signing key" registry-vbad-signature.1 \
  "does not verify" "$wrong_key_pin"


branch_before=$(git --git-dir="$remote" rev-parse "$branch_ref")
index_before=$(sha256sum "$repo/index.json" | cut -d' ' -f1)
index_mtime_before=$(stat -c %y "$repo/index.json")
# The native package gate is before the tag: a rejected package must not create a release or a
# branch commit, even when the JSON registry and feed are otherwise valid.
if FAKE_RL_REJECT=1 release registry-vbad-package.1 --pack-feed feeds/recipes.json \
    > "$work/package-fail.out" 2> "$work/package-fail.err"; then
  die "a rejected package passed the publication gate"
fi
grep -qF -- "failed the publication gate" "$work/package-fail.err" || {
  cat "$work/package-fail.out" "$work/package-fail.err" >&2
  die "the rejected package did not explain the publication gate"
}
[ "$(grep -cF -- "release create registry-vbad-package.1 " "$work/gh.log" || true)" = 0 ] ||
  die "the rejected package created a GitHub release"

creates_before=$(grep -cF -- "release create $tag " "$work/gh.log" || true)
[ "$creates_before" -ge 1 ] || die "fake gh never saw a release creation"

set +e
release "$tag" --pack-feed feeds/recipes.json > "$work/again.out" 2> "$work/again.err"
again_status=$?
set -e
[ "$again_status" -ne 0 ] || die "a second release with the immutable tag $tag was accepted"
grep -q 'already exists' "$work/again.err" ||
  die "the repeated release did not explain that $tag already exists"
assert_no_key_material "$work/again.out" "$work/again.err"
[ "$(git --git-dir="$remote" rev-parse "$branch_ref")" = "$branch_before" ] ||
  die "the refused release rewrote the registry branch"
[ "$(sha256sum "$repo/index.json" | cut -d' ' -f1)" = "$index_before" ] ||
  die "the refused release rewrote the generated index"
[ "$(stat -c %y "$repo/index.json")" = "$index_mtime_before" ] ||
  die "the refused release rebuilt the generated index"
[ "$(grep -cF -- "release create $tag " "$work/gh.log" || true)" = "$creates_before" ] ||
  die "the refused release created another GitHub release"
[ "$(grep -cF -- "release view $tag" "$work/gh.log" || true)" -ge 2 ] ||
  die "the repeated release did not check gh release view before publishing"

tag2=registry-v2026-12-09.2
if ! release "$tag2" --pack-feed feeds/recipes.json > "$work/run2.out" 2> "$work/run2.err"; then
  printf 'test-release-registry: release %s failed\n' "$tag2" >&2
  cat "$work/run2.out" "$work/run2.err" >&2
  exit 1
fi
assert_no_key_material "$work/run2.out" "$work/run2.err"
assert_assets "$tag"
assert_assets "$tag2"
assert_feed_pin
assert_branch_documents
[ "$(git --git-dir="$remote" rev-list --count "$branch_ref")" -eq 2 ] ||
  die "the second release did not append exactly one branch commit"
[ "$(git --git-dir="$remote" rev-parse "$branch_ref^")" = "$branch_before" ] ||
  die "the second release rewrote the branch history instead of appending"
verify_branch "$tag2"
assert_gh_invocations "$tag2"
assert_feed_download

branch_before3=$(git --git-dir="$remote" rev-parse "$branch_ref")
downloads_before3=$(download_count)
tag3=registry-v2026-12-09.3
if ! release "$tag3" --pack-feed-dir "$feed_dir" > "$work/run3.out" 2> "$work/run3.err"; then
  printf 'test-release-registry: offline release %s failed\n' "$tag3" >&2
  cat "$work/run3.out" "$work/run3.err" >&2
  exit 1
fi
assert_no_key_material "$work/run3.out" "$work/run3.err"
[ "$(download_count)" -eq "$downloads_before3" ] ||
  die "the --pack-feed-dir release performed a feed download"
assert_assets "$tag3"
assert_branch_documents
[ "$(git --git-dir="$remote" rev-list --count "$branch_ref")" -eq 3 ] ||
  die "the offline --pack-feed-dir release did not append exactly one branch commit"
[ "$(git --git-dir="$remote" rev-parse "$branch_ref^")" = "$branch_before3" ] ||
  die "the offline release rewrote the branch history instead of appending"
verify_branch "$tag3"
assert_gh_invocations "$tag3"

# The version guard refuses regressions before a release or branch mutation. It runs after the
# child registries are rebuilt, so these failures may rewrite the generated index; no release or
# branch effect is allowed.
alpha_entry="$repo/registries/alpha/modules/alpha.json"
cp "$alpha_entry" "$work/alpha-entry.json"
mkdir -p "$work/alpha-0.9.0"
printf '{"id":"alpha","version":"0.9.0"}\n' > "$work/alpha-0.9.0/module.json"
tar -C "$work/alpha-0.9.0" -czf "$repo/registries/alpha/packages/alpha-0.9.0.tar.gz" module.json
python3 - "$alpha_entry" <<'PY'
import json
import sys

path = sys.argv[1]
document = json.loads(open(path, encoding="utf-8").read())
document["version"] = "0.9.0"
document["package"]["url"] = "packages/alpha-0.9.0.tar.gz"
open(path, "w", encoding="utf-8").write(json.dumps(document, indent=2) + "\n")
PY
expect_version_failure "registry downgrade" registry-vbad-downgrade.1 "would downgrade"
cp "$work/alpha-entry.json" "$alpha_entry"
rm -f "$repo/registries/alpha/packages/alpha-0.9.0.tar.gz"

cp "$repo/registries/alpha/packages/alpha-1.0.0.tar.gz" "$work/alpha-1.0.0-original.tar.gz"
mkdir -p "$work/alpha-mutable"
printf '{"id":"alpha","version":"1.0.0","mutable":true}\n' > "$work/alpha-mutable/module.json"
tar -C "$work/alpha-mutable" -czf "$repo/registries/alpha/packages/alpha-1.0.0.tar.gz" module.json
expect_version_failure "mutable same version" registry-vbad-mutable.1 "changes package digest"
cp "$work/alpha-1.0.0-original.tar.gz" "$repo/registries/alpha/packages/alpha-1.0.0.tar.gz"

cp -a "$indie" "$work/indie-original"
review_indie "$(printf replacement | sha256sum | cut -d' ' -f1)"
expect_version_failure "mutable community package" registry-vbad-community.1 "changes package digest"
cp "$work/indie-original/"*.json "$indie/"

# Official add-ons publication: the release script asks the official-addons builder to sign the
# candidate inventory, verifies it independently, then publishes inventory.v1.json with its
# detached .sig (and .sig.next during a rotation) beside the index and child registries.
official_common=(
  --official-addons
  --official-addons-channel stable
  --official-addons-rid linux-x64
  --official-addons-issued-at 2026-12-10T00:00:00Z
  --official-addons-expires-at 2026-12-19T00:00:00Z
  --host-release "$work/host-release.json"
  --update-key "$work/private/update.pem"
  --update-public-key "$work/private/update-public.pem"
  --official-addons-builder "$work/fake-official-addons-builder.sh"
  --inventory-tool "$work/fake-inventory-tool"
  --rook-root "$work/no-rook"
)

assert_official_inventory() {
  local generation=$1 rotation=$2 rid=${3:-linux-x64}
  git --git-dir="$remote" show "$branch_ref:official-addons/stable/$rid/inventory.v1.json" \
    > "$work/branch-official.json"
  python3 - "$work/branch-official.json" "$generation" "$rid" <<'PY'
import json
import sys

document = json.load(open(sys.argv[1], encoding="utf-8"))
expected_generation = int(sys.argv[2])
expected_rid = sys.argv[3]
assert document.get("channel") == "stable", document
assert document.get("rid") == expected_rid, document
assert document.get("generation") == expected_generation, document
PY
  [ -s "$work/branch-official.json" ]
  git --git-dir="$remote" show "$branch_ref:official-addons/stable/$rid/inventory.v1.json.sig" \
    > "$work/branch-official.sig"
  [ -s "$work/branch-official.sig" ]
  if [ "$rotation" -eq 1 ]; then
    git --git-dir="$remote" show "$branch_ref:official-addons/stable/$rid/inventory.v1.json.sig.next" \
      > "$work/branch-official.sig.next"
    [ -s "$work/branch-official.sig.next" ]
  else
    ! git --git-dir="$remote" cat-file -e \
      "$branch_ref:official-addons/stable/$rid/inventory.v1.json.sig.next" 2>/dev/null
  fi
  assert_file_has_no_key_material "$work/branch-official.json" "published official-addons inventory"
  assert_file_has_no_key_material "$work/branch-official.sig" "published official-addons signature"
}

expect_official_failure() {
  local label=$1 tag=$2 expected=$3
  shift 3
  local branch_before tags_before creates_before status
  branch_before=$(git --git-dir="$remote" rev-parse "$branch_ref")
  tags_before=$(wc -l < "$work/gh.tags")
  creates_before=$(grep -cF -- "release create $tag " "$work/gh.log" || true)
  set +e
  release "$tag" "$@" > "$work/official-fail.out" 2> "$work/official-fail.err"
  status=$?
  set -e
  [ "$status" -ne 0 ] || die "$label was accepted"
  grep -qF -- "$expected" "$work/official-fail.err" || {
    printf 'test-release-registry: %s: missing error %s\n' "$label" "$expected" >&2
    cat "$work/official-fail.out" "$work/official-fail.err" >&2
    die "$label did not fail for the expected reason"
  }
  [ "$(git --git-dir="$remote" rev-parse "$branch_ref")" = "$branch_before" ] ||
    die "$label moved the registry branch"
  [ "$(wc -l < "$work/gh.tags")" -eq "$tags_before" ] || die "$label created a release"
  [ "$(grep -cF -- "release create $tag " "$work/gh.log" || true)" -eq "$creates_before" ] ||
    die "$label called gh release create"
  [ ! -d "$assets/$tag" ] || die "$label published assets"
  assert_no_key_material "$work/official-fail.out" "$work/official-fail.err"
}

tag4=registry-v2026-12-10.1
branch_before4=$(git --git-dir="$remote" rev-parse "$branch_ref")
if ! release "$tag4" --pack-feed-dir "$feed_dir" --official-addons-generation 1 \
    "${official_common[@]}" > "$work/run4.out" 2> "$work/run4.err"; then
  printf 'test-release-registry: official-addons release %s failed\n' "$tag4" >&2
  cat "$work/run4.out" "$work/run4.err" >&2
  exit 1
fi
assert_no_key_material "$work/run4.out" "$work/run4.err"
grep -qF -- "official-addons: https://raw.githubusercontent.com/test/repo/registry/official-addons/stable/linux-x64/inventory.v1.json" \
  "$work/run4.out" || die "the official-addons release did not print the per-RID feed URL"
grep -qF -- "module registry verify" "$work/rl.log" ||
  die "the release did not run native registry verification before gh release create"
assert_assets "$tag4"
assert_branch_documents 1 0
[ "$(git --git-dir="$remote" rev-list --count "$branch_ref")" -eq 4 ] ||
  die "the official-addons release did not append exactly one branch commit"
[ "$(git --git-dir="$remote" rev-parse "$branch_ref^")" = "$branch_before4" ] ||
  die "the official-addons release rewrote the branch history instead of appending"
verify_branch "$tag4"
assert_official_inventory 1 0
assert_gh_invocations "$tag4"

branch_before5=$(git --git-dir="$remote" rev-parse "$branch_ref")
tag5=registry-v2026-12-10.2
if ! release "$tag5" --pack-feed-dir "$feed_dir" "${official_common[@]}" \
    --update-previous-key "$work/private/update-previous.pem" \
    --update-previous-anchor-sha256 "$update_previous_anchor_sha256" \
    > "$work/run5.out" 2> "$work/run5.err"; then
  printf 'test-release-registry: rotation release %s failed\n' "$tag5" >&2
  cat "$work/run5.out" "$work/run5.err" >&2
  exit 1
fi
assert_no_key_material "$work/run5.out" "$work/run5.err"
assert_assets "$tag5"
assert_branch_documents 1 1
[ "$(git --git-dir="$remote" rev-list --count "$branch_ref")" -eq 5 ] ||
  die "the rotation release did not append exactly one branch commit"
[ "$(git --git-dir="$remote" rev-parse "$branch_ref^")" = "$branch_before5" ] ||
  die "the rotation release rewrote the branch history instead of appending"
verify_branch "$tag5"
assert_official_inventory 2 1
grep -qF -- "build stable 2 linux-x64" "$work/official.log" ||
  die "the rotation release did not advance the official-addons generation"
assert_gh_invocations "$tag5"

cat > "$work/host-release-win.json" <<'JSON'
{
  "schemaVersion": 1,
  "kind": "rook.release-inventory",
  "releaseId": "rook-host-win-x64",
  "rid": "win-x64",
  "entries": [
    {
      "id": "library",
      "version": "1.0.0"
    }
  ]
}
JSON

# Publishing a second RID on the same channel must keep the first RID and start its own generation.
branch_before6=$(git --git-dir="$remote" rev-parse "$branch_ref")
tag6=registry-v2026-12-10.3
if ! release "$tag6" --pack-feed-dir "$feed_dir" "${official_common[@]}" \
    --official-addons-rid win-x64 --host-release "$work/host-release-win.json" \
    > "$work/run6.out" 2> "$work/run6.err"; then
  printf 'test-release-registry: second-RID release %s failed\n' "$tag6" >&2
  cat "$work/run6.out" "$work/run6.err" >&2
  exit 1
fi
assert_no_key_material "$work/run6.out" "$work/run6.err"
grep -qF -- "official-addons: https://raw.githubusercontent.com/test/repo/registry/official-addons/stable/win-x64/inventory.v1.json" \
  "$work/run6.out" || die "the second-RID release did not print the win-x64 feed URL"
assert_assets "$tag6"
assert_branch_documents 1 1 linux-x64 win-x64
[ "$(git --git-dir="$remote" rev-list --count "$branch_ref")" -eq 6 ] ||
  die "the second-RID release did not append exactly one branch commit"
[ "$(git --git-dir="$remote" rev-parse "$branch_ref^")" = "$branch_before6" ] ||
  die "the second-RID release rewrote the branch history instead of appending"
verify_branch "$tag6"
assert_official_inventory 1 0 win-x64
assert_official_inventory 2 1 linux-x64
grep -qF -- "build stable 1 win-x64" "$work/official.log" ||
  die "the second-RID release did not start a separate generation"
assert_gh_invocations "$tag6"

# Closed failure cases: generation rollback, RID mismatch, wrong/identical update keys, a failed
# builder, invalid source pairing and a bad index route never create a release or move the branch.
expect_official_failure "official-addons generation rollback" \
  registry-vbad-official-generation.1 "must be greater than the published generation 2" \
  --pack-feed-dir "$feed_dir" "${official_common[@]}" --official-addons-generation 2

expect_official_failure "official-addons RID mismatch" \
  registry-vbad-official-rid.1 "does not match the official-addons RID" \
  --pack-feed-dir "$feed_dir" "${official_common[@]}" \
  --official-addons-generation 3 --host-release "$work/host-release-win.json"

expect_official_failure "official-addons update key mismatch" \
  registry-vbad-official-key.1 "does not match" \
  --pack-feed-dir "$feed_dir" "${official_common[@]}" \
  --official-addons-generation 3 --update-key "$work/private/module.pem"

update_public_anchor_sha256=$(openssl pkey -pubin -in "$work/private/update-public.pem" -pubout 2>/dev/null | sha256sum | cut -d' ' -f1)
expect_official_failure "official-addons identical rotation keys" \
  registry-vbad-official-same-key.1 "current and previous update anchors must be distinct" \
  --pack-feed-dir "$feed_dir" "${official_common[@]}" \
  --official-addons-generation 3 \
  --update-previous-key "$work/private/update.pem" \
  --update-previous-anchor-sha256 "$update_public_anchor_sha256"

FAKE_OFFICIAL_BUILDER_FAIL=1 expect_official_failure \
  "official-addons builder failure" registry-vbad-official-builder.1 \
  "could not build/sign the official-addons inventory" \
  --pack-feed-dir "$feed_dir" "${official_common[@]}" --official-addons-generation 3

alpha_source="$repo/registries/alpha/source.json"
cp "$alpha_source" "$work/alpha-source.json"
python3 - "$alpha_source" <<'PY'
import json
import sys

path = sys.argv[1]
document = json.load(open(path, encoding="utf-8"))
document["url"] = "registries/missing/registry.json"
open(path, "w", encoding="utf-8").write(json.dumps(document, indent=2) + "\n")
PY
expect_official_failure "bad index route" registry-vbad-route.1 "route" \
  --pack-feed-dir "$feed_dir" "${official_common[@]}" --official-addons-generation 3
cp "$work/alpha-source.json" "$alpha_source"

python3 - "$alpha_source" <<'PY'
import json
import sys

path = sys.argv[1]
document = json.load(open(path, encoding="utf-8"))
document["id"] = "alpha-mismatch"
open(path, "w", encoding="utf-8").write(json.dumps(document, indent=2) + "\n")
PY
expect_official_failure "source id pairing" registry-vbad-source-pair.1 "does not match directory" \
  --pack-feed-dir "$feed_dir"
cp "$work/alpha-source.json" "$alpha_source"

python3 - "$alpha_source" <<'PY'
import json
import sys

path = sys.argv[1]
document = json.load(open(path, encoding="utf-8"))
document["developerOnly"] = True
document["channel"] = "developer"
open(path, "w", encoding="utf-8").write(json.dumps(document, indent=2) + "\n")
PY
expect_official_failure "developer source pairing" registry-vbad-source-dev-pair.1 "developer-only channel pairing" \
  --pack-feed-dir "$feed_dir"
cp "$work/alpha-source.json" "$alpha_source"

[ "$(git --git-dir="$remote" rev-list --count "$branch_ref")" -eq 6 ] ||
  die "official-addons failure cases mutated the registry branch"

printf 'RELEASE REGISTRY E2E OK\n'
