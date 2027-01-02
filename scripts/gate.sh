#!/usr/bin/env bash
# Offline gate for the registry sources.
#
# Validates every registries/*/source.json and modules/*.json, checks that staged archives exist
# when a packages/ directory is present, and builds every child registry unsigned into a temporary
# copy with scripts/build-registry.py. It also validates relays/source.json and relays/revoked.json
# and builds the relay directory and relay revocation feed unsigned in the same temporary
# directory. The tracked tree is never rewritten, and the gate needs neither the release key nor
# network access.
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
  ' "$source_path" >/dev/null; then
    fail "$source_path: developerOnly true and channel developer must be paired with enabled false"
    skip_build[$registry_dir]=invalid
    continue
  fi

  source_id=$(jq -r '.id' "$source_path")
  [ "$source_id" = "$registry_dir" ] ||
    fail "$source_path: id '$source_id' does not match directory '$registry_dir'"

  if [ "$(jq -r '.external // false' "$source_path")" = true ]; then
    if jq -e '.enabled != false' "$source_path" >/dev/null; then
      python3 scripts/check-community-submission.py --source "$source_path" \
        --registry "registries/$registry_dir/reviewed.json" ||
        fail "$source_path: invalid community submission"
    fi
    skip_build[$registry_dir]=external
  elif [ "$(jq -r '.enabled != false' "$source_path")" != true ]; then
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
    (.kind == "game" or .kind == "extension" or .kind == "assets") and
    (.package | type == "object") and
    (.package.url | type == "string" and length > 0) and
    (.license | type == "string" and length > 0) and
    (.minHostApi | type == "number" and . >= 1 and . == floor) and
    ((.dependencies // []) | type == "array") and
    (.kind != "assets" or ((.dependencies // []) | length == 0))
  ' "$module" >/dev/null; then
    fail "$module: id, version, kind, package.url, license, minHostApi and asset dependencies are required and must be valid"
    continue
  fi

  module_id=$(jq -r '.id' "$module")
  module_version=$(jq -r '.version' "$module")
  case "$module_id" in
    "$registry_dir"|"$registry_dir".*) ;;
    *) fail "$module: id '$module_id' is outside the '$registry_dir' namespace" ;;
  esac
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
  expected_package="$module_id-$module_version.tar.gz"
  if [ "$(basename "$package_url")" != "$expected_package" ]; then
    fail "$module: package.url must end in $expected_package"
  fi

  if [ -d "registries/$registry_dir/packages" ]; then
    [ -f "registries/$registry_dir/$package_url" ] ||
      fail "$module: archive registries/$registry_dir/$package_url is missing"
  fi
done

# Package gate: when archives are staged by an enabled non-developer registry, the launcher
# must read every one. A disabled/developer-only source such as `dev` never triggers this gate
# even if a stale local archive exists under its packages/ directory. JSON shape and file
# existence are not enough for executable code. The strict key is required here, so a local draft
# with unsigned packages is refused; pass RL_BINARY from a current rook build.
staged_package=false
for source_path in "${sources[@]}"; do
  registry_dir=${source_path%/source.json}
  registry_dir=${registry_dir#registries/}
  [ "$(jq -r '.external == true' "$source_path")" != true ] || continue
  [ "$(jq -r '.enabled != false' "$source_path")" = true ] || continue
  if [ "$(jq -r '.developerOnly == true or .channel == "developer"' "$source_path")" = true ]; then
    continue
  fi
  if [ -n "$(find "registries/$registry_dir/packages" -maxdepth 1 -type f \
      -name '*.tar.gz' -print -quit 2>/dev/null)" ]; then
    staged_package=true
    break
  fi
done
if [ "$staged_package" = true ]; then
  [ -n "${RL_BINARY:-}" ] || {
    fail "staged packages need RL_BINARY (a current rl with module registry check)"
    RL_BINARY=""
  }
  if [ -n "${RL_BINARY:-}" ]; then
    # Structural, ABI and packaging checks here; the release path repeats the same native gate
    # with the official key and refuses every unsigned package before a tag or release exists.
    ./scripts/verify-packages.sh --allow-unsigned --require-all \
      --trust-key keys/official-module-public.pem ||
      fail "staged packages failed the native publication gate"
  fi
fi

# Relay directory: validate the tracked source and build an unsigned document into the temporary
# directory. A synthetic two-entry source pins the canonical timestamp and source order without
# touching tracked files.
relay_source=relays/source.json
relay_out="$work/relays.json"
relay_canonical="$work/relays.canonical"
if [ ! -f "$relay_source" ]; then
  fail "$relay_source: missing"
elif ! jq -e '
  (type == "object") and
  ((keys - ["relays", "ttlDays"]) | length == 0) and
  (.relays | type == "array" and length <= 16) and
  ((.ttlDays // 30) | type == "number" and . >= 1 and . <= 3650 and . == floor) and
  (all(.relays[];
    (type == "object") and
    ((keys - ["url", "region", "contact"]) | length == 0) and
    (.url | type == "string" and length > 0 and length <= 512) and
    ((.region // "") | type == "string" and length <= 64) and
    ((.contact // "") | type == "string" and length <= 64)
  ))
' "$relay_source" >/dev/null; then
  fail "$relay_source: relays must be at most 16 url/region/contact entries with a ttlDays between 1 and 3650"
fi

if [ -f "$relay_source" ]; then
  if ! python3 scripts/build-relay-directory.py \
      --source "$relay_source" --issued-at "$issued_at" --expires-days "$expires_days" \
      --out "$relay_out" --canonical-out "$relay_canonical" >/dev/null; then
    fail "relays: unsigned relay directory build failed"
  else
    relay_issued=$(jq -r '.issuedAt // empty' "$relay_out")
    relay_expires=$(jq -r '.expiresAt // empty' "$relay_out")
    [ "$relay_issued" = "2026-01-01T00:00:00.0000000Z" ] ||
      fail "relays: issuedAt is '$relay_issued', not the invariant UTC O form"
    [ "$relay_expires" = "2026-04-01T00:00:00.0000000Z" ] ||
      fail "relays: expiresAt is '$relay_expires', not 90 days after issuedAt"
    if ! jq -e '
      .kind == "rook-relay-directory" and .schemaVersion == 1 and
      .signatureAlgorithm == "ES256" and (.relays | type == "array")
    ' "$relay_out" >/dev/null; then
      fail "relays: document is missing kind, schemaVersion, signatureAlgorithm or relays"
    fi

    printf 'rook-relay-directory\nschemaVersion=1\nissuedAt=2026-01-01T00:00:00.0000000Z\nexpiresAt=2026-04-01T00:00:00.0000000Z\n' \
      > "$work/relays-head.expected"
    head -n 4 "$relay_canonical" > "$work/relays-head.actual"
    cmp -s "$work/relays-head.expected" "$work/relays-head.actual" ||
      fail "relays: canonical header does not match the documented shape"

    expected_relays=$(jq -r '.relays[] | "relay=\(.url)\nregion=\(.region // "")\ncontact=\(.contact // "")"' "$relay_source")
    actual_relays=$(tail -n +5 "$relay_canonical")
    [ "$actual_relays" = "$expected_relays" ] ||
      fail "relays: canonical relay order does not match source order"
  fi
fi

# Synthetic self-test: two relays in descending order must stay in that order, with exact
# canonical timestamps. It runs only in the temporary directory.
order_source="$work/relays-order-source.json"
order_canonical="$work/relays-order.canonical"
cat > "$order_source" <<'JSON'
{
  "ttlDays": 30,
  "relays": [
    { "url": "https://second.example/", "region": "eu" },
    { "url": "https://first.example/" }
  ]
}
JSON
if ! python3 scripts/build-relay-directory.py --source "$order_source" \
    --issued-at "$issued_at" --out "$work/relays-order.json" \
    --canonical-out "$order_canonical" >/dev/null; then
  fail "relays: order self-test build failed"
else
  cat > "$work/relays-order.expected" <<'EOF'
rook-relay-directory
schemaVersion=1
issuedAt=2026-01-01T00:00:00.0000000Z
expiresAt=2026-01-31T00:00:00.0000000Z
relay=https://second.example/
region=eu
contact=
relay=https://first.example/
region=
contact=
EOF
  cmp -s "$work/relays-order.expected" "$order_canonical" ||
    fail "relays: canonical timestamp or relay order self-test failed"
fi

# Relay revocation feed: validate the tracked source, then build an unsigned document into the
# temporary directory and pin its canonical header and source order.
revoked_source=relays/revoked.json
revoked_out="$work/relay-revocations.json"
revoked_canonical="$work/relay-revocations.canonical"
if [ ! -f "$revoked_source" ]; then
  fail "$revoked_source: missing"
elif ! jq -e '
  (type == "object") and
  ((keys - ["revoked", "ttlDays"]) | length == 0) and
  (.revoked | type == "array" and length <= 64 and
    all(.[];
      (type == "string") and length > 0 and length <= 512
    )) and
  ((.ttlDays // 30) | type == "number" and . >= 1 and . <= 3650 and . == floor)
' "$revoked_source" >/dev/null; then
  fail "$revoked_source: revoked must be at most 64 URL strings with a ttlDays between 1 and 3650"
fi

if [ -f "$revoked_source" ]; then
  if ! python3 scripts/build-relay-revocations.py \
      --source "$revoked_source" --issued-at "$issued_at" --expires-days "$expires_days" \
      --out "$revoked_out" --canonical-out "$revoked_canonical" >/dev/null; then
    fail "relay revocations: unsigned build failed"
  else
    revoked_issued=$(jq -r '.issuedAt // empty' "$revoked_out")
    revoked_expires=$(jq -r '.expiresAt // empty' "$revoked_out")
    [ "$revoked_issued" = "2026-01-01T00:00:00.0000000Z" ] ||
      fail "relay revocations: issuedAt is '$revoked_issued', not the invariant UTC O form"
    [ "$revoked_expires" = "2026-04-01T00:00:00.0000000Z" ] ||
      fail "relay revocations: expiresAt is '$revoked_expires', not 90 days after issuedAt"
    if ! jq -e '
      .kind == "rook-relay-revocations" and .schemaVersion == 1 and
      .signatureAlgorithm == "ES256" and (.revoked | type == "array")
    ' "$revoked_out" >/dev/null; then
      fail "relay revocations: document is missing kind, schemaVersion, signatureAlgorithm or revoked"
    fi

    printf 'rook-relay-revocations\nschemaVersion=1\nissuedAt=2026-01-01T00:00:00.0000000Z\nexpiresAt=2026-04-01T00:00:00.0000000Z\n' \
      > "$work/revoked-head.expected"
    head -n 4 "$revoked_canonical" > "$work/revoked-head.actual"
    cmp -s "$work/revoked-head.expected" "$work/revoked-head.actual" ||
      fail "relay revocations: canonical header does not match the documented shape"

    expected_revoked=$(jq -r '.revoked[] | "revoked=\(.)"' "$revoked_source")
    actual_revoked=$(tail -n +5 "$revoked_canonical")
    [ "$actual_revoked" = "$expected_revoked" ] ||
      fail "relay revocations: canonical order does not match source order"
  fi
fi

# Synthetic order and duplicate self-tests in the temporary directory. Descending URLs must stay
# in source order; a repeated URL must be refused.
revoked_order_source="$work/revoked-order-source.json"
revoked_order_canonical="$work/revoked-order.canonical"
cat > "$revoked_order_source" <<'JSON'
{
  "ttlDays": 30,
  "revoked": [
    "https://second.example/",
    "https://first.example/"
  ]
}
JSON
if ! python3 scripts/build-relay-revocations.py --source "$revoked_order_source" \
    --issued-at "$issued_at" --out "$work/revoked-order.json" \
    --canonical-out "$revoked_order_canonical" >/dev/null; then
  fail "relay revocations: order self-test build failed"
else
  cat > "$work/revoked-order.expected" <<'EOF'
rook-relay-revocations
schemaVersion=1
issuedAt=2026-01-01T00:00:00.0000000Z
expiresAt=2026-01-31T00:00:00.0000000Z
revoked=https://second.example/
revoked=https://first.example/
EOF
  cmp -s "$work/revoked-order.expected" "$revoked_order_canonical" ||
    fail "relay revocations: canonical timestamp or order self-test failed"
fi

revoked_duplicate_source="$work/revoked-duplicate-source.json"
cat > "$revoked_duplicate_source" <<'JSON'
{
  "ttlDays": 30,
  "revoked": [
    "https://duplicate.example/",
    "https://duplicate.example/"
  ]
}
JSON
if python3 scripts/build-relay-revocations.py --source "$revoked_duplicate_source" \
    --issued-at "$issued_at" --out "$work/revoked-duplicate.json" >/dev/null 2>&1; then
  fail "relay revocations: duplicate self-test accepted a repeated URL"
fi

for source_path in "${sources[@]}"; do
  registry_dir=${source_path%/source.json}
  registry_dir=${registry_dir#registries/}

  case "${skip_build[$registry_dir]:-}" in
    external|disabled|packages|invalid) continue ;;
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
  if [ -d "registries/$registry_dir/art" ]; then
    cp -a "registries/$registry_dir/art" "$stage/art"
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

# Release-path checks. The static check proves the tag workflow and RELEASING.md still agree; the
# harness runs the real release script against a local bare remote and a fake gh. Both stay
# offline, so a release defect fails pull requests before a tag is ever pushed.
if ! python3 - feeds/recipes.json <<'PY'
import json
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
try:
    document = json.loads(path.read_text(encoding="utf-8"))
except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
    sys.exit(f"{path}: {error}")
if not isinstance(document, dict):
    sys.exit(f"{path}: pin must be an object")
expected = ["asset", "id", "release", "schemaVersion", "sha256"]
if sorted(document) != expected:
    sys.exit(f"{path}: pin must carry exactly " + ", ".join(expected))
if document["schemaVersion"] != 1 or isinstance(document["schemaVersion"], bool):
    sys.exit(f"{path}: schemaVersion must be 1")
if document["id"] != path.stem:
    sys.exit(f"{path}: id must be {path.stem!r}")
if (
    not isinstance(document["release"], str)
    or re.fullmatch(r"(?:modules|feed)-v[0-9A-Za-z][0-9A-Za-z._-]*", document["release"]) is None
):
    sys.exit(f"{path}: release must be a modules-v* or feed-v* tag")
if (
    not isinstance(document["asset"], str)
    or re.fullmatch(r"recipe-packs-[0-9A-Za-z._-]+\.tar\.gz", document["asset"]) is None
):
    sys.exit(f"{path}: asset must be a recipe-packs-*.tar.gz basename")
if (
    not isinstance(document["sha256"], str)
    or re.fullmatch(r"[0-9a-f]{64}", document["sha256"]) is None
):
    sys.exit(f"{path}: sha256 must be 64 lowercase hex characters")
if document["sha256"] == "0" * 64:
    print(
        "gate: warning: feeds/recipes.json is an unpinned template; "
        "a tagged release refuses it until the feed asset digest is committed",
        file=sys.stderr,
    )
PY
then
  fail "feeds/recipes.json is invalid"
fi

if ! ./scripts/check-release-workflow.sh >/dev/null; then
  fail "scripts/check-release-workflow.sh failed"
fi
if ! ./scripts/test-release-registry.sh >"$work/release-e2e.log" 2>&1; then
  cat "$work/release-e2e.log" >&2
  fail "scripts/test-release-registry.sh failed"
fi

if ! python3 scripts/test-community-submission.py; then
  fail "community submission and routing checks failed"
fi

if ! python3 scripts/test-workshop-catalog.py || ! python3 scripts/test-workshop-site.py ||
   ! python3 scripts/workshop_site.py --out "$work/workshop"; then
  fail "public Workshop checks failed"
fi

if ! python3 scripts/check-quality.py; then
  fail "scripts/check-quality.py failed"
fi

# A workspace checkout also carries rook-modules; prove the normal root index excludes dev, the
# explicit developer feed contains it and normal packaging/signing selections skip it. Standalone
# registry checkouts skip this sibling-owned guard.
if [ -x ../rook-modules/scripts/test-dev-registry.sh ]; then
  if ! ../rook-modules/scripts/test-dev-registry.sh >"$work/dev-channel.log" 2>&1; then
    cat "$work/dev-channel.log" >&2
    fail "scripts/test-dev-registry.sh failed"
  fi
fi

# Official add-on admission requires every published official id to sit inside the packaged
# enrollment namespaces. A workspace checkout carries that statement beside this repository.
if [ -f ../rook/protocol/official-enrollment.json ] && [ -f ../rook/workspace/check-enrollment-namespaces.py ]; then
  if ! python3 ../rook/workspace/check-enrollment-namespaces.py --root .. >"$work/enrollment-namespaces.log" 2>&1; then
    cat "$work/enrollment-namespaces.log" >&2
    fail "official enrollment namespaces do not cover every official registry id"
  fi
fi

if [ "$failed" -ne 0 ]; then
  printf 'REGISTRY GATE RED\n' >&2
  exit 1
fi
printf 'REGISTRY GATE GREEN\n'
