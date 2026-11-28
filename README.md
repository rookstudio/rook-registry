# Rook Registry

The official discovery source for Rook. The launcher ships without games or game-specific code;
this repository is a signed **index of independently published registries**, and each publisher
owns its own module entries and package URLs.

> **Publication status: not released.** The default URL
> `https://raw.githubusercontent.com/rookstudio/rook-registry/main/index.json` returns 404 until
> the first signed release is published. Use a local `--registry ./index.json` for development.
> No production signing key is checked in or generated here. See [`RELEASING.md`](RELEASING.md).

The index is deliberately small. A game can live in its own directory or repository and publish
its own registry; adding it here is one entry, not a launcher release. The official games share
the [`rook-games`](https://github.com/rookstudio/rook-games) workspace, one directory per game.
Community publishers use the same shape with `tier: community` and may be enabled explicitly by
the user.

Content repositories:

- [`rook-games`](https://github.com/rookstudio/rook-games) — official games, one directory each (`minecraft`, `sunrise`, `terraria`, `rimworld`, `valheim`);
- [`rook-modules`](https://github.com/rookstudio/rook-modules) — official optional account providers
  (`accounts.microsoft` and `accounts.elyby`) and other non-game modules.

Community publishers can publish their own child registries with `tier: community`; none are
bundled into this official index by default.

## Layout

```text
index.json                       generated signed root index (release artifact)
index.schema.json
registries/<publisher>/
  source.json                    publisher metadata and optional URL override
  modules/*.json                 module offers
  packages/*.tar.gz              staged archives (gitignored)
  registry.json                  generated signed child registry (gitignored)
scripts/build-registry.py        build one child registry
scripts/build-registry-set.py    build every child and the index
scripts/sign-registry-set.sh     build and sign a release
scripts/stage-packages.sh        distribute build archives into child directories
registry.schema.json             child registry schema
docs/registry.md                 canonical signing format
```

`registries/<publisher>/modules/*.json` is the central staging copy used to build the official
release index. The publisher repository owns its generated child `registry.json`; keep the staged
entries and that child output in sync when a package changes. Each package URL is relative to the
child `registry.json`; the builder fills `package.sha256` from the staged archive. The root index
records the child document URL and its whole-document SHA-256, so a signed index pins exactly which
registry a user will read.

## Build

```bash
# Put game archives built by the game repositories into the matching publisher directories.
./scripts/stage-packages.sh ../rook-games/games/minecraft/artifacts/modules

# Unsigned development index.
./scripts/build-registry-set.py

# Signed release index and every child registry. The key never enters this repository.
./scripts/sign-registry-set.sh /secure/registry-private.pem
```

A release publishes `index.json`, every `registries/<publisher>/registry.json`, and the package
directories together, for example from GitHub Pages or a static object store.

## Launcher usage

```bash
# A local index or one child registry both work through the same option.
rl module registry list --registry ./index.json
rl module registry install <game> --registry ./index.json
rl module registry install <game> --with accounts.elyby --registry ./index.json
```

After the first signed release, `RL_REGISTRY` or the configured default points at the published root
index. `--refresh` bypasses the five-minute per-document cache; a failed fetch falls back to the
last verified copy while it is inside the configured offline grace. A broken child registry is
reported and skipped; the remaining catalog stays usable.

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
- Every archive is verified against `package.sha256`, then the module manifest goes through the
  normal signing/staging gate.
- The root index's child `sha256` is verified before the child signature, so a compromised static
  host cannot swap a registry document without detection. An external child can omit the digest
  while it is being brought up, but release registries should pin it.

## Moving a registry to another repository

1. Keep the same child registry shape and publish it at a stable URL.
2. Update `registries/<publisher>/source.json` with the absolute URL, or remove the local directory
   and add the entry to the root index source list.
3. Rebuild and sign the root index. The launcher needs no code change.

Third-party modules do not need to be in this registry. Users can install a local directory or
`.zip`/`.tar.gz` package with `rl module install`; a community index is just another signed index or
child registry URL.

## Account providers

Microsoft and Ely.by are independent identity providers, not games. Both ship as optional official
`accounts.*` packages from `rook-modules`; the base launcher bundles neither. A user who wants one
installs it from the account-provider child registry. Community publishers remain free to host
other providers under their own `tier: community` registries.

## Signing

The index and each child registry use ECDSA P-256/SHA-256 over the canonical text described in
[`docs/registry.md`](docs/registry.md). The launcher uses the same pinned public key as module
manifests (`RL_MODULE_TRUST_KEY`) unless a deployment supplies a dedicated registry key. An unsigned
document is accepted only under permissive trust for development.

Do not commit private keys. A checked-in private key compromises every future official release.
