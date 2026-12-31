#!/usr/bin/env bash
# Build and publish the official registry: module archives become immutable GitHub release
# assets, while the index, revocations, relay directory and relay revocation feed are published
# to the static `registry` branch. The launcher reads those documents over a plain CDN; it never
# calls the GitHub API.
#
# Usage: scripts/release-registry.sh <tag> [--key PEM] [--public-key PEM]
#          [--relay-key PEM] [--relay-public-key PEM] [--repo owner/name] [--branch NAME]
#          [--pack-feed PIN] [--pack-feed-dir DIR] [--pack-feed-repo owner/name]
#          [--official-addons] [--official-addons-channel NAME] [--official-addons-rid RID]
#          [--official-addons-generation N] [--official-addons-issued-at ISO]
#          [--official-addons-expires-at ISO] [--host-release FILE]
#          [--update-key PEM] [--update-public-key PEM] [--update-previous-key PEM]
#          [--update-previous-public-key PEM] [--update-previous-anchor-sha256 HEX]
#          [--official-addons-builder PATH] [--inventory-tool PATH] [--rook-root DIR]
# Packages must already be staged under registries/*/packages/. The relay directory and relay
# revocation feed are built from relays/source.json and relays/revoked.json and signed with the
# registry key unless --relay-key overrides it; a missing source skips that document with a
# warning.
#
# --official-addons publishes the update-key-signed
# official-addons/<channel>/<rid>/inventory.v1.json and detached .sig/.sig.next next to the index
# on the registry branch. It requires an explicit host release inventory for the RID, the
# update-role private/public keys, the module and registry public keys for package/child
# verification, and the build/sign/verify helper in the rook checkout. The default RID is
# linux-x64 (the default launcher feed); other RIDs publish their own validated path segment.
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
  printf 'Usage: %s <tag> [--key PEM] [--public-key PEM] [--relay-key PEM] [--relay-public-key PEM] [--repo owner/name] [--branch NAME] [--pack-feed PIN] [--pack-feed-dir DIR] [--pack-feed-repo owner/name] [--official-addons ...]\n' "$0" >&2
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
official_addons=0
official_addons_channel="stable"
official_addons_rid="linux-x64"
official_addons_generation=""
official_addons_issued_at=""
official_addons_expires_at=""
host_release=""
update_key="${RL_UPDATE_SIGNING_KEY:-}"
update_public_key=""
update_previous_key="${RL_UPDATE_PREVIOUS_SIGNING_KEY:-}"
update_previous_public_key=""
update_previous_anchor_sha256="${UPDATE_PREVIOUS_ANCHOR_SHA256:-}"
official_addons_builder=""
inventory_tool="${RL_RELEASE_INVENTORY_TOOL:-}"
rook_root="${ROOK_ROOT:-../rook}"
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
    --official-addons)
      official_addons=1
      shift
      ;;
    --official-addons-channel)
      [ "$#" -ge 2 ] || { printf 'release-registry: --official-addons-channel needs a name\n' >&2; exit 2; }
      official_addons_channel="$2"
      shift 2
      ;;
    --official-addons-rid)
      [ "$#" -ge 2 ] || { printf 'release-registry: --official-addons-rid needs a RID\n' >&2; exit 2; }
      official_addons_rid="$2"
      shift 2
      ;;
    --official-addons-generation)
      [ "$#" -ge 2 ] || { printf 'release-registry: --official-addons-generation needs a number\n' >&2; exit 2; }
      official_addons_generation="$2"
      shift 2
      ;;
    --official-addons-issued-at)
      [ "$#" -ge 2 ] || { printf 'release-registry: --official-addons-issued-at needs a timestamp\n' >&2; exit 2; }
      official_addons_issued_at="$2"
      shift 2
      ;;
    --official-addons-expires-at)
      [ "$#" -ge 2 ] || { printf 'release-registry: --official-addons-expires-at needs a timestamp\n' >&2; exit 2; }
      official_addons_expires_at="$2"
      shift 2
      ;;
    --host-release)
      [ "$#" -ge 2 ] || { printf 'release-registry: --host-release needs a path\n' >&2; exit 2; }
      host_release="$2"
      shift 2
      ;;
    --update-key)
      [ "$#" -ge 2 ] || { printf 'release-registry: --update-key needs a path\n' >&2; exit 2; }
      update_key="$2"
      shift 2
      ;;
    --update-public-key)
      [ "$#" -ge 2 ] || { printf 'release-registry: --update-public-key needs a path\n' >&2; exit 2; }
      update_public_key="$2"
      shift 2
      ;;
    --update-previous-key)
      [ "$#" -ge 2 ] || { printf 'release-registry: --update-previous-key needs a path\n' >&2; exit 2; }
      update_previous_key="$2"
      shift 2
      ;;
    --update-previous-public-key)
      [ "$#" -ge 2 ] || { printf 'release-registry: --update-previous-public-key needs a path\n' >&2; exit 2; }
      update_previous_public_key="$2"
      shift 2
      ;;
    --update-previous-anchor-sha256)
      [ "$#" -ge 2 ] || { printf 'release-registry: --update-previous-anchor-sha256 needs a value\n' >&2; exit 2; }
      update_previous_anchor_sha256="$2"
      shift 2
      ;;
    --official-addons-builder)
      [ "$#" -ge 2 ] || { printf 'release-registry: --official-addons-builder needs a path\n' >&2; exit 2; }
      official_addons_builder="$2"
      shift 2
      ;;
    --inventory-tool)
      [ "$#" -ge 2 ] || { printf 'release-registry: --inventory-tool needs a path\n' >&2; exit 2; }
      inventory_tool="$2"
      shift 2
      ;;
    --rook-root)
      [ "$#" -ge 2 ] || { printf 'release-registry: --rook-root needs a path\n' >&2; exit 2; }
      rook_root="$2"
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

