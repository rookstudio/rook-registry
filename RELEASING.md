# Releasing the official registry

Packages are immutable GitHub release assets; root index, revocations, relay directory, relay revocation feed, recipe-pack feed and update-key-signed `official-addons/<channel>/<rid>/inventory.v1.json` (with `.sig` and optional `.sig.next`) live on generated `registry` branch. Launcher reads raw.githubusercontent.com with jsDelivr mirror; discovery uses no GitHub API. Official documents use registry key (`keys/official-registry-public.pem`); module packages and recipe-pack feed use separate module key; revocations use revocation key. Official-addons inventory is signed by update-role key compiled into `rook/src/Re.LauncherHost/OfficialTrust.cs` (`UPDATE_SIGNING_KEY`, plus `UPDATE_PREVIOUS_SIGNING_KEY` during rotation). Private keys stay outside this repository. Disabled/developer-only sources (`registries/dev`) are never packaged, published, routed by root index or copied to the branch by a production release.

## Official add-ons feed (per RID)

Default feed `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/official-addons/stable/linux-x64/inventory.v1.json` for `linux-x64`. Release builds/signs one inventory per explicit RID; pass `--official-addons-rid <rid>` with a host release inventory for that RID. Other platforms set `RL_OFFICIAL_ADDONS_URL` to the published channel/RID URL (e.g. `.../official-addons/stable/win-x64/inventory.v1.json`); launcher verifies against compiled update anchor. Default channel `stable`; `--official-addons-channel` selects another canonical channel. Missing keys, host release RID mismatch, stale/missing package archive, tampered signature or generation rollback fail before `gh release create` or branch update. Generation is monotonic against previous published `official-addons/<channel>/<rid>/inventory.v1.json` (`--official-addons-generation` must be greater when provided; else advances by one). During update-anchor rotation the release carries `.sig` (previous key) and `.sig.next` (new key).

Production secrets/inputs: `UPDATE_SIGNING_KEY` (update-role private key matching compiled anchor); `UPDATE_PREVIOUS_SIGNING_KEY` + `UPDATE_PREVIOUS_ANCHOR_SHA256` (rotation only; pins previous normalized public-PEM SHA-256); `REGISTRY_SIGNING_KEY` (registry-role private key matching `keys/official-registry-public.pem`); sibling checkouts of `rook` and `rook-modules` at matching official head (workflow checks them out). Launcher checkout builds `tools/Re.ReleaseInventory` and `scripts/build-host-release-inventory.sh` for the protected host release inventory over bundled base modules; package staging and `build-official-addons.sh` also use local `rook-games`.

## Prerequisites

Reviewed `rook-games`/`rook-modules` sources built with matching SDK; published immutable `rook-modules` `recipe-packs-*.tar.gz` asset with reviewed pin in `feeds/recipes.json` (tag, asset, lowercase SHA-256); `python3`, `jq`, `openssl`, `tar`, `curl`, authenticated `gh`, launcher binary from matching release; registry/revocation ECDSA P-256 private keys outside repo + public halves in `keys/`; module public key `keys/official-module-public.pem` (feed adds no secret); update-role key (`UPDATE_SIGNING_KEY`, rotation keys), built `Re.ReleaseInventory` and protected host release inventory from `rook/scripts/build-host-release-inventory.sh`; write access to `rookstudio/rook-registry` and tag permission.

## Build packages and stage them

```bash
./rook-games/scripts/package-all.sh
./rook-modules/scripts/package-module.sh
cd rook-registry
./scripts/stage-packages.sh ../rook-games/games/{minecraft,rimworld,sunrise,terraria,ss14,drg}/artifacts/modules
./scripts/stage-packages.sh ../rook-modules/artifacts/modules
```

Stager reads archive `module.json` and compares id/version with central `registries/<publisher>/modules/<id>.json`. Version bump fails by default; `--update` rewrites entry `version` and `package.url` from archive while keeping other fields.

## Publish the recipe-pack feed

