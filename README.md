# Rook Registry

The official discovery source for Rook. The launcher ships without games or game-specific code;
this repository is a signed **index of independently published registries**, and each publisher
owns its own module entries and package URLs.

> **Project status: active development.** Rook is early-stage and the module host contract is
> stabilizing. A registry entry is a distribution record, not a compatibility or support guarantee.
> Read [`rook/STATUS.md`](https://github.com/rookstudio/rook/blob/main/STATUS.md) and the
> [support matrix](https://github.com/rookstudio/rook/blob/main/docs/support-matrix.md) before
> treating an entry as a supported integration.

> **Publication status: released signed.** The default index is
> `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/index.json`, with a
> jsDelivr mirror when that host is unavailable. Both are static files, so the launcher never
> spends GitHub API quota on discovery. The index, child registries and official packages are
> signed with the registry key in [`keys/official-registry-public.pem`](keys/official-registry-public.pem);
> module manifests use the separate module anchor. The optional recipe-pack feed is signed with
> that module key and published under `recipe-packs/` on the same branch. The private keys stay
> outside this repository. See [`RELEASING.md`](RELEASING.md).

The index is deliberately small. A game can live in its own directory or repository and publish
its own registry; adding it here is one entry, not a launcher release. The official games share
the [`rook-games`](https://github.com/rookstudio/rook-games) workspace, one directory per game.
Community publishers use the same shape with `tier: community` and may be enabled explicitly by
the user.

Content repositories:

- [`rook-games`](https://github.com/rookstudio/rook-games) — official games that need compiled
  behavior (`minecraft`, `sunrise`, `terraria`, `rimworld`, `hytale`, `ss14`, `drg`); typical
  BepInEx/Thunderstore games are data packs in `rook-modules`' `recipes` module.
- [`rook-modules`](https://github.com/rookstudio/rook-modules) — official optional account providers
  (`accounts.microsoft` and `accounts.elyby`), the generic `steam` game surface, the local
  `library` recipes, the game-neutral `netplay` provider, the optional `discord` Rich Presence
  publisher and other non-game modules. Its `dev` extension is developer-only and never part of
  this normal index: `registries/dev/source.json` is `enabled: false` with
  `channel: "developer"` / `developerOnly: true`, so the builder skips it.

Community publishers can publish their own child registries with `tier: community`; none are
bundled into this official index by default. The `dev` child registry is an explicit developer
feed, not a normal catalog entry: build it outside `registries/` with
`../rook-modules/scripts/build-dev-registry.sh --out /tmp/rook-dev-registry` and use
`--registry /tmp/rook-dev-registry/index.json` or
`RL_REGISTRY=/tmp/rook-dev-registry/index.json`. The default index never lists or installs `dev`,
and normal packaging/signing selections skip the disabled developer source.

## Layout

```text
index.json                       generated root index, published on the `registry` branch (never `main`)
revocations.json                 tracked signed withdrawal snapshot
index.schema.json
feeds/recipes.json               recipe-pack feed pin: modules release tag, asset name and SHA-256
keys/official-registry-public.pem  public half of the registry signing key
keys/official-revocation-public.pem public half of the revocation signing key
keys/official-module-public.pem   module publisher anchor (module manifests and the pack feed)
keys/README.md                     fingerprints and rotation rules
relays/source.json                 tracked netplay relay directory source (empty by default)
relays/revoked.json                tracked netplay relay revocation source (empty by default)
registries/<publisher>/
  source.json                    publisher metadata and optional URL override
  modules/*.json                 module offers
  packages/*.tar.gz              staged archives (gitignored)
  registry.json                  generated signed child registry (gitignored)
scripts/build-registry.py        build one child registry
scripts/build-registry-set.py    build every child and the index
scripts/build-relay-directory.py build the signed relay directory
scripts/build-relay-revocations.py build the signed relay revocation feed
scripts/release-registry.sh      publish packages, documents and the recipe-pack feed
scripts/check-registry-versions.py  refuse version regressions and mutable package digests
scripts/sign-registry-set.sh     build and sign a release
scripts/stage-packages.sh        distribute build archives into child directories
scripts/verify-pack-feed.py      verify a signed recipe-packs/ feed directory
scripts/verify-packages.sh       native package gate for every staged child registry
scripts/gate.sh                  offline source/child validation and release checks
scripts/check-quality.py         offline metadata, feed and revocation audit
scripts/check-release-readiness.sh  gate plus quality audit and negative probe
scripts/test-release-registry.sh hermetic release end-to-end test
registry.schema.json             child registry schema
docs/registry.md                 canonical signing format
docs/QUALITY.md                  quality-audit scope and release invocation
```

`registries/<publisher>/modules/*.json` is the central staging copy used to build the official
release index. The publisher repository owns its generated child `registry.json`; keep the staged
entries and that child output in sync when a package changes. Each package URL stays relative to
the child `registry.json` in the source tree; the builder fills `package.sha256` from the staged
archive, and a release rewrites the URL to an immutable release asset. The root index records the
child document URL and its whole-document SHA-256, so a signed index pins exactly which registry a
user will read.

## Build and publish

```bash
# Put game archives built by the game repositories into the matching publisher directories.
./scripts/stage-packages.sh ../rook-games/games/minecraft/artifacts/modules
./scripts/stage-packages.sh ../rook-modules/artifacts/modules

# Validate sources, metadata quality and child builds offline before publishing.
./scripts/check-release-readiness.sh

# Validate every staged archive with the launcher's own manifest, ABI, provenance and
# signature rules. The release script runs this again with --require-all and refuses unsigned
# packages, so this is also the local dry run.
RL_BINARY=../rook/artifacts/rl-publish/rl \
  ./scripts/verify-packages.sh --trust-key keys/official-module-public.pem --require-all

# Unsigned development index with relative package URLs.
./scripts/build-registry-set.py

# Publish: package assets to one GitHub release, index and child documents to the `registry`
# branch, and the pinned recipe-pack feed to `recipe-packs/`. The launcher reads the documents over
# raw.githubusercontent.com and jsDelivr, not the API.
./scripts/release-registry.sh registry-v2026-12-14.13 \
  --key /secure/registry-private.pem \
  --pack-feed feeds/recipes.json
```

`--pack-feed` names the pin that records the immutable `rook-modules` release asset and its
SHA-256. The release fetches the public
`https://github.com/rookstudio/rook-modules/releases/download/<tag>/<asset>` URL with `curl` (no
cross-repository token), checks the digest, extracts it to a scratch directory, runs
`scripts/verify-pack-feed.py` against the module public key, and copies only `recipe-packs/` to the
branch. `--pack-feed-dir <feed>` imports an already extracted
feed for an offline or manual release instead of downloading. A tagged release refuses a pin whose
An all-zero digest is refused: publish the `feed-v*` (or `modules-v*`) release first, commit the
digest in `feeds/recipes.json`, then push the `registry-v*` tag. See
[`docs/registry.md`](docs/registry.md#recipe-pack-feed).

An unsigned development release omits `--key`; it is accepted under permissive trust, the default,
and is not the official path. The public half lives at `keys/official-registry-public.pem` and is embedded
in `rl`, so official clients need no environment key. `index.json`, `relays.json`,
`relay-revocations.json` and `registries/*/registry.json` are generated on the `registry` branch by
`release-registry.sh`; they are never committed to `main`. `revocations.json` is the one tracked
signed snapshot: clients need a verified withdrawal document even before the first release fetch,
and a release replaces it deliberately. `main` carries sources plus that snapshot, and
`rook-registry` CI runs `scripts/gate.sh`, which validates
every `source.json`, module entry, relay source and relay revocation source, builds each child
registry, relay directory and relay revocation feed unsigned in a temporary directory when its
packages are staged, runs the native publication gate over staged archives when `RL_BINARY` is
set, checks the `feeds/recipes.json` pin schema, and runs the hermetic release harness. The
separate `scripts/check-release-readiness.sh` adds the metadata audit in
[`docs/QUALITY.md`](docs/QUALITY.md). The
release path is stricter: `release-registry.sh` requires `RL_BINARY`, runs
`verify-packages.sh --require-all` with `keys/official-module-public.pem`, and refuses every
unsigned package before creating a tag, release or branch commit. The harness signs a throwaway
fixture with generated registry, revocation and module keys, builds a one-pack feed and its pinned
release archive, and pushes it to a local bare remote; the gate uses no production key, publishes
no real release, needs no network, and never rewrites tracked files.

## Launcher usage

```bash
# The default is the published registry; an explicit index also works.
rl module registry list
rl module registry install <game>
rl module registry install <game> --with accounts.elyby
rl module registry list --registry ./index.json
```

`RL_REGISTRY` or the configured default points at the published root index. `--refresh` bypasses
the five-minute per-document cache; a failed fetch falls back to the last verified copy while it is
inside the configured offline grace. The canonical host is raw.githubusercontent.com and the
fallback is the jsDelivr mirror of the same branch; both are static files. A broken child registry
is reported and skipped; the remaining catalog stays usable.

## Entry rules

- A child registry's entries have `kind` `game` or `extension`; the Discover surface groups games
  first.
- `optional: true` means the module is never pulled in implicitly. It can be selected with
  `--with` or installed as its own entry.
- `default: true` is presentation metadata for an "install recommended" action; it does not make an
  optional module mandatory.
- `dependencies` are required version ranges. The launcher resolves the highest published version
  in each range and validates the whole set through the normal module loader.
- `package.url` may be absolute (a release asset in a game's own repository) or relative (a static
  package beside that child registry).
- `triggers` is optional advisory discovery metadata: unique, ordinally sorted tokens from the
  closed set (`app-installed:steam`, `app-installed:discord`, `app-installed:epic`), at most eight
  per offer. The host detector may suggest an offer; a trigger never authorizes execution.
- Every archive is verified against `package.sha256`, then the module manifest goes through the
  normal signing/staging gate.
The root index's child `sha256` is verified before the child signature, so a signed child pinned by
digest cannot be swapped by a compromised static host without detection. A child without a digest
relies on its signature alone; an external child can omit the digest while it is being brought up,
but release registries should pin it.

## Moving a registry to another repository

1. Keep the same child registry shape and publish it at a stable URL.
2. Update `registries/<publisher>/source.json` with the absolute URL, or remove the local directory
   and add the entry to the root index source list.
3. Rebuild and sign the root index. The launcher needs no code change.

Third-party modules do not need to be in this registry. Users can install a local directory or
`.zip`/`.tar.gz` package with `rl module install`; a community index is just another signed index or
child registry URL. External module development is experimental at this stage; an entry here is not
a promise of maintenance, compatibility or official support.

## Account providers

Microsoft and Ely.by are independent identity providers, not games. Both ship as optional official
`accounts.*` packages from `rook-modules`; the base launcher bundles neither. A user who wants one
installs it from the account-provider child registry. Community publishers remain free to host
other providers under their own `tier: community` registries.

## Signing

The index and each child registry use ECDSA P-256/SHA-256 over the canonical text described in
[`docs/registry.md`](docs/registry.md). The launcher embeds the official registry and module public keys
([`keys/official-registry-public.pem`](keys/official-registry-public.pem), SHA-256
`a22393037c961f0c3066d21d07c73ad275f1a38e30c1a3b7bdc5b245454e7f6f`), so a default installation
verifies the official release. A deployment that signs with another key sets
`RL_REGISTRY_TRUST_KEY` and `RL_MODULE_TRUST_KEY` to the matching public PEM. An unsigned document
is accepted only under permissive trust, which is the default module and registry mode; pinned
trust refuses it. The official release is signed.

Do not commit private keys. A checked-in private key compromises every future official release.

## License

[Apache-2.0](LICENSE) for the tooling and schemas, CC0-1.0 for Rook-authored registry metadata,
CC-BY-4.0 for documentation. Third-party metadata keeps its source license. See
[LICENSING.md](LICENSING.md).