canon() { realpath -m -- "$1"; }
canon_var() {
  local name=$1 value
  value=${!name:-}
  [ -n "$value" ] || return 0
  printf -v "$name" '%s' "$(canon "$value")"
}
for name in key public_key relay_key relay_public_key revocation_public_key pack_public_key \
  update_key update_public_key update_previous_key update_previous_public_key host_release \
  official_addons_builder inventory_tool rook_root; do
  canon_var "$name"
done

relay_scratch=""
feed_scratch=""
previous_scratch=""
official_scratch=""
official_previous_scratch=""
update_public_scratch=""
update_previous_public_scratch=""
index_ids_file=""
media_stage=""
worktree=""
cleanup() {
  [ -z "$worktree" ] || {
    git worktree remove --force "$worktree" >/dev/null 2>&1 || rm -rf "$worktree"
  }
  [ -z "$relay_scratch" ] || rm -rf "$relay_scratch"
  [ -z "$feed_scratch" ] || rm -rf "$feed_scratch"
  [ -z "$previous_scratch" ] || rm -rf "$previous_scratch"
  [ -z "$official_scratch" ] || rm -rf "$official_scratch"
  [ -z "$official_previous_scratch" ] || rm -rf "$official_previous_scratch"
  [ -z "$update_public_scratch" ] || rm -rf "$update_public_scratch"
  [ -z "$update_previous_public_scratch" ] || rm -rf "$update_previous_public_scratch"
  [ -z "$index_ids_file" ] || rm -f "$index_ids_file"
  [ -z "$media_stage" ] || rm -rf "$media_stage"
}
trap cleanup EXIT

command -v gh >/dev/null || { printf 'release-registry: gh is required\n' >&2; exit 1; }
command -v curl >/dev/null || { printf 'release-registry: curl is required\n' >&2; exit 1; }
command -v python3 >/dev/null || { printf 'release-registry: python3 is required\n' >&2; exit 1; }
command -v openssl >/dev/null || { printf 'release-registry: openssl is required\n' >&2; exit 1; }
command -v tar >/dev/null || { printf 'release-registry: tar is required\n' >&2; exit 1; }
command -v realpath >/dev/null || { printf 'release-registry: realpath is required\n' >&2; exit 1; }