Clean-start reset deletes releases/tags/generated `registry` branch; see [`rook/workspace/history/release-reset.md`](../rook/workspace/history/release-reset.md). Monotonic version guard has no previous baseline after branch deletion; reset must be explicit and backed up.

Recipe-pack feed is signed pack data, not a module package. A `rook-modules` release publishes immutable `recipe-packs-<tag>.tar.gz`; a `feed-v*` release carries only the feed, a `modules-v*` release can carry it beside module archives. Pin:

```json
{ "schemaVersion": 1, "id": "recipes", "release": "feed-v2026-12-10.1",
  "asset": "recipe-packs-feed-v2026-12-10.1.tar.gz",
  "sha256": "63babc5a28086f77c8c6e5cda56136f733bf2dfe648e81dd939260a61c75751b" }
```

All-zero template allowed before first publication; tagged release refuses it. Current commit pins real feed. Order: publish `rook-modules` `feed-v*` (or `modules-v*` with same asset) and copy archive SHA-256; commit real `release`, `asset`, lowercase `sha256` in `feeds/recipes.json` and run `./scripts/gate.sh`; push `registry-v*` tag. Before creating release, `scripts/release-registry.sh` extracts `registries/` from live `registry` branch and runs `scripts/check-registry-versions.py`: newer version allowed, downgrade or changed digest under same version refused before mutation; removal allowed and warned. Release fetches pinned public `https://github.com/rookstudio/rook-modules/releases/download/<tag>/<asset>` with `curl` (workflow token needs no `rook-modules` access), verifies digest, extracts and verifies feed.

Local inspection: `./scripts/verify-pack-feed.py --feed /path/to/extracted/recipe-packs --public-key keys/official-module-public.pem`. Verifier rejects missing `index.json`/`index.sig`, symlink, unlisted/missing file, unsafe/duplicate pack id, non-lowercase/mismatching digest, invalid base64 and bad signature over exact index bytes. Offline/manual release: `--pack-feed-dir <feed>` to `release-registry.sh` (same verifier, no download).

## Gate and release harness

Offline gate validates every `source.json` and module entry, staged archives, builds child registries/relay docs unsigned in temp, validates `relays/source.json` and `relays/revoked.json`, runs native publication gate when packages staged (`RL_BINARY` required), static release-workflow check and end-to-end harness. No private key/network; prints `REGISTRY GATE GREEN`.

```bash
RL_BINARY=../rook/artifacts/rl-publish/rl ./scripts/gate.sh
```

Release path repeats package gate with official module key and `--require-all`: unsigned, host-owned, ABI-mismatched, provenance-mismatched, missing or unreferenced packages fail before `gh release create`/branch touch. `--allow-unsigned` is local draft only, never tagged release.

`./scripts/test-release-registry.sh` exercises `release-registry.sh` without network/real remote: throwaway repo with two staged registries and one-pack signed feed, throwaway ECDSA P-256 registry/revocation/module keys via `openssl`, bare local remote, fake `gh` first in `PATH`. Checks every staged archive reaches release payload; `registry` branch carries exactly `index.json`, `registries/*/registry.json`, `revocations.json`, `relays.json`, `relay-revocations.json`, `recipe-packs/` (no package bytes/feed archive); every published document signature verifies with matching test key (extracted `.sig` + `openssl dgst -verify`) and feed `index.sig` verifies over exact bytes; URLs/digests match staged archives/feed pin; verifier refuses tampered digest/unlisted file/symlink/uppercase digest/missing signature/invalid base64; no private key material in output/branch; repeated tag refused immutable with branch/index unchanged, later distinct tag appends one commit keeping earlier assets; offline `--pack-feed-dir` imports same verified feed without download. Registry signatures live in each document's `signature` field (no detached `.sig` assets).

## Publish

Use a new immutable tag per publication; script refuses an existing release tag, so bytes/pinned digests never change behind a URL. Run `./scripts/gate.sh` first; never publish from a failing tree.

