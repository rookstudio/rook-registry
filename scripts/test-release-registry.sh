#!/usr/bin/env bash
# Hermetic end-to-end test for scripts/release-registry.sh.
#
# The harness builds a throwaway repository with two tiny staged registries, generates throwaway
# ECDSA P-256 registry and revocation keys with openssl, points `origin` at a bare local remote and
# puts a fake `gh` first in PATH. It then runs the real release script for a test tag and checks:
#
#   * every staged archive reaches the release payload;
#   * the registry branch carries index.json, every child registry, revocations.json, relays.json
#     and relay-revocations.json, and no package bytes;
#   * every document's in-band signature is extracted to `<document>.sig` and verified with
#     openssl against the matching test public key;
#   * published package URLs and digests match the staged archives;
#   * private key material never reaches the output;
#   * a repeated tag is refused as immutable without changing the branch or generated index;
#   * a later distinct tag appends one commit and keeps the earlier release assets intact.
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

assert_p256 -in "$work/private/registry.pem"
assert_p256 -pubin -in "$repo/keys/official-registry-public.pem"
assert_p256 -in "$work/private/revocation.pem"
assert_p256 -pubin -in "$repo/keys/official-revocation-public.pem"

pem_body_prefix() { grep -v '^-----' "$1" | tr -d '\n' | cut -c1-40; }
registry_secret=$(pem_body_prefix "$work/private/registry.pem")
revocation_secret=$(pem_body_prefix "$work/private/revocation.pem")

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
  "package": {
    "url": "packages/$id-1.0.0.tar.gz"
  },
  "minHostApi": 2
}
JSON
}

make_registry alpha game game
make_registry beta extension extension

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

# Build the revocation document with the throwaway revocation key. The release script only
# verifies it, so the signature and the public key must already agree.
"$repo/scripts/build-revocations.sh" \
  --key "$work/private/revocation.pem" \
  --public-key "$repo/keys/official-revocation-public.pem" >/dev/null

git -C "$repo" init -q
git -C "$repo" symbolic-ref HEAD refs/heads/main
git -C "$repo" config user.name "Release Harness"
git -C "$repo" config user.email "release-harness@example.invalid"
git -C "$repo" config commit.gpgsign false
git -C "$repo" config tag.gpgsign false
git -C "$repo" add -A
# Staged archives are gitignored in normal development; a release tree commits them explicitly.
git -C "$repo" add -f registries/alpha/packages/alpha-1.0.0.tar.gz \
  registries/beta/packages/beta-1.0.0.tar.gz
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
: > "$work/gh.log"
: > "$work/gh.tags"

release() {
  (
    cd "$repo" &&
      PATH="$fakebin:$PATH" \
      GH_LOG="$work/gh.log" \
      GH_TAGS="$work/gh.tags" \
      GH_ASSETS="$assets" \
      ./scripts/release-registry.sh "$1" \
        --key "$work/private/registry.pem" \
        --public-key keys/official-registry-public.pem \
        --repo test/repo \
        --branch registry
  )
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
  return 0
}

assert_assets() {
  local tag=$1 dir expected actual archive name file
  dir="$assets/$tag"
  [ -d "$dir" ] || die "$tag: fake gh never received a release"
  expected=$(
    while IFS= read -r -d '' archive; do
      basename -- "$archive"
    done < <(find "$repo/registries" -path '*/packages/*.tar.gz' -type f -print0 | sort -z) |
      sort
  )
  [ -n "$expected" ] || die "the fixture staged no package archives"
  actual=$(find "$dir" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort)
  if [ "$actual" != "$expected" ]; then
    printf 'test-release-registry: %s release payload mismatch\n' "$tag" >&2
    diff -u <(printf '%s\n' "$expected") <(printf '%s\n' "$actual") >&2 || true
    die "$tag: release payload does not carry exactly the staged archives"
  fi
  while IFS= read -r -d '' archive; do
    name=$(basename -- "$archive")
    cmp -s -- "$archive" "$dir/$name" || die "$tag: asset $name differs from the staged archive"
  done < <(find "$repo/registries" -path '*/packages/*.tar.gz' -type f -print0 | sort -z)
  while IFS= read -r -d '' file; do
    assert_file_has_no_key_material "$file" "$tag/$file"
  done < <(find "$dir" -mindepth 1 -maxdepth 1 -type f -print0)
}

