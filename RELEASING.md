# Releasing the official registry

The registry is published from `rook-registry`. Packages are immutable GitHub release assets; the
root index, revocations, relay directory, relay revocation feed, recipe-pack feed and the
update-key-signed `official-addons/<channel>/<rid>/inventory.v1.json` (with `.sig` and optional
`.sig.next`) live on the generated `registry` branch. The launcher reads those documents from
raw.githubusercontent.com, with a jsDelivr mirror, so discovery does not use the GitHub API.
Official documents are signed with the registry key (`keys/official-registry-public.pem`); module
packages and the recipe-pack feed are signed with the separate module key; revocations use the
revocation key. The official-addons inventory is signed by the update-role key compiled into
`rook/src/Re.LauncherHost/OfficialTrust.cs` (`UPDATE_SIGNING_KEY`, plus
`UPDATE_PREVIOUS_SIGNING_KEY` during a rotation). The private keys stay outside this repository.
Disabled and developer-only sources such as `registries/dev` are never packaged, published as
release assets, routed by the root index or copied to the `registry` branch by a production
release.

## Official add-ons feed (per RID)

The launcher default feed is
`https://raw.githubusercontent.com/rookstudio/rook-registry/registry/official-addons/stable/linux-x64/inventory.v1.json`
for `linux-x64`. The registry release builds and signs one inventory per explicit RID; pass
`--official-addons-rid <rid>` with a host release inventory produced for that same RID. A host on
another platform cannot use the `linux-x64` inventory: set `RL_OFFICIAL_ADDONS_URL` to the
published URL for its channel/RID (for example
`.../official-addons/stable/win-x64/inventory.v1.json`) and the launcher verifies that document
against the compiled update anchor. The default channel is `stable`; `--official-addons-channel`
selects another canonical channel. Missing keys, a host release RID mismatch, a stale or missing
package archive, a tampered signature or a generation rollback fails before `gh release create`
or any branch update. The inventory generation is monotonic against the previous published
`official-addons/<channel>/<rid>/inventory.v1.json` (`--official-addons-generation` must be greater when
provided; otherwise it advances by one). During an update-anchor rotation the release carries
`.sig` signed by the previous key and `.sig.next` signed by the new key.

Production inputs and secrets:

- `UPDATE_SIGNING_KEY` (repository secret): the update-role private key matching the compiled
  update anchor in the checked-out `rook` source.
- `UPDATE_PREVIOUS_SIGNING_KEY` (repository secret, rotation only): the previous update-role
  private key; `UPDATE_PREVIOUS_ANCHOR_SHA256` (repository variable) pins its normalized
  public-PEM SHA-256.
- `REGISTRY_SIGNING_KEY` (repository secret): the registry-role private key matching
  `keys/official-registry-public.pem`.
- Sibling checkouts of `rook` and `rook-modules` at their matching official head; the release
  workflow checks them out under those names. The launcher checkout builds
  `tools/Re.ReleaseInventory` and `scripts/build-host-release-inventory.sh` to produce the
  protected host release inventory over the bundled base modules. Package staging and
  `build-official-addons.sh` additionally use a local `rook-games` checkout.

## Prerequisites

- Reviewed `rook-games` and `rook-modules` sources built with the matching SDK.
- A published `rook-modules` release whose `recipe-packs-*.tar.gz` asset is immutable, and a
  reviewed pin in `feeds/recipes.json` with its tag, asset name and lowercase SHA-256.
- `python3`, `jq`, `openssl`, `tar`, `curl`, `gh` authenticated for the registry repository, and a
  launcher binary from the matching release.
- The official registry and revocation ECDSA P-256 private keys held outside the repository, plus
  the public halves under `keys/`. The feed needs only the module public key
  (`keys/official-module-public.pem`); it adds no new signing secret. The official-addons
  inventory additionally needs the update-role key matching the compiled update anchor
  (`UPDATE_SIGNING_KEY`; rotation adds `UPDATE_PREVIOUS_SIGNING_KEY` and
  `UPDATE_PREVIOUS_ANCHOR_SHA256`), the built `Re.ReleaseInventory` tool and the protected host
  release inventory from `rook/scripts/build-host-release-inventory.sh`.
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

