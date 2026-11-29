# Releasing the official registry

The registry is published from `rook-registry`. Packages are immutable GitHub release assets; the
root index and child documents live on the generated `registry` branch. The launcher reads those
documents from raw.githubusercontent.com, with a jsDelivr mirror, so discovery does not use the
GitHub API.

The current official release is unsigned. Do not generate or commit a production key as part of a
routine release. A signed release requires the matching public key to be distributed to deployments
as `RL_REGISTRY_TRUST_KEY` and `RL_MODULE_TRUST_KEY` first; otherwise default permissive trust would
have to be changed.

## Prerequisites

- Reviewed `rook-games` and `rook-modules` sources built with the matching SDK.
- `python3`, `jq`, `openssl`, `tar`, `gh` authenticated for the registry repository, and a launcher
  binary from the matching release.
- Write access to `rookstudio/rook-registry` and permission to create the release tag.

## Build packages and stage them

```bash
./rook-games/scripts/package-all.sh
./rook-modules/scripts/package-module.sh

cd rook-registry
./scripts/stage-packages.sh ../rook-games/games/minecraft/artifacts/modules
./scripts/stage-packages.sh ../rook-games/games/rimworld/artifacts/modules
./scripts/stage-packages.sh ../rook-games/games/sunrise/artifacts/modules
./scripts/stage-packages.sh ../rook-games/games/terraria/artifacts/modules
./scripts/stage-packages.sh ../rook-games/games/valheim/artifacts/modules
./scripts/stage-packages.sh ../rook-modules/artifacts/modules
```

## Publish

Choose a new immutable tag for every publication. The script refuses a tag whose release already
exists, so package bytes and pinned digests never change behind a published URL.

```bash
./scripts/release-registry.sh registry-2026-11-29
```

The script:

1. builds every child registry and the root index with package URLs rooted at
   `https://github.com/rookstudio/rook-registry/releases/download/<tag>/`;
2. creates the GitHub release and uploads every staged archive;
3. commits only `index.json` and `registries/*/registry.json` to the `registry` branch.

Pass `--key /secure/registry-private.pem` only for a deployment whose public key is already pinned.
The key never enters this repository.

## Verify before announcing

```bash
rook_rl=../rook/artifacts/rl-publish/rl
"$rook_rl" module registry verify --registry ./index.json

# A throwaway profile proves the published URLs, not the local files.
tmp=$(mktemp -d)
mkdir -p "$tmp/home" "$tmp/data"
HOME="$tmp/home" XDG_DATA_HOME="$tmp/data" \
  DOTNET_BUNDLE_EXTRACT_BASE_DIR="$tmp/bundle" \
  "$rook_rl" module registry install <game> \
  --registry https://raw.githubusercontent.com/rookstudio/rook-registry/registry/index.json
rm -rf "$tmp"
```

A failed signature, freshness check, child digest, package digest, or extract refuses the install.
Use `--refresh` if a just-published document is still inside the five-minute cache window.

## Rollback and revocation

Keep previous release assets: they are immutable, so an old index can be restored by republishing
the `registry` branch at the previous document commit. Revocation uses the separate signed
revocation feed (`RL_MODULE_REVOCATIONS`), not deletion of the index or assets.

Record the release tag, package digests, key fingerprint when signed, and verification output in
the release notes.