expected_branch_documents() {
  printf '%s\n' \
    index.json \
    registries/alpha/registry.json \
    registries/beta/registry.json \
    relay-revocations.json \
    relays.json \
    revocations.json
}

assert_branch_documents() {
  local expected actual path
  expected=$(expected_branch_documents | sort)
  actual=$(git --git-dir="$remote" ls-tree -r --name-only "$branch_ref" | sort)
  if [ "$actual" != "$expected" ]; then
    printf 'test-release-registry: registry branch content mismatch\n' >&2
    diff -u <(expected_branch_documents | sort) <(printf '%s\n' "$actual") >&2 || true
    die "the registry branch does not carry exactly the expected documents"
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
repo = Path(sys.argv[4])
tag = sys.argv[5]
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
        ]))
    return ("\n".join(lines) + "\n").encode("utf-8")


def canonical_revocations(document):
    return "\n".join([
        document["kind"], str(document["schemaVersion"]),
        document["issuedAt"], document["expiresAt"],
    ]).encode("utf-8") + b"\n"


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
    check(index.get("signatureAlgorithm") == "ecdsa-p256-sha256",
          "index uses an unexpected signature algorithm")
    verify("index.json", index, canonical_index(index), registry_key, raw_p1363=False)

child_paths = sorted(published.glob("registries/*/registry.json"))
check(len(child_paths) == 2, f"expected 2 child registries, found {len(child_paths)}")
for child_path in child_paths:
    relative = child_path.relative_to(published).as_posix()
    child = load(relative)
    if child is None:
        continue
    check(child.get("kind") == "re.module-registry", f"{relative} has the wrong kind")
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

if errors:
    for message in errors:
        print(f"test-release-registry: error: {message}", file=sys.stderr)
    sys.exit(1)
PY

  documents=$(find "$work/published" -name '*.json' -type f | wc -l)
  signatures=$(find "$work/published" -name '*.sig' -type f | wc -l)
  [ "$documents" -gt 0 ] || die "the registry branch published no documents"
  [ "$documents" -eq "$signatures" ] ||
    die "published $documents documents but only $signatures .sig files"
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

tag=registry-v2026-12-09.1
if ! release "$tag" > "$work/run.out" 2> "$work/run.err"; then
  printf 'test-release-registry: release %s failed\n' "$tag" >&2
  cat "$work/run.out" "$work/run.err" >&2
  exit 1
fi
assert_no_key_material "$work/run.out" "$work/run.err"

assert_assets "$tag"
assert_branch_documents
verify_branch "$tag"
assert_gh_invocations "$tag"

branch_before=$(git --git-dir="$remote" rev-parse "$branch_ref")
index_before=$(sha256sum "$repo/index.json" | cut -d' ' -f1)
index_mtime_before=$(stat -c %y "$repo/index.json")
creates_before=$(grep -cF -- "release create $tag " "$work/gh.log" || true)
[ "$creates_before" -ge 1 ] || die "fake gh never saw a release creation"

set +e
release "$tag" > "$work/again.out" 2> "$work/again.err"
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
if ! release "$tag2" > "$work/run2.out" 2> "$work/run2.err"; then
  printf 'test-release-registry: release %s failed\n' "$tag2" >&2
  cat "$work/run2.out" "$work/run2.err" >&2
  exit 1
fi
assert_no_key_material "$work/run2.out" "$work/run2.err"
assert_assets "$tag"
assert_assets "$tag2"
assert_branch_documents
[ "$(git --git-dir="$remote" rev-list --count "$branch_ref")" -eq 2 ] ||
  die "the second release did not append exactly one branch commit"
[ "$(git --git-dir="$remote" rev-parse "$branch_ref^")" = "$branch_before" ] ||
  die "the second release rewrote the branch history instead of appending"
verify_branch "$tag2"
assert_gh_invocations "$tag2"

printf 'RELEASE REGISTRY E2E OK\n'