## Publish the recipe-pack feed

A deliberate clean-start reset deletes releases, tags and the generated `registry` branch;
see [`rook/workspace/release-reset.md`](../rook/workspace/history/release-reset.md) for the
cross-repository runbook. The monotonic version guard has no previous baseline after the
branch is deleted, so the reset must be explicit and backed up.

The recipe-pack feed is signed pack data, not a module package. A `rook-modules` release
publishes one immutable `recipe-packs-<tag>.tar.gz` asset; this repository records which asset the
registry branch must carry. A `feed-v*` release carries only the feed, while a `modules-v*` release
can carry the feed beside the module archives. The pin is one small JSON file:

```json
{
  "schemaVersion": 1,
  "id": "recipes",
  "release": "feed-v2026-12-10.1",
  "asset": "recipe-packs-feed-v2026-12-10.1.tar.gz",
  "sha256": "63babc5a28086f77c8c6e5cda56136f733bf2dfe648e81dd939260a61c75751b"
}
```

Before the first publication the file can carry an all-zero template digest; a tagged release
refuses it. The current commit pins the real feed. Update it in this order:

1. Publish the `rook-modules` `feed-v*` (or a `modules-v*` release carrying the same asset) and
   copy the archive SHA-256 from the attached `.sha256` asset or `sha256sum`.
2. Commit the real `release`, `asset` and lowercase `sha256` in `feeds/recipes.json`, and run
   `./scripts/gate.sh`.
3. Push the `registry-v*` tag. Before creating the release, `scripts/release-registry.sh`
   extracts `registries/` from the live `registry` branch and runs
   `scripts/check-registry-versions.py`. A module may move to a newer version, but a downgrade or a
   changed package digest under the same version is refused before any release or branch mutation.
   Removing a module is allowed and reported as a warning.
4. The release fetches the pinned asset from the public
   `https://github.com/rookstudio/rook-modules/releases/download/<tag>/<asset>` URL with `curl`,
   verifies its digest, extracts it and verifies the feed. The registry workflow's token never
   needs access to `rook-modules`.

To inspect a feed locally before the pin commit:

```bash
./scripts/verify-pack-feed.py \
  --feed /path/to/extracted/recipe-packs \
  --public-key keys/official-module-public.pem
```

The verifier rejects a missing `index.json`/`index.sig`, a symlink, an unlisted or missing file, an
unsafe or duplicate pack id, a non-lowercase or mismatching digest, invalid base64 and a signature
that does not verify over the exact index bytes. For an offline or manual release, pass
`--pack-feed-dir <feed>` to `release-registry.sh` instead of a pin; the same verifier runs and no
download is attempted.

## Gate

Run the offline gate before touching the release pipeline. It validates every `source.json` and
module entry, checks staged archives, builds each child registry unsigned into a temporary
directory, and validates `relays/source.json` and `relays/revoked.json` while building the relay
directory and relay revocation feed unsigned in the same temporary directory. When staged packages
exist it runs the native publication gate; set `RL_BINARY` to a current launcher build or the gate
says it needs one. It then runs the static release-workflow check and the end-to-end release
harness described below. It needs neither the private key nor the network and must print
`REGISTRY GATE GREEN`.

```bash
RL_BINARY=../rook/artifacts/rl-publish/rl ./scripts/gate.sh
```

The release path repeats the package gate with the official module key and `--require-all`:
unsigned, host-owned, ABI-mismatched, provenance-mismatched, missing or unreferenced packages fail
before `gh release create` or the `registry` branch is touched. `--allow-unsigned` exists only for
a local draft and must never be used for a tagged release.

### Release harness

`./scripts/test-release-registry.sh` exercises `scripts/release-registry.sh` without network access
or a real GitHub remote. It builds a throwaway repository with two staged registries and a one-pack
signed recipe-pack feed, generates throwaway ECDSA P-256 registry, revocation and module keys with
`openssl`, points `origin` at a bare local remote and puts a fake `gh` first in `PATH`. It then
releases test tags and checks that:

