Status: current · Owner: rook-registry · Read next: [registry format](docs/registry.md)

# Rook Registry

Official discovery source for Rook: a signed **index of independently published registries**; each publisher owns its module entries and package URLs. The launcher ships without games/game-specific code.

> **Project status: active development.** Early-stage; module host contract stabilizing. An entry is a distribution record, not a compatibility/support guarantee. Read [`rook/STATUS.md`](https://github.com/rookstudio/rook/blob/main/STATUS.md) and the [support matrix](https://github.com/rookstudio/rook/blob/main/docs/support-matrix.md) before treating an entry as supported.

> **Publication status: released signed.** Default index: `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/index.json`, with jsDelivr mirror. Both are static files, so discovery spends no GitHub API quota. Index, child registries and official packages use the registry key in [`keys/official-registry-public.pem`](keys/official-registry-public.pem); module manifests use the separate module anchor; optional recipe-pack feed uses that module key under `recipe-packs/` on the same branch. Private keys stay outside this repository. See [`RELEASING.md`](RELEASING.md).

The index is deliberately small: adding an independently hosted registry does not require a launcher release. Official games share [`rook-games`](https://github.com/rookstudio/rook-games), one directory per game or shared descriptor-driven family. Independent authors can [submit a community listing](docs/registry.md#community-submissions) under their own name, run a separate feed or distribute directly.

Content repositories: [`rook-games`](https://github.com/rookstudio/rook-games) (compiled games `minecraft`, `sunrise`, `terraria`, `rimworld`, `hytale`, `ss14`, `drg`, and the unified HoYo family module `hoyo`; typical BepInEx/Thunderstore games are data packs in `rook-modules`' `recipes` module); [`rook-modules`](https://github.com/rookstudio/rook-modules) (account providers `accounts.microsoft`/`accounts.elyby`, `steam`, library recipes, `netplay`, `discord`, other non-game modules). Its `dev` extension is developer-only and never in this index (`registries/dev/source.json` is `enabled: false`, `channel: "developer"`, `developerOnly: true`, skipped by builder). Build an explicit dev feed outside `registries/` with `../rook-modules/scripts/build-dev-registry.sh --out /tmp/rook-dev-registry` and use `--registry .../index.json` or `RL_REGISTRY=...`.

## Web Workshop

Browse projects, creators and publishers without a launcher or account. Build the static site
from this checkout with Python 3.10+ and OpenSSL; packages and private keys are not needed:

```bash
site=$(mktemp -d)
python3 scripts/workshop_site.py --out "$site"
python3 -m http.server 8080 --bind 127.0.0.1 --directory "$site"
```

Open `http://127.0.0.1:8080/`. Only serve the output directory. For a public build pass
`--origin https://your-host.example/workshop/` to include canonical URLs. With GitHub Pages
configured for Actions, dispatch **Web Workshop** on `main` for an independent website deployment.
The site describes source listings, not release availability or permissions. Search the module ID
in the launcher's Workshop and review its installation plan there. See [creator support](docs/registry.md#direct-support).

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
registries/<publisher>/reviewed.json   exact signed external child bytes for community review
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

Official releases build from `registries/<publisher>/modules/*.json`. Package URLs stay relative in the source tree; the builder fills `package.sha256` from the staged archive and release rewrites the URL to an immutable release asset. External community listings use `source.json` and `reviewed.json` instead of local modules or packages. The signed index pins the hosted child URL and whole-document SHA-256 in both cases.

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

Unsigned dev release omits `--key` (permissive trust only, not official). `index.json`, `relays.json`, `relay-revocations.json` and `registries/*/registry.json` are generated on the `registry` branch, never committed to `main`. Keep the signed `revocations.json` withdrawal snapshot and approved community `reviewed.json` files on `main`. CI runs `scripts/gate.sh` with a hermetic release harness; `scripts/check-release-readiness.sh` adds the [metadata audit](docs/QUALITY.md). Official package release requires `RL_BINARY` and `verify-packages.sh --require-all` with `keys/official-module-public.pem`. The [community check](scripts/check-community-submission.py) verifies a signed listing offline, not the package or its execution rights.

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
- `package.url` absolute (release asset) or relative (static package beside child). `package.sha256` always verified, then normal manifest signing/staging gate. The signed root index pins the entire child by `sha256`; external publishers must supply that digest too.
- Optional [`project`](docs/registry.md#project-profiles) identifies the project behind one or more offers. Keep it aligned with the local package’s `project.json`. **Deploy updated clients before publishing profiles on a shared channel**: older schema 3 clients reject the whole child on unknown fields.
- `triggers` optional advisory discovery metadata: unique ordinally sorted tokens from closed set (`app-installed:steam`, `app-installed:discord`, `app-installed:epic`), ≤8 per offer; host detector may suggest but never authorizes execution.

## Moving a registry, account providers, signing

Moving an external registry or updating its offers requires [reviewing the new route and exact child bytes](docs/registry.md#community-submissions). No launcher change is needed. Third-party modules need not be listed: install a local directory or `.zip`/`.tar.gz` with `rl module install`, or choose another signed index. An entry is not a maintenance, compatibility or support promise.

Microsoft and Ely.by are independent identity providers, not games; both ship as optional official `accounts.*` packages from `rook-modules`, neither bundled by base launcher. Community publishers may host others under their own `tier: community` registries.

Signatures are ECDSA P-256/SHA-256 over canonical text ([`docs/registry.md`](docs/registry.md)). Launcher embeds official registry and module public keys ([`keys/official-registry-public.pem`](keys/official-registry-public.pem), SHA-256 `a22393037c961f0c3066d21d07c73ad275f1a38e30c1a3b7bdc5b245454e7f6f`), so default installs verify the official release. Another deployment key sets `RL_REGISTRY_TRUST_KEY` and `RL_MODULE_TRUST_KEY` to matching public PEM. Unsigned documents accepted only under permissive trust (default module/registry mode); pinned refuses. Never commit private keys.

## License

[Apache-2.0](LICENSE) for tooling and schemas, CC0-1.0 for Rook-authored registry metadata, CC-BY-4.0 for documentation. Third-party metadata keeps source license. See [LICENSING.md](LICENSING.md).