rl_binary="${RL_BINARY:-}"
if [ -z "$rl_binary" ]; then
  if [ -x ../rook/artifacts/rl-publish/rl ]; then
    rl_binary="../rook/artifacts/rl-publish/rl"
  elif [ -x ../../rook/artifacts/rl-publish/rl ]; then
    rl_binary="../../rook/artifacts/rl-publish/rl"
  elif command -v rl >/dev/null 2>&1; then
    rl_binary=$(command -v rl)
  fi
fi
[ -n "$rl_binary" ] && [ -x "$rl_binary" ] || {
  printf 'release-registry: no launcher binary with `module registry verify`; set RL_BINARY\n' >&2
  exit 1
}
rl_binary=$(canon "$rl_binary")
"$rl_binary" module registry verify --help >/dev/null 2>&1 || {
  printf 'release-registry: %s does not provide `module registry verify`\n' "$rl_binary" >&2
  exit 1
}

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

verify_private_public_key() {
  local role=$1 key=$2 public=$3 actual expected
  [ -f "$key" ] && grep -q 'PRIVATE KEY' "$key" || {
    printf 'release-registry: %s private key %s is missing or not a private key PEM\n' \
      "$role" "$key" >&2
    exit 1
  }
  openssl pkey -in "$key" -text -noout 2>/dev/null |
    grep -Eq 'prime256v1|P-256' || {
      printf 'release-registry: %s private key %s is not an ECDSA P-256 key\n' "$role" "$key" >&2
      exit 1
    }
  [ -f "$public" ] || {
    printf 'release-registry: %s public key %s is missing\n' "$role" "$public" >&2
    exit 1
  }
  actual=$(openssl pkey -in "$key" -pubout 2>/dev/null | sha256sum | cut -d' ' -f1)
  expected=$(openssl pkey -pubin -in "$public" -pubout 2>/dev/null | sha256sum | cut -d' ' -f1)
  [ -n "$actual" ] && [ "$actual" = "$expected" ] || {
    printf 'release-registry: %s private key public fingerprint %s does not match %s (%s)\n' \
      "$role" "${actual:-unreadable}" "$public" "${expected:-unreadable}" >&2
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
if [ "$official_addons" -eq 1 ]; then
  [[ "$official_addons_channel" =~ ^[a-z0-9][a-z0-9-]{0,31}$ ]] || {
    printf 'release-registry: channel %s is not a canonical channel token\n' \
      "$official_addons_channel" >&2
    exit 1
  }
  [ -n "$official_addons_rid" ] || {
    printf 'release-registry: --official-addons-rid cannot be empty\n' >&2
    exit 1
  }
  [[ "$official_addons_rid" =~ ^[a-z0-9][a-z0-9._-]{0,63}$ ]] || {
    printf 'release-registry: RID %s is not a canonical path-safe RID token\n' \
      "$official_addons_rid" >&2
    exit 1
  }
  if [ -n "$official_addons_generation" ]; then
    [[ "$official_addons_generation" =~ ^[1-9][0-9]*$ ]] || {
      printf 'release-registry: generation %s must be a positive integer\n' \
        "$official_addons_generation" >&2
      exit 1
    }
  fi
  [ -f "$host_release" ] || {
    printf 'release-registry: host release inventory %s is missing; pass --host-release\n' \
      "$host_release" >&2
    exit 1
  }
  if ! python3 - "$host_release" "$official_addons_rid" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
rid = sys.argv[2]
try:
    document = json.loads(path.read_text(encoding="utf-8"))
except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
    sys.exit(f"release-registry: host release inventory {path} is invalid: {error}")
if not isinstance(document, dict):
    sys.exit(f"release-registry: host release inventory {path} must be an object")
if document.get("rid") != rid:
    sys.exit(
        f"release-registry: host release inventory RID {document.get('rid')!r} does not match "
        f"the official-addons RID {rid!r}"
    )
entries = document.get("entries")
if not isinstance(entries, list) or not entries:
    sys.exit(f"release-registry: host release inventory {path} has no entries")
PY
  then
    exit 1
  fi
  if [ -z "$official_addons_builder" ]; then
    official_addons_builder="$rook_root/scripts/official-addons-inventory.sh"
  fi
  [ -x "$official_addons_builder" ] || {
    printf 'release-registry: official-addons builder %s is missing or not executable\n' \
      "$official_addons_builder" >&2
    exit 1
  }
  if [ -z "$inventory_tool" ]; then
    for candidate in \
      "$rook_root/tools/Re.ReleaseInventory/bin/Release/net11.0/Re.ReleaseInventory.dll" \
      "$rook_root/tools/Re.ReleaseInventory/bin/Debug/net11.0/Re.ReleaseInventory.dll"; do
      if [ -f "$candidate" ]; then
        inventory_tool=$candidate
        break
      fi
    done
  fi
  [ -n "$inventory_tool" ] && [ -f "$inventory_tool" ] || {
    printf 'release-registry: Re.ReleaseInventory tool is missing; pass --inventory-tool\n' >&2
    exit 1
  }
  [ -n "$update_key" ] || {
    printf 'release-registry: --update-key (or RL_UPDATE_SIGNING_KEY) is required for --official-addons\n' >&2
    exit 1
  }
  if [ -z "$update_public_key" ]; then
    update_public_scratch=$(mktemp "${TMPDIR:-/tmp}/rook-update-anchor.XXXXXX")
    "$rook_root/scripts/update-anchor-public-key.sh" >"$update_public_scratch" || {
      printf 'release-registry: could not read the update anchor from %s\n' "$rook_root" >&2
      exit 1
    }
    update_public_key=$update_public_scratch
  fi
  verify_private_public_key "update" "$update_key" "$update_public_key"
  if [ "$repo" = "rookstudio/rook-registry" ]; then
    [ -x "$rook_root/scripts/update-anchor-fingerprint.sh" ] || {
      printf 'release-registry: rook checkout %s has no update-anchor-fingerprint.sh\n' \
        "$rook_root" >&2
      exit 1
    }
    expected_update_anchor=$("$rook_root/scripts/update-anchor-fingerprint.sh") || {
      printf 'release-registry: could not read the compiled update anchor fingerprint\n' >&2
      exit 1
    }
    actual_update_anchor=$(openssl pkey -pubin -in "$update_public_key" -pubout 2>/dev/null \
      | sha256sum | cut -d' ' -f1)
    [ "$actual_update_anchor" = "$expected_update_anchor" ] || {
      printf 'release-registry: update public anchor %s has sha256 %s, expected compiled anchor %s\n' \
        "$update_public_key" "${actual_update_anchor:-unreadable}" "$expected_update_anchor" >&2
      exit 1
    }
  fi
  if [ -n "$update_previous_key" ]; then
    [ -f "$update_previous_key" ] && grep -q 'PRIVATE KEY' "$update_previous_key" || {
      printf 'release-registry: previous update key %s is missing or not a private key PEM\n' \
        "$update_previous_key" >&2
      exit 1
    }
    if [ -n "$update_previous_public_key" ]; then
      verify_private_public_key "previous update" "$update_previous_key" "$update_previous_public_key"
    else
      [[ "$update_previous_anchor_sha256" =~ ^[0-9a-f]{64}$ ]] || {
        printf 'release-registry: a previous update key requires --update-previous-public-key or --update-previous-anchor-sha256\n' >&2
        exit 1
      }
      previous_fingerprint=$(openssl pkey -in "$update_previous_key" -pubout 2>/dev/null \
        | sha256sum | cut -d' ' -f1)
      [ "$previous_fingerprint" = "$update_previous_anchor_sha256" ] || {
        printf 'release-registry: previous update key public fingerprint %s does not match %s\n' \
          "${previous_fingerprint:-unreadable}" "$update_previous_anchor_sha256" >&2
        exit 1
      }
      update_previous_public_scratch=$(mktemp "${TMPDIR:-/tmp}/rook-update-previous-anchor.XXXXXX")
      openssl pkey -in "$update_previous_key" -pubout \
        -out "$update_previous_public_scratch" 2>/dev/null || {
        printf 'release-registry: could not derive the previous update public anchor\n' >&2
        exit 1
      }
      update_previous_public_key=$update_previous_public_scratch
    fi
    current_update_fp=$(openssl pkey -pubin -in "$update_public_key" -pubout 2>/dev/null \
      | sha256sum | cut -d' ' -f1)
    previous_update_fp=$(openssl pkey -pubin -in "$update_previous_public_key" -pubout 2>/dev/null \
      | sha256sum | cut -d' ' -f1)
    [ "$current_update_fp" != "$previous_update_fp" ] || {
      printf 'release-registry: current and previous update anchors must be distinct\n' >&2
      exit 1
    }
  fi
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

# Only enabled, non-developer, locally published sources are part of a normal release. Disabled
# or developer-only sources (for example registries/dev) never contribute release assets, branch
# child documents or official-addons inventory entries.
registry_is_release_source() {
  local dir=$1 source=$1/source.json id
  [ -f "$source" ] || return 1
  id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("id", ""))' "$source") || return 1
  [ "$id" = "$(basename "$dir")" ] || return 1
  python3 - "$source" <<'PY' || return 1
import json
import sys

document = json.load(open(sys.argv[1], encoding="utf-8"))
active = (
    document.get("id") != "dev"
    and document.get("enabled", True) is not False
    and document.get("developerOnly") is not True
    and document.get("channel") != "developer"
    and document.get("tier") == "official"
    and document.get("external") is not True
)
raise SystemExit(0 if active else 1)
PY
}

active_registries=()
for dir in registries/*/; do
  [ -f "$dir/source.json" ] || continue
  registry=${dir%/}
  if registry_is_release_source "$registry"; then
    active_registries+=("$registry")
  else
    printf 'release-registry: excluding disabled/developer/non-local source %s\n' "$registry" >&2
  fi
done
[ "${#active_registries[@]}" -gt 0 ] || {
  printf 'release-registry: no active official registry sources found\n' >&2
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
  build+=(--key "$key" --community-public-key "$public_key")
fi
./scripts/build-registry-set.py "${build[@]}"

# Validate every route, child registry digest/signature and the signed root index before any
# GitHub release can be created. The native launcher verifies the same tree with its own loader.
index_ids_file=$(mktemp "${TMPDIR:-/tmp}/rook-index-ids.XXXXXX")
media_stage=$(mktemp -d "${TMPDIR:-/tmp}/rook-media.XXXXXX")
validate_tree_args=(--root "$PWD" --index-ids-output "$index_ids_file" --stage-media "$media_stage")
if [ -n "$key" ]; then
  validate_tree_args+=(--public-key "$public_key")
else
  validate_tree_args+=(--allow-unsigned)
fi
if ! python3 scripts/validate-release-tree.py "${validate_tree_args[@]}"; then
  printf 'release-registry: generated registry tree failed route or signature validation\n' >&2
  exit 1
fi
printf 'release-registry: verifying generated registries with the native registry verifier\n' >&2
if ! native_verify_output=$(RL_REGISTRY_TRUST_KEY="$public_key" \
    "$rl_binary" --no-color module registry verify --registry "$PWD/index.json" 2>&1); then
  printf '%s\n' "$native_verify_output" >&2
  printf 'release-registry: native registry verification failed before release creation\n' >&2
  exit 1
fi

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
  if git cat-file -e "FETCH_HEAD:official-addons" 2>/dev/null; then
    git archive --format=tar FETCH_HEAD official-addons | tar -x -C "$previous_scratch"
  fi
  python3 scripts/check-registry-versions.py \
    --previous "$previous_scratch" --current .
fi

# Collect only the staged archives belonging to active, non-developer sources represented in the
# freshly built signed index. Files under disabled or developer-only packages/ never become release
# assets.
assets=()
for registry in "${active_registries[@]}"; do
  registry_id=$(basename "$registry")
  if ! grep -q -- "^$registry_id"$'\t' "$index_ids_file"; then
    printf 'release-registry: active source %s is not represented in index.json\n' "$registry" >&2
    exit 1
  fi
  if [ -d "$registry/packages" ]; then
    while IFS= read -r -d '' archive; do
      assets+=("$archive")
    done < <(find "$registry/packages" -maxdepth 1 -type f -name '*.tar.gz' -print0 | sort -z)
  fi
done
[ "${#assets[@]}" -gt 0 ] || {
  printf 'release-registry: no staged packages under active registries/*/packages\n' >&2
  exit 1
}