- every staged `registries/*/packages/*.tar.gz` archive reaches the release payload;
- the `registry` branch carries exactly `index.json`, `registries/*/registry.json`,
  `revocations.json`, `relays.json`, `relay-revocations.json` and the `recipe-packs/` feed files,
  and no package bytes or feed archive;
- every published document's embedded signature verifies with the matching test public key (the
  harness extracts each signature to a `.sig` file and runs `openssl dgst -verify`), and the feed's
  detached `index.sig` verifies with the module public key over the exact index bytes;
- the published package URLs and digests match the staged archives, every feed digest matches its
  pack bytes, and the downloaded archive digest matches `feeds/recipes.json`;
- the verifier refuses a tampered digest, an unlisted file, a symlink, an uppercase digest, a
  missing signature and invalid base64;
- no private key material appears in the output or on the branch;
- a repeated tag is refused as immutable, leaving the branch and generated index unchanged, and a
  later distinct tag appends one branch commit while keeping the earlier assets;
- an offline `--pack-feed-dir` release imports the same verified feed without a download.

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

1. checks out the tagged commit with full history and tags, plus the matching official `rook` and
   `rook-modules` sources under `rook/` and `rook-modules/`;
2. builds the launcher publication gate (`rl`) and `tools/Re.ReleaseInventory`, then runs
   `rook/scripts/build-host-release-inventory.sh --rid linux-x64 --out
   "$RUNNER_TEMP/host-release-inventory.json"` over the bundled base modules;
3. fails unless the repository secrets `REGISTRY_SIGNING_KEY` and `UPDATE_SIGNING_KEY` are set,
   writes each to a `0600` temporary file under `umask 077`, removes every key file on exit, and
   compares the update key's public fingerprint with the compiled `OfficialTrust` anchor from
   `rook/scripts/update-anchor-public-key.sh` and `rook/scripts/update-anchor-fingerprint.sh` —
   keys are never echoed or uploaded. During a rotation it also writes
   `UPDATE_PREVIOUS_SIGNING_KEY` to a `0600` temporary file and requires
   `UPDATE_PREVIOUS_ANCHOR_SHA256`;
4. runs the preflight: the tag prefix, `revocations.json`, staged packages, the module public key,
   and a `feeds/recipes.json` pin whose digest is not the all-zero template;
5. re-runs the offline `./scripts/gate.sh`;
6. runs `./scripts/release-registry.sh` with `$GITHUB_REF_NAME`, the temporary registry key,
   `--pack-feed feeds/recipes.json`, `--official-addons`, `--official-addons-rid linux-x64`,
   `--official-addons-channel stable`, `--host-release
   "$RUNNER_TEMP/host-release-inventory.json"`, the temporary update key via `--update-key`, the
   compiled public anchor via `--update-public-key`, `--inventory-tool`, and the
   `--official-addons-builder` from `rook/scripts/official-addons-inventory.sh` (plus
   `--update-previous-key` and `--update-previous-anchor-sha256` during rotation).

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
  `relays.json`, `relay-revocations.json`, `registries/*/registry.json` and the verified
  `recipe-packs/` feed.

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
  --key /secure/registry-private.pem \
  --pack-feed feeds/recipes.json \
  --official-addons --official-addons-rid linux-x64 \
  --host-release /secure/host-release-inventory.json \
  --update-key /secure/update-private.pem \
  --update-public-key /secure/update-public.pem

# Offline fallback: import an already extracted, signed feed instead of downloading the asset.
./scripts/release-registry.sh registry-v2026-12-07.1 \
  --key /secure/registry-private.pem \
  --pack-feed-dir /path/to/extracted/recipe-packs