Automated release from tag `registry-v<date>.<n>` (e.g. `registry-v2026-12-07.1`) runs `.github/workflows/release.yml`; tags must start `registry-v`. Workflow: checkout tagged commit with full history/tags + matching official `rook` and `rook-modules` sources under `rook/` and `rook-modules/`; build `rl` and `tools/Re.ReleaseInventory`, run `rook/scripts/build-host-release-inventory.sh --rid linux-x64 --out "$RUNNER_TEMP/host-release-inventory.json"` over bundled base modules; fail unless `REGISTRY_SIGNING_KEY` and `UPDATE_SIGNING_KEY` set, write each to `0600` temp file under `umask 077`, remove all key files on exit, compare update key public fingerprint with compiled `OfficialTrust` anchor via `rook/scripts/update-anchor-public-key.sh` and `update-anchor-fingerprint.sh` (keys never echoed/uploaded); rotation writes `UPDATE_PREVIOUS_SIGNING_KEY` to `0600` temp file and requires `UPDATE_PREVIOUS_ANCHOR_SHA256`; preflight checks tag prefix, `revocations.json`, staged packages, module public key and non-zero `feeds/recipes.json` pin; re-run `./scripts/gate.sh`; run `./scripts/release-registry.sh` with `$GITHUB_REF_NAME`, temp registry key, `--pack-feed feeds/recipes.json`, `--official-addons`, `--official-addons-rid linux-x64`, `--official-addons-channel stable`, `--host-release "$RUNNER_TEMP/host-release-inventory.json"`, temp update key via `--update-key`, compiled anchor via `--update-public-key`, `--inventory-tool`, `--official-addons-builder` from `rook/scripts/official-addons-inventory.sh` (plus `--update-previous-key`/`--update-previous-anchor-sha256` during rotation).

Same key signs relay directory and relay revocation feed by default. Release builds `relays.json` from `relays/source.json` and `relay-revocations.json` from `relays/revoked.json`, verifies signatures with `keys/official-registry-public.pem`, publishes both; absent source skips that document with warning. `--relay-key`/`--relay-public-key` select separate relay key. Empty revocation set still publishes signed `relay-revocations.json`.

`REGISTRY_SIGNING_KEY` holds ECDSA P-256 registry private key whose public half is `keys/official-registry-public.pem`; store as repository-level Actions secret, never in workflow. Run publishes GitHub release with every staged `registries/*/packages/*.tar.gz` as immutable asset and one commit to `registry` branch containing `index.json`, `revocations.json`, `relays.json`, `relay-revocations.json`, `registries/*/registry.json` and verified `recipe-packs/` feed. Actions checks out tracked files only and staged archives are gitignored, so tagged tree must already contain staged archives (stage locally and commit into release commit, e.g. `git add -f`) or preflight fails before publishing; manual fallback runs from staged working tree.

Job has `contents: write` (workflow default `contents: read`); `concurrency: registry-release` with `cancel-in-progress: false` serializes publications so tags cannot race. `./scripts/check-release-workflow.sh` statically checks workflow, this document and gate wiring without `gh`/network; CI runs it directly and through gate.

Manual fallback accepts any new unique tag (including legacy `registry-*`), publishes same assets/documents, needs authenticated `gh` and private key path:

```bash
./scripts/release-registry.sh registry-v2026-12-07.1 \
  --key /secure/registry-private.pem --pack-feed feeds/recipes.json \
  --official-addons --official-addons-rid linux-x64 \
  --host-release /secure/host-release-inventory.json \
  --update-key /secure/update-private.pem --update-public-key /secure/update-public.pem

# Offline fallback: import already extracted, signed feed instead of downloading asset.
./scripts/release-registry.sh registry-v2026-12-07.1 \
  --key /secure/registry-private.pem --pack-feed-dir /path/to/extracted/recipe-packs
```