# Build/sign and independently verify the official-addons snapshot before any release or branch
# mutation. A missing host inventory, update key, package or signature fails closed here.
if [ "$official_addons" -eq 1 ]; then
  official_previous_generation=""
  official_previous_inventory="$previous_scratch/official-addons/$official_addons_channel/$official_addons_rid/inventory.v1.json"
  if [ -n "$previous_scratch" ] && [ -f "$official_previous_inventory" ]; then
    official_previous_generation=$(python3 - \
      "$official_previous_inventory" \
      "$official_addons_channel" "$official_addons_rid" <<'PY'
import json
import sys

path, channel, rid = sys.argv[1], sys.argv[2], sys.argv[3]
document = json.load(open(path, encoding="utf-8"))
if not isinstance(document, dict):
    sys.exit(f"release-registry: previous official-addons inventory {path} is not an object")
if document.get("channel") != channel or document.get("rid") != rid:
    sys.exit(
        f"release-registry: previous official-addons inventory {path} "
        f"channel/rid {document.get('channel')!r}/{document.get('rid')!r} "
        f"does not match {channel!r}/{rid!r}"
    )
generation = document.get("generation")
if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
    sys.exit(f"release-registry: previous official-addons inventory {path} has no valid generation")
print(generation)
PY
) || exit 1
  fi
  if [ -n "$official_addons_generation" ]; then
    if [ -n "$official_previous_generation" ] \
        && [ "$official_addons_generation" -le "$official_previous_generation" ]; then
      printf 'release-registry: official-addons generation %s must be greater than the published generation %s\n' \
        "$official_addons_generation" "$official_previous_generation" >&2
      exit 1
    fi
  elif [ -n "$official_previous_generation" ]; then
    official_addons_generation=$((official_previous_generation + 1))
  else
    official_addons_generation=1
  fi

  official_scratch=$(mktemp -d "${TMPDIR:-/tmp}/rook-official-addons.XXXXXX")
  official_build=(
    build
    --registry-root "$PWD"
    --host-release "$host_release"
    --out "$official_scratch"
    --channel "$official_addons_channel"
    --generation "$official_addons_generation"
    --rid "$official_addons_rid"
    --module-trust-key "$pack_public_key"
    --registry-trust-key "$public_key"
    --update-key "$update_key"
    --update-public-key "$update_public_key"
    --tool "$inventory_tool"
  )
  if [ -n "$official_addons_issued_at" ]; then
    official_build+=(--issued-at "$official_addons_issued_at")
  fi
  if [ -n "$official_addons_expires_at" ]; then
    official_build+=(--expires-at "$official_addons_expires_at")
  fi
  if [ -n "$update_previous_key" ]; then
    official_build+=(--update-previous-key "$update_previous_key")
    official_build+=(--update-previous-public-key "$update_previous_public_key")
  fi
  "$official_addons_builder" "${official_build[@]}" >&2 || {
    printf 'release-registry: could not build/sign the official-addons inventory\n' >&2
    exit 1
  }
  official_inventory="$official_scratch/official-addons/$official_addons_channel/$official_addons_rid/inventory.v1.json"
  [ -s "$official_inventory" ] || {
    printf 'release-registry: official-addons inventory %s was not written\n' "$official_inventory" >&2
    exit 1
  }
  official_verify=(
    verify
    --inventory "$official_inventory"
    --registry-root "$PWD"
    --host-release "$host_release"
    --rid "$official_addons_rid"
    --module-trust-key "$pack_public_key"
    --registry-trust-key "$public_key"
    --update-public-key "$update_public_key"
    --tool "$inventory_tool"
  )
  if [ -n "$update_previous_key" ]; then
    official_verify+=(--update-previous-public-key "$update_previous_public_key")
  fi
  "$official_addons_builder" "${official_verify[@]}" >&2 || {
    printf 'release-registry: official-addons inventory failed verification\n' >&2
    exit 1
  }