```

The script:

1. builds and verifies `revocations.json`, and builds and signs `relays.json` from
   `relays/source.json` and `relay-revocations.json` from `relays/revoked.json` with the registry
   key (or `--relay-key`/`--relay-public-key`);
2. imports the recipe-pack feed before any release effect: it fetches the pinned `rook-modules`
   asset from its public release URL with `curl`, checks its SHA-256 against `feeds/recipes.json`,
   rejects unsafe archive members, extracts it to a scratch directory and verifies the index
   signature and every digest;
3. runs `scripts/verify-packages.sh --trust-key keys/official-module-public.pem --require-all`
   over every staged archive, using `RL_BINARY`; an unsigned, ABI-mismatched, host-owned or
   unreferenced package stops the release here. Disabled and developer-only registry sources
   (including `registries/dev`) are excluded from release assets, the root index routing and
   branch child registries;
4. builds every active child registry and the root index with package URLs rooted at
   `https://github.com/rookstudio/rook-registry/releases/download/<tag>/`;
5. when `--official-addons` is passed, checks the update key against
   `--update-public-key` (and against the compiled anchor from the checked-out `rook` source
   when `--repo rookstudio/rook-registry`), validates the host release inventory RID and
   generation against the previous `official-addons/<channel>/<rid>/inventory.v1.json`, invokes the
   `official-addons-inventory.sh` builder to extract the exact allowlist from staged active
   registries (verifying child registry and package v6 signatures) and build/sign with
   `--update-key` (plus `--update-previous-key` and `--update-previous-anchor-sha256` for
   rotation), and verifies role-bound `inventory.v1.json`, `.sig` and `.sig.next` before any
   release is created; the release also validates every index route/child digest and runs the
   native `module registry verify` before `gh release create`;
6. creates the GitHub release and uploads every active staged archive;
7. commits `index.json`, `revocations.json`, `relays.json`, `relay-revocations.json`,
   `recipe-packs/`, `registries/*/registry.json` and
   `official-addons/<channel>/<rid>/inventory.v1.json` with `.sig` (and `.sig.next` during
   rotation) to the `registry` branch, preserving other published channels and RIDs.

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

Verify the published feed independently before announcing it:

```bash
tmp=$(mktemp -d)
git clone --depth 1 --branch registry https://github.com/rookstudio/rook-registry "$tmp/branch"
./scripts/verify-pack-feed.py \
  --feed "$tmp/branch/recipe-packs" \
  --public-key keys/official-module-public.pem
rm -rf "$tmp"
```

The feed is served from
`https://raw.githubusercontent.com/rookstudio/rook-registry/registry/recipe-packs/index.json`, with
the jsDelivr mirror of the same path. Its `index.sig` is a detached signature over the exact
`index.json` bytes, so a host that rewrites the document invalidates it.

For a hermetic end-to-end proof of the official-addons pipeline (throwaway keys, sample module,
allowlist extraction, inventory signing/rotation, native registry checks and launcher admission)
run `../rook/scripts/check-official-addons.sh` from a checkout with built launcher and
`Re.ReleaseInventory` artifacts. To build the complete staged official-addon registry tree in a
scratch directory from sibling `rook-modules` and `rook-games` checkouts, use
`../rook/scripts/build-official-addons.sh --rid linux-x64` with explicit key paths; it builds the
host release inventory via `build-host-release-inventory.sh` when `--host-release` is not passed,
packages launcher-owned modules with `package-module.sh`, runs the native `module registry
check`/`verify` gates, extracts exactly the allowlist and writes
`official-addons/<channel>/<rid>/inventory.v1.json` with `.sig`/`.sig.next`. The production registry
workflow invokes `official-addons-inventory.sh` through `release-registry.sh` and never copies a
private key into the repository or branch.

## Rollback and revocation

Keep previous release assets: they are immutable, so an old index, relay directory or
`recipe-packs/` feed can be restored by republishing the `registry` branch at the previous document
commit. To withdraw a pack, remove it from the `rook-modules` feed, publish a new modules release,
pin the new archive digest in `feeds/recipes.json`, and tag a new registry release; the launcher
keeps the previous verified generation for rollback. Revocation uses the separate signed revocation
feed (`revocations.json` on the registry branch), not deletion of the index or assets.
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
