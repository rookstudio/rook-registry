# Releasing the official registry

The registry is **not published yet**. This document records the manual release path until a CI
workflow and production key exist. Do not generate or commit a production key as part of a code
change.

## Prerequisites

- A reviewed `rook-games` and `rook-modules` release built from the same source revisions.
- An ECDSA P-256 private key held outside this repository, plus its public key distributed to
  launcher deployments as `RL_REGISTRY_TRUST_KEY` and `RL_MODULE_TRUST_KEY`.
- `python3`, `jq`, `openssl`, `tar` and a launcher binary from the matching release.

## Stage and build

```bash
# From the workspace root; replace paths with the game/provider artifact directories.
./rook-registry/scripts/stage-packages.sh ./rook-games/games/minecraft/artifacts/modules
./rook-registry/scripts/stage-packages.sh ./rook-modules/artifacts/modules

cd rook-registry
python3 scripts/build-registry-set.py --key /secure/registry-private.pem
```

`build-registry-set.py` writes every child `registries/<publisher>/registry.json` and the root
`index.json`. The package SHA-256 values are computed from the staged archives; the index also pins
each child document digest.

## Verify before publication

```bash
rook_rl=../rook/artifacts/rl-publish/rl
RL_REGISTRY_TRUST_KEY=/secure/registry-public.pem \
  "$rook_rl" module registry verify --registry ./index.json

# In a throwaway home, verify a dependency set without touching the real install:
tmp=$(mktemp -d)
HOME="$tmp/home" XDG_DATA_HOME="$tmp/data" \
  "$rook_rl" module registry install <game> --registry ./index.json
```

A failed signature, freshness check, child digest or package digest refuses the release.

## Publish

1. Upload every `registries/<publisher>/registry.json` and its `packages/` tree together to the
   child URL recorded in `index.json`.
2. Upload `index.json` to the intended default URL.
3. Keep the previous index and child documents available for rollback; revocation uses the separate
   signed revocation feed (`RL_MODULE_REVOCATIONS`), not index deletion.
4. Record the release revision, key fingerprint and verification output in the release notes.

Until steps 1-3 have run, launcher commands must use `--registry ./index.json` and must not claim
that the official registry is live.