fi

gh release create "$tag" "${assets[@]}" --repo "$repo" \
  --title "Rook module registry $tag" \
  --notes "Module archives pinned by the official registry index."

# Publish only documents and verified previews, not the staged packages. An existing
# branch gains one commit; the first release creates it without rewriting another history.
worktree=$(mktemp -d)

if git fetch --quiet origin "$branch" 2>/dev/null; then
  git worktree add --detach "$worktree" FETCH_HEAD >/dev/null
else
  git worktree add --detach "$worktree" HEAD >/dev/null
  git -C "$worktree" checkout --orphan "$branch" >/dev/null 2>&1
fi

if [ -d "$worktree/official-addons" ]; then
  official_previous_scratch=$(mktemp -d "${TMPDIR:-/tmp}/rook-official-previous.XXXXXX")
  cp -a "$worktree/official-addons/." "$official_previous_scratch/"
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
while IFS=$'\t' read -r registry_id registry_url; do
  [ -n "$registry_id" ] || continue
  case "$registry_url" in
    https://*)
      # Retain the reviewed bytes for the next release's version comparison.
      # Discovery still points to the publisher, not this audit copy.
      mkdir -p "$worktree/registries/$registry_id"
      cp "registries/$registry_id/reviewed.json" "$worktree/registries/$registry_id/"
      continue ;;
  esac
  if ! registry_is_release_source "registries/$registry_id"; then
    printf 'release-registry: index routes a disabled, developer-only or non-local registry %s\n' \
      "$registry_id" >&2
    exit 1
  fi
  [ -f "registries/$registry_id/registry.json" ] || {
    printf 'release-registry: generated child registry %s is missing\n' "$registry_id" >&2
    exit 1
  }
  mkdir -p "$worktree/registries/$registry_id"
  cp "registries/$registry_id/registry.json" "$worktree/registries/$registry_id/registry.json"
  if [ -d "$media_stage/$registry_id" ]; then
    cp -a "$media_stage/$registry_id" "$worktree/registries/$registry_id/media"
  fi
done <"$index_ids_file"
if [ -n "$official_previous_scratch" ]; then
  mkdir -p "$worktree/official-addons"
  cp -a "$official_previous_scratch/." "$worktree/official-addons/"
fi
if [ "$official_addons" -eq 1 ]; then
  target_rid_dir="$worktree/official-addons/$official_addons_channel/$official_addons_rid"
  rm -rf "$target_rid_dir"
  mkdir -p "$target_rid_dir"
  cp -a "$official_scratch/official-addons/$official_addons_channel/$official_addons_rid/." \
    "$target_rid_dir/"
fi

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
if [ "$official_addons" -eq 1 ]; then
  printf 'official-addons: https://raw.githubusercontent.com/%s/%s/official-addons/%s/%s/inventory.v1.json\n' \
    "$repo" "$branch" "$official_addons_channel" "$official_addons_rid"
  printf 'official-addons mirror: https://cdn.jsdelivr.net/gh/%s@%s/official-addons/%s/%s/inventory.v1.json\n' \
    "$repo" "$branch" "$official_addons_channel" "$official_addons_rid"
fi
