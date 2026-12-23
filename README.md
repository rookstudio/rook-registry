# Rook Registry

Official discovery source for Rook: a signed **index of independently published registries**; each publisher owns its module entries and package URLs. The launcher ships without games/game-specific code.

> **Project status: active development.** Early-stage; module host contract stabilizing. An entry is a distribution record, not a compatibility/support guarantee. Read [`rook/STATUS.md`](https://github.com/rookstudio/rook/blob/main/STATUS.md) and the [support matrix](https://github.com/rookstudio/rook/blob/main/docs/support-matrix.md) before treating an entry as supported.

> **Publication status: released signed.** Default index: `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/index.json`, with jsDelivr mirror. Both are static files, so discovery spends no GitHub API quota. Index, child registries and official packages use the registry key in [`keys/official-registry-public.pem`](keys/official-registry-public.pem); module manifests use the separate module anchor; optional recipe-pack feed uses that module key under `recipe-packs/` on the same branch. Private keys stay outside this repository. See [`RELEASING.md`](RELEASING.md).

The index is deliberately small: a game can live in its own repo and publish a child registry; adding it here is one entry, not a launcher release. Official games share [`rook-games`](https://github.com/rookstudio/rook-games), one directory per game or shared descriptor-driven family. Community publishers use the same shape with `tier: community`, enabled explicitly by the user.

Content repositories: [`rook-games`](https://github.com/rookstudio/rook-games) (compiled games `minecraft`, `sunrise`, `terraria`, `rimworld`, `hytale`, `ss14`, `drg`, and the unified HoYo family module `hoyo`; typical BepInEx/Thunderstore games are data packs in `rook-modules`' `recipes` module); [`rook-modules`](https://github.com/rookstudio/rook-modules) (account providers `accounts.microsoft`/`accounts.elyby`, `steam`, library recipes, `netplay`, `discord`, other non-game modules). Its `dev` extension is developer-only and never in this index (`registries/dev/source.json` is `enabled: false`, `channel: "developer"`, `developerOnly: true`, skipped by builder). Build an explicit dev feed outside `registries/` with `../rook-modules/scripts/build-dev-registry.sh --out /tmp/rook-dev-registry` and use `--registry .../index.json` or `RL_REGISTRY=...`.

## Layout

```text
index.json / index.schema.json         generated root index (registry branch, never main)
revocations.json                       tracked signed withdrawal snapshot
feeds/recipes.json                     recipe-pack pin: modules release tag, asset, SHA-256
keys/official-registry-public.pem      registry signing public half
keys/official-revocation-public.pem    revocation signing public half
keys/official-module-public.pem        module publisher anchor (manifests + pack feed)
keys/README.md                         fingerprints and rotation rules
relays/source.json, relays/revoked.json tracked relay directory / revocation sources (empty by default)
registries/<publisher>/source.json     publisher metadata and optional URL override
registries/<publisher>/modules/*.json  module offers
registries/<publisher>/packages/*.tar.gz  staged archives (gitignored)
registries/<publisher>/registry.json   generated signed child registry (gitignored)
scripts/                               build-registry*.py, build-relay-*.py, release-registry.sh,
                                       check-registry-versions.py, sign-registry-set.sh, stage-packages.sh,
                                       verify-pack-feed.py, verify-packages.sh, gate.sh, check-quality.py,
                                       check-release-readiness.sh, test-release-registry.sh
registry.schema.json                   child registry schema
docs/registry.md                       canonical signing format
docs/QUALITY.md                        quality-audit scope and release invocation
```

`registries/<publisher>/modules/*.json` is the central staging copy used to build the official release index. The publisher owns its generated child `registry.json`; keep staged entries and child output sync when a package changes. Package URLs stay relative in the source tree; builder fills `package.sha256` from the staged archive; a release rewrites the URL to an immutable release asset. The root index records child document URL and whole-document SHA-256, so a signed index pins exactly which registry a user reads.

## Build and publish

```bash
./scripts/stage-packages.sh ../rook-games/games/minecraft/artifacts/modules
./scripts/stage-packages.sh ../rook-modules/artifacts/modules
./scripts/check-release-readiness.sh
RL_BINARY=../rook/artifacts/rl-publish/rl \
  ./scripts/verify-packages.sh --trust-key keys/official-module-public.pem --require-all
./scripts/build-registry-set.py   # unsigned dev index with relative package URLs
./scripts/release-registry.sh registry-v2026-12-14.13 \
  --key /secure/registry-private.pem --pack-feed feeds/recipes.json
```

`--pack-feed` pins an immutable `rook-modules` release asset and SHA-256. Release fetches the public `https://github.com/rookstudio/rook-modules/releases/download/<tag>/<asset>` URL with `curl` (no cross-repo token), checks digest, extracts to scratch, runs `scripts/verify-pack-feed.py` against module public key, copies only `recipe-packs/` to the branch. `--pack-feed-dir <feed>` imports an extracted feed offline. Tagged release refuses all-zero digest; publish `feed-v*`/`modules-v*` release first, commit digest in `feeds/recipes.json`, then push `registry-v*` tag. See [`docs/registry.md`](docs/registry.md#recipe-pack-feed).

Unsigned dev release omits `--key` (permissive trust only, not official). Official public half is embedded in `rl`, so clients need no env key. `index.json`, `relays.json`, `relay-revocations.json`, `registries/*/registry.json` are generated on `registry` branch by `release-registry.sh`, never committed to `main`. `revocations.json` is the one tracked signed snapshot (clients need a verified withdrawal even before first fetch; release replaces it deliberately). `main` carries sources + snapshot; CI runs `scripts/gate.sh` (validates sources/entries/relay sources, builds child registries/relay docs unsigned in temp when packages staged, native package gate when `RL_BINARY` set, feed pin schema, hermetic release harness). `scripts/check-release-readiness.sh` adds the metadata audit in [`docs/QUALITY.md`](docs/QUALITY.md). Release path is stricter: requires `RL_BINARY`, runs `verify-packages.sh --require-all` with `keys/official-module-public.pem`, refuses unsigned packages before tag/release/branch. Harness signs throwaway fixture with generated registry/revocation/module keys, builds one-pack feed + pinned archive, pushes to local bare remote; no network, production key, real release or tracked-file rewrite.

## Launcher usage and entry rules

```bash
rl module registry list
rl module registry install <game>
rl module registry install <game> --with accounts.elyby
rl module registry list --registry ./index.json
```

`RL_REGISTRY` or configured default points at root index. `--refresh` bypasses five-minute per-document cache; failed fetch falls back to last verified copy within configured offline grace. Canonical host is raw.githubusercontent.com, fallback jsDelivr mirror of same branch; both static. Broken child reported/skipped; remaining catalog usable.

- Child entries `kind` `game` or `extension` (Discover groups games first). `optional: true` never pulled implicitly (select with `--with` or own entry); `default: true` is presentation metadata only.
- `dependencies` are required version ranges; launcher resolves highest published version in each range and validates whole set through normal loader.
- `package.url` absolute (release asset) or relative (static package beside child). `package.sha256` always verified, then normal manifest signing/staging gate. Root child `sha256` verified before child signature, so signed child pinned by digest cannot be swapped by compromised static host; child without digest relies on signature alone (external child may omit during bring-up; release registries should pin).
- `triggers` optional advisory discovery metadata: unique ordinally sorted tokens from closed set (`app-installed:steam`, `app-installed:discord`, `app-installed:epic`), ≤8 per offer; host detector may suggest but never authorizes execution.

## Moving a registry, account providers, signing

Moving a publisher to another repo: keep child shape and publish at stable URL; update `registries/<publisher>/source.json` with absolute URL (or remove local dir and add root source-list entry); rebuild/sign root index—no launcher change. Third-party modules need not be in this registry: install local dir or `.zip`/`.tar.gz` with `rl module install`; community index is another signed index/child URL. External module development is experimental; an entry is not a maintenance/compatibility/support promise.

Microsoft and Ely.by are independent identity providers, not games; both ship as optional official `accounts.*` packages from `rook-modules`, neither bundled by base launcher. Community publishers may host others under their own `tier: community` registries.

Signatures are ECDSA P-256/SHA-256 over canonical text ([`docs/registry.md`](docs/registry.md)). Launcher embeds official registry and module public keys ([`keys/official-registry-public.pem`](keys/official-registry-public.pem), SHA-256 `a22393037c961f0c3066d21d07c73ad275f1a38e30c1a3b7bdc5b245454e7f6f`), so default installs verify the official release. Another deployment key sets `RL_REGISTRY_TRUST_KEY` and `RL_MODULE_TRUST_KEY` to matching public PEM. Unsigned documents accepted only under permissive trust (default module/registry mode); pinned refuses. Never commit private keys.

## License

[Apache-2.0](LICENSE) for tooling and schemas, CC0-1.0 for Rook-authored registry metadata, CC-BY-4.0 for documentation. Third-party metadata keeps source license. See [LICENSING.md](LICENSING.md).
