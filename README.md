# ReLauncherEx Registry

The official discovery registry for ReLauncher game modules. The launcher ships without games;
this repository describes which official games and optional modules exist, where their packages
live, and which dependencies they need.

The registry is metadata only. It is deliberately separate from the launcher and from every game:
a game can move to its own repository, publish a signed package, and update one entry here without
touching the launcher or another game.

## Layout

```text
modules/                 one source entry per offered module
packages/                staged release archives (gitignored)
registry.json            generated signed document (release artifact)
scripts/build-registry.py
scripts/sign-registry.sh
scripts/stage-packages.sh
registry.schema.json
```

`modules/*.json` is the source of truth. Each entry's `package.url` is relative to the registry
document; `build-registry.py` fills `package.sha256` from the staged archive. A release publishes
`registry.json` and `packages/` together, for example from GitHub Pages or a static object store.

## Build a registry

```bash
# Stage the archives built by the launcher gate.
./scripts/stage-packages.sh ../launcher/artifacts/game-modules

# Generate an unsigned development registry.
./scripts/build-registry.py

# Generate and sign a release registry. The private key never enters this repository.
./scripts/sign-registry.sh /secure/registry-private.pem
```

The launcher reads the document with:

```bash
RL_REGISTRY=https://example.invalid/registry.json rl module registry list
rl module registry install minecraft --registry https://example.invalid/registry.json
```

`RL_REGISTRY` may also be a local file. `--refresh` bypasses the five-minute cache; a failed fetch
falls back to the last verified cache while it is inside the configured offline grace.

## Entry rules

- `kind` is `game` or `extension`; the launcher's discover surface groups games first.
- `optional: true` means the module is never pulled in implicitly. It can be selected with
  `--with` or installed as its own entry. This is how a user who only needs Valheim avoids
  Minecraft, and how a licensed user skips a provider they do not use.
- `default: true` is presentation metadata for an "install recommended" action; it does not make an
  optional module mandatory.
- `dependencies` are required version ranges. The launcher resolves the highest published version
  in each range and validates the whole set through the normal module loader.
- `package.url` may be absolute (a release asset in a game's own repository) or relative (a static
  package beside this registry).
- Every archive is verified against `package.sha256` before extraction. The module manifest is then
  checked by the launcher's existing signing/staging gate.

## Adding a game in its own repository

1. Build and sign the module archive in the game repository.
2. Publish it at a stable URL.
3. Add `modules/<id>.json` here with that URL, its version, display metadata and optional/default
   policy.
4. Run `scripts/build-registry.py` against a staged copy, sign the result, and publish it.
5. The launcher discovers the offer without a code change.

Third-party modules do not need to be in this registry. Users can install a local directory or
`.zip`/`.tar.gz` package with `rl module install`, and the same trust policy applies.

## Signing

The registry signature uses ECDSA P-256/SHA-256 over the canonical text described in
[`docs/registry.md`](docs/registry.md). The launcher uses the same pinned public key as module
manifests (`RL_MODULE_TRUST_KEY`) unless a deployment supplies a dedicated registry key. An unsigned
registry is accepted only under permissive trust for development.

Do not commit private keys. A checked-in private key compromises every future official release.
