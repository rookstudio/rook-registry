# Releasing the official registry

The registry is published from `rook-registry`. Packages are immutable GitHub release assets; the
root index and child documents live on the generated `registry` branch. The launcher reads those
documents from raw.githubusercontent.com, with a jsDelivr mirror, so discovery does not use the
GitHub API. Official documents are signed with the registry key (`keys/official-registry-public.pem`);
module packages are signed with the separate module key; revocations use the revocation key. The
private keys stay outside this repository.

## Prerequisites

- Reviewed `rook-games` and `rook-modules` sources built with the matching SDK.
- `python3`, `jq`, `openssl`, `tar`, `gh` authenticated for the registry repository, and a launcher
  binary from the matching release.
- The official registry and revocation ECDSA P-256 private keys held outside the repository, plus
  the public halves under `keys/`.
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
./scripts/stage-packages.sh ../rook-games/games/ss14/artifacts/modules
./scripts/stage-packages.sh ../rook-games/games/drg/artifacts/modules
./scripts/stage-packages.sh ../rook-modules/artifacts/modules
```

The stager reads each archive's `module.json` and compares its id and version with the central
`registries/<publisher>/modules/<id>.json`. A version bump fails by default; rerun with `--update`
to rewrite the entry's `version` and `package.url` from the archive while keeping every other
field.

## Gate

Run the offline gate before touching the release pipeline. It validates every `source.json` and
module entry, checks staged archives, and builds each child registry unsigned into a temporary
directory. It needs neither the private key nor the network and must print `REGISTRY GATE GREEN`.

```bash
./scripts/gate.sh
```

## Publish

Choose a new immutable tag for every publication. The script refuses a tag whose release already
exists, so package bytes and pinned digests never change behind a published URL. Run
`./scripts/gate.sh` first; do not publish from a tree that fails the gate.

```bash
./scripts/release-registry.sh registry-2026-11-29.1 \
  --key /secure/registry-private.pem
```

The script:

1. builds every child registry and the root index with package URLs rooted at
   `https://github.com/rookstudio/rook-registry/releases/download/<tag>/`;
2. creates the GitHub release and uploads every staged archive;
3. commits only `index.json` and `registries/*/registry.json` to the `registry` branch.

The private key never enters this repository. The launcher build embeds the matching public key, so
official clients verify the release without environment configuration.

## Verify before announcing

```bash
rook_rl=../rook/artifacts/rl-publish/rl
RL_REGISTRY_TRUST_KEY=$PWD/keys/official-registry-public.pem \
  "$rook_rl" module registry verify --registry ./index.json

# A throwaway profile proves the published URLs, not the local files. Pinned mode also proves
# every downloaded manifest signature.
tmp=$(mktemp -d)
mkdir -p "$tmp/home" "$tmp/data"
RL_MODULE_TRUST_MODE=pinned HOME="$tmp/home" XDG_DATA_HOME="$tmp/data" \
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
revocation feed (`revocations.json` on the registry branch), not deletion of the index or assets.
The launcher reads it from
`https://raw.githubusercontent.com/rookstudio/rook-registry/registry/revocations.json` with the
jsDelivr mirror, unless `RL_MODULE_REVOCATIONS_URL` or a local `RL_MODULE_REVOCATIONS` replaces it.

Generate or re-sign the empty document before publishing; adding a withdrawal is a deliberate edit
to the builder followed by re-signing. `release-registry.sh` copies the file to the branch when it
exists:

```bash
./scripts/build-revocations.sh --key /secure/revocation-private.pem
```

Record the release tag, package digests, key fingerprint when signed, and verification output in
the release notes.
