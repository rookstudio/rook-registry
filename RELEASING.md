# Releasing the official registry

The registry is published from `rook-registry`. Packages are immutable GitHub release assets; the
root index, revocations, relay directory and relay revocation feed live on the generated `registry`
branch. The launcher reads those documents from raw.githubusercontent.com, with a jsDelivr mirror,
so discovery does not use the GitHub API. Official documents are signed with the registry key
(`keys/official-registry-public.pem`); module packages are signed with the separate module key;
revocations use the revocation key. The private keys stay outside this repository.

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
module entry, checks staged archives, builds each child registry unsigned into a temporary
directory, and validates `relays/source.json` and `relays/revoked.json` while building the relay
directory and relay revocation feed unsigned in the same temporary directory. It then runs the
static release-workflow check and the end-to-end release harness described below. It needs neither
the private key nor the network and must print
`REGISTRY GATE GREEN`.

```bash
./scripts/gate.sh
```

### Release harness

`./scripts/test-release-registry.sh` exercises `scripts/release-registry.sh` without network access
or a real GitHub remote. It builds a throwaway repository with two staged registries, generates
throwaway ECDSA P-256 registry and revocation keys with `openssl`, points `origin` at a bare local
remote and puts a fake `gh` first in `PATH`. It then releases a test tag and checks that:

- every staged `registries/*/packages/*.tar.gz` archive reaches the release payload;
- the `registry` branch carries `index.json`, `registries/*/registry.json`, `revocations.json`,
  `relays.json` and `relay-revocations.json`, and no package bytes;
- every published document's embedded signature verifies with the matching test public key (the
  harness extracts each signature to a `.sig` file and runs `openssl dgst -verify`);
- the published package URLs and digests match the staged archives;
- the private key never appears in the output;
- a repeated tag is refused as immutable, leaving the branch and generated index unchanged, and a
  later distinct tag appends one branch commit while keeping the earlier assets.

Registry signatures are carried in each document's `signature` field; a release does not publish
detached `.sig` assets. The harness is the offline regression for the release script and runs as
part of `./scripts/gate.sh`.

## Publish

Choose a new immutable tag for every publication. The script refuses a tag whose release already
exists, so package bytes and pinned digests never change behind a published URL. Run
`./scripts/gate.sh` first; do not publish from a tree that fails the gate.

### Automated release from a tag

Pushing a tag named `registry-v<date>.<n>`, for example `registry-v2026-12-07.1`, runs
`.github/workflows/release.yml`. The tag must start with `registry-v`; other tags never publish.
The workflow:

1. checks out the tagged commit with full history and tags;
2. fails unless the repository secret `REGISTRY_SIGNING_KEY` is set, writes it to a `0600`
   temporary file, and removes that file on exit — the key is never echoed or uploaded;
3. re-runs the offline `./scripts/gate.sh` and checks that `revocations.json` exists and parses;
4. runs `./scripts/release-registry.sh "$GITHUB_REF_NAME" --key <temporary-key>`.

The same key signs the relay directory and relay revocation feed by default. The release script
builds `relays.json` from `relays/source.json` and `relay-revocations.json` from
`relays/revoked.json`, verifies the signatures with `keys/official-registry-public.pem`, and
publishes both with the other documents; if either source is absent that document is skipped with
a warning. `--relay-key` and `--relay-public-key` select a separately held relay key instead. An
empty revocation set still publishes a signed `relay-revocations.json`.

`REGISTRY_SIGNING_KEY` holds the ECDSA P-256 registry private key whose public half is
`keys/official-registry-public.pem`. Store it as an Actions secret at repository level; do not
paste it into a workflow file. The run publishes:

- a GitHub release for the tag with every staged `registries/*/packages/*.tar.gz` archive as an
  immutable asset, and
- one commit to the generated `registry` branch containing `index.json`, `revocations.json`,
  `relays.json`, `relay-revocations.json` and `registries/*/registry.json`.

Actions checks out tracked files only, and the staged archives are gitignored during normal
development. The tagged tree must therefore already contain `registries/*/packages/*.tar.gz`
(stage them locally and commit them into the release commit, for example with `git add -f`), or the
preflight fails before anything is published. The manual fallback below runs from the staged
working tree instead.

The job has `contents: write`; the workflow default is `contents: read`. A
`concurrency: registry-release` group with `cancel-in-progress: false` serializes publications, so
two tag pushes cannot race on the branch or the release.

`./scripts/check-release-workflow.sh` statically checks the workflow, this document and the gate
wiring without `gh` or network access; CI runs it directly as well as through the gate.

The manual command remains the fallback for a local run or a workflow outage. It accepts any new
unique tag (including legacy `registry-*` names), publishes the same assets and branch documents,
and requires an authenticated `gh` and the private key path:

```bash
./scripts/release-registry.sh registry-v2026-12-07.1 \
  --key /secure/registry-private.pem
```

The script:

1. builds every child registry and the root index with package URLs rooted at
   `https://github.com/rookstudio/rook-registry/releases/download/<tag>/`;
2. builds and signs `relays.json` from `relays/source.json` and `relay-revocations.json` from
   `relays/revoked.json` with the registry key (or
   `--relay-key`/`--relay-public-key`) and verifies them before uploading;
3. creates the GitHub release and uploads every staged archive;
4. commits `index.json`, `revocations.json`, `relays.json`, `relay-revocations.json` and
   `registries/*/registry.json` to the `registry` branch.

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

Keep previous release assets: they are immutable, so an old index or relay directory can be
restored by republishing the `registry` branch at the previous document commit. Revocation uses the
separate signed revocation feed (`revocations.json` on the registry branch), not deletion of the
index or assets.
The launcher reads it from
`https://raw.githubusercontent.com/rookstudio/rook-registry/registry/revocations.json` with the
jsDelivr mirror, unless `RL_MODULE_REVOCATIONS_URL` or a local `RL_MODULE_REVOCATIONS` replaces it.

Generate or re-sign the empty document before publishing; adding a withdrawal is a deliberate edit
to the builder followed by re-signing. `release-registry.sh` copies the file to the branch when it
exists:

```bash
./scripts/build-revocations.sh --key /secure/revocation-private.pem
```

Relay withdrawal is independent of module revocation: add the relay URL to `relays/revoked.json`,
rebuild and re-sign `relay-revocations.json` through the normal release. The tracked source ships
empty, and an empty set still publishes a signed feed that revokes nothing.

Record the release tag, package digests, key fingerprint when signed, and verification output in
the release notes.