Script steps: build/verify `revocations.json` and sign `relays.json`/`relay-revocations.json` with registry key (or relay overrides); import recipe-pack feed before any release effect (fetch pinned public asset with `curl`, check SHA-256 against `feeds/recipes.json`, reject unsafe members, extract, verify index signature/every digest); run `verify-packages.sh --trust-key keys/official-module-public.pem --require-all` over staged archives using `RL_BINARY` (unsigned/ABI-mismatched/host-owned/unreferenced package stops release; disabled/developer sources incl. `registries/dev` excluded); build active child registries/root index with package URLs rooted at `https://github.com/rookstudio/rook-registry/releases/download/<tag>/`; with `--official-addons`, check update key against `--update-public-key` (and compiled anchor from checked-out `rook` source when `--repo rookstudio/rook-registry`), validate host release inventory RID/generation against previous `official-addons/<channel>/<rid>/inventory.v1.json`, invoke `official-addons-inventory.sh` to extract exact allowlist from staged active registries (verifying child registry and package v6 signatures), build/sign with `--update-key` (rotation adds previous key/anchor), verify role-bound `inventory.v1.json`, `.sig`, `.sig.next` before release creation; validate routes/child digests and run native `module registry verify` before `gh release create`; create release and upload active staged archives; commit `index.json`, `revocations.json`, `relays.json`, `relay-revocations.json`, `recipe-packs/`, `registries/*/registry.json` and `official-addons/<channel>/<rid>/inventory.v1.json` with `.sig` (and `.sig.next` during rotation) to `registry` branch, preserving other channels/RIDs. Private key never enters repo; launcher embeds matching public key so official clients verify without env config.

## Verify before announcing

```bash
rook_rl=../rook/artifacts/rl-publish/rl
RL_REGISTRY_TRUST_KEY=$PWD/keys/official-registry-public.pem \
  "$rook_rl" module registry verify --registry ./index.json

tmp=$(mktemp -d); mkdir -p "$tmp/home" "$tmp/data"
RL_MODULE_TRUST_MODE=pinned HOME="$tmp/home" XDG_DATA_HOME="$tmp/data" \
  DOTNET_BUNDLE_EXTRACT_BASE_DIR="$tmp/bundle" \
  "$rook_rl" module registry install <game> \
  --registry https://raw.githubusercontent.com/rookstudio/rook-registry/registry/index.json
rm -rf "$tmp"
```

Failed signature/freshness/child digest/package digest/extract refuses install; use `--refresh` for freshly published docs inside five-minute cache. Verify feed independently:

```bash
tmp=$(mktemp -d)
git clone --depth 1 --branch registry https://github.com/rookstudio/rook-registry "$tmp/branch"
./scripts/verify-pack-feed.py --feed "$tmp/branch/recipe-packs" --public-key keys/official-module-public.pem
rm -rf "$tmp"
```

Feed is served from `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/recipe-packs/index.json` (jsDelivr mirror); `index.sig` is detached signature over exact index bytes. Hermetic official-addons proof: `../rook/scripts/check-official-addons.sh` (throwaway keys, sample module, allowlist extraction, signing/rotation, native checks, launcher admission) from checkout with built launcher + `Re.ReleaseInventory`. Complete staged official-addon tree: `../rook/scripts/build-official-addons.sh --rid linux-x64` with explicit key paths (builds host release inventory when not passed, packages launcher modules, runs native checks, extracts allowlist, writes inventory + `.sig`/`.sig.next`).

## Rollback and revocation

Previous release assets are immutable: restore old index/relay/feed by republishing `registry` branch at previous document commit. Withdraw a pack: remove from `rook-modules` feed, publish new modules release, pin new digest in `feeds/recipes.json`, tag new registry release; launcher keeps previous verified generation for rollback. Revocation uses separate signed revocation feed (`revocations.json` on `registry` branch), not index/asset deletion. Launcher reads `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/revocations.json` (jsDelivr mirror) unless `RL_MODULE_REVOCATIONS_URL` or local `RL_MODULE_REVOCATIONS` overrides. Generate/resign empty doc before publishing; adding withdrawal is deliberate builder edit + re-sign; `release-registry.sh` copies existing file to branch (`./scripts/build-revocations.sh --key /secure/revocation-private.pem`). Relay withdrawal is independent: add relay URL to `relays/revoked.json`, rebuild/resign `relay-revocations.json` through normal release; tracked source ships empty and empty set still publishes signed feed. Record release tag, package digests, signed key fingerprint and verification output in release notes.
