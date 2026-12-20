# Registry documents and signatures

The launcher reads a signed root **index** of kind `re.module-registry-index`, schema 2. The index
contains no module metadata and no package bytes. It routes discovery to one or more independently
published child registries of kind `re.module-registry`, schema 3.

## Root index canonical text

The signature covers UTF-8 bytes with `\n` line endings:

```text
re.module-registry-index
2
<name>
<issuedAt>
<expiresAt>
<id>\t<displayName>\t<url>\t<publisher>\t<tier>\t<sha256>\t<tags>\t<homepage>
...
```

Registries are ordered by `id`; tags are ordered ordinally. Missing nullable fields are empty.
Text fields must not contain tabs or newlines. Timestamps use the invariant `O` form
`YYYY-MM-DDTHH:MM:SS.fffffff+00:00` in UTC. `url` is absolute or relative to the index document.

`scripts/build-registry-set.py` writes this text and signs it with OpenSSL. When the index records a
child digest, the child URL and its whole-document SHA-256 are signed together, so a compromised
static host cannot swap that child for a different one. A child without a recorded digest relies
on its own signature.

## Child registry canonical text

The signature covers UTF-8 bytes with `\n` line endings:

```text
re.module-registry
3
<name>
<issuedAt>
<expiresAt>
<id>\t<version>\t<kind>\t<displayName>\t<summary>\t<package.url>\t<package.sha256>\t<optional>\t<default>\t<group>\t<minHostApi>\t<dep-id=range,...>\t<tags>\t<homepage>\t<source>\t<license>\t<platforms>\t<triggers>
...
```

Entries are ordered by `id`, then `version`. Dependencies are ordered by id, then range; tags,
platforms and triggers are ordered ordinally. Booleans are lowercase `true`/`false`; missing
nullable fields are empty. `package.url` is absolute or relative to the child registry document.
Schema 3 appends the sorted comma-separated `<platforms>` and `<triggers>` fields; an empty
platform field means every platform and an empty triggers field means no discovery trigger. The
host accepts exactly schema 3 and refuses schema 1 or schema 2 documents without a migration shim.

`triggers` is an optional, bounded, closed-vocabulary array of lower-case `namespace:name` tokens
(`app-installed:discord`, `app-installed:epic`, `app-installed:steam`), at most eight unique tokens
of at most 64 characters each and ordered ordinally. A trigger is advisory discovery metadata: the
host may suggest an offer when its local detector observes the matching application, but registry
triggers never supply paths, commands or scripts and never authorize installation or execution.

`kind` is `game`, `extension` or `assets`. An `assets` offer is a data-only theme or locale archive:
it has no module assembly or `module.json`. The launcher still verifies the registry signature and
`package.sha256`, then routes the archive to the asset installer. Asset entries may not declare
dependencies and are never mixed with executable modules in one install resolution.

## Developer-only sources

A `source.json` may mark a developer-only publisher with `channel: "developer"` and
`developerOnly: true`, and must then also set `enabled: false`. These are source-only builder
metadata, ignored by the signed root index and child registry schemas. `gate.sh`,
`verify-packages.sh` and `check-quality.py` reject a source where those two fields are unpaired or
where a developer-channel source is not disabled. The builder skips disabled sources, so
`registries/dev` produces no child `registry.json` and no root index entry; the normal catalog,
release bundle and official-addons allowlist never see `dev`. The gate, package verification,
normal packaging and registry signing scripts skip disabled developer sources by default, while
an explicit module or registry id still selects one for local authoring.

Developers who need `dev` use a separate feed under their own path:
`../rook-modules/scripts/build-dev-registry.sh --out DIR` requires an explicit output directory
outside both source checkouts and never an ancestor of the workspace, `$HOME` or `$TMPDIR`; it
packs the module (or accepts `--package FILE`) and emits only a standalone root index, child
registry and package, and `--force` may replace only a recognizable prior developer feed. Point
the launcher at it explicitly with `--registry DIR/index.json` or `RL_REGISTRY=DIR/index.json`;
the default index never points at it.
`../rook-modules/scripts/test-dev-registry.sh` proves the normal root index excludes `dev`, the
explicit feed contains it, and normal packaging/signing selections skip it.

## Loading and selection

1. The launcher reads the index and verifies its signature and freshness.
2. Each enabled child document is downloaded, checked against the index `sha256` when the index
   records one, then verified as a signed registry.
3. A broken child is reported and skipped; remaining sources stay usable.
4. Entries from all children form one catalog. Duplicate id/version offers must carry the same
   archive digest; a conflict is refused.
5. Installing an entry resolves its required dependency ranges across the catalog.
6. Optional entries are never selected implicitly. `--with id[,id]` selects them explicitly.
7. An offer whose `platforms` list does not include the current host is hidden from discovery and
   refused before a package is downloaded. A missing or empty list is universal.
8. The package is downloaded, checked against `package.sha256`, extracted, checked for a matching
   manifest id/version, then staged through the same loader and trust gate as a local install.
9. A bundled module cannot be shadowed. A registry install skips it and reports why.

The highest published version satisfying a range wins. `default` and `group` are presentation
metadata; they do not change resolution.

## Published location

The official index is published to the generated `registry` branch and served from
`https://raw.githubusercontent.com/rookstudio/rook-registry/registry/index.json`. The launcher
tries `https://cdn.jsdelivr.net/gh/rookstudio/rook-registry@registry/index.json` when that host
fails. Both are static files; no launcher request uses the GitHub REST API, so discovery does not
consume API quota. Child document URLs are relative to the index, and official package URLs point
at immutable assets under `releases/download/<tag>/`.

Neither `index.json`, `relays.json`, `relay-revocations.json`, `recipe-packs/` nor
`registries/*/registry.json` is committed to `main`: they
are generated by `scripts/release-registry.sh` on the `registry` branch. `main` holds sources only,
and CI runs `scripts/gate.sh`, which validates every `source.json` and module entry, runs the
native `rl module registry check` package gate when staged archives and `RL_BINARY` are present,
builds each child registry unsigned in a temporary directory when its packages are staged, builds
the relay
directory and relay revocation feed unsigned from `relays/source.json` and `relays/revoked.json`,
and runs the hermetic release harness. The harness signs only a throwaway fixture with generated
keys and pushes it to a local bare remote; the gate uses no production key, publishes no real
release, touches no network, and never rewrites tracked files. `scripts/check-quality.py` adds an
offline audit of source metadata, module entries, the feed pin and the tracked revocation snapshot;
see [`QUALITY.md`](QUALITY.md) for its scope and the readiness invocation.

## Recipe-pack feed

The optional recipe-pack feed is signed pack data, not a new package kind or registry entry. The
registry branch publishes it under `recipe-packs/`:

- `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/recipe-packs/index.json`
- `https://cdn.jsdelivr.net/gh/rookstudio/rook-registry@registry/recipe-packs/index.json`

The directory is flat and carries exactly three kinds of file:

```text
recipe-packs/index.json      ordered {"schema": 1, "packs": [...]} feed index
recipe-packs/index.sig       base64 DER ECDSA P-256/SHA-256 signature over the exact index bytes
recipe-packs/<pack>.json     one pack document per index entry
```

Every index entry names `id`, `version`, `sha256` (64 lowercase hex) and `file`, where `file` is a
safe basename equal to `<id>.json`. The signature is produced with the module publisher key and
verified with [`keys/official-module-public.pem`](../keys/official-module-public.pem), the same
anchor that verifies module manifests; the feed adds no secret. A launcher verifies `index.sig`
over the exact `index.json` bytes, then every pack digest, then the pack document's id and version.
Symlinks, unlisted or missing files, uppercase digests, duplicate ids, unsafe names and a
non-verifying signature are refused.

The published feed is installable directly from the registry branch:

```bash
rl module audit
rl feed install --from https://raw.githubusercontent.com/rookstudio/rook-registry/registry/recipe-packs --yes
```

The audit bootstraps the signed revocation cache that pack admission requires on a fresh profile;
the feed command itself performs no other network request before verifying the feed.

The registry records which immutable modules or feed release asset it publishes in a pin on `main`,
`feeds/recipes.json`:

```json
{
  "schemaVersion": 1,
  "id": "recipes",
  "release": "feed-v2026-12-14.6",
  "asset": "recipe-packs-feed-v2026-12-14.6.tar.gz",
  "sha256": "fab4152217e8091375e06f793c42ea742d715e4f0faed383e5c322502cfaa262"
}
```

`release` is the `rook-modules` tag, `asset` is its `recipe-packs-*.tar.gz` asset, and `sha256` is
the archive digest published beside the asset as `recipe-packs-<tag>.tar.gz.sha256`. A `feed-v*`
release carries only the feed; a `modules-v*` release can carry the feed beside the module archives.
An all-zero pin is refused by a tagged release; the current commit pins the real feed. Update order
is: publish the feed (or modules) release, commit the real pin, then push the registry tag. Before
creating the release, the publisher also compares the built child registries with the live
`registry` branch: a module may move to a newer version, but a downgrade or a changed package digest
under the same version is refused. The release fetches the public
`https://github.com/rookstudio/rook-modules/releases/download/<tag>/<asset>` URL with `curl` (the
registry workflow token needs no access to `rook-modules`), checks the archive digest, rejects
unsafe archive members, extracts to a scratch directory, runs
`scripts/verify-pack-feed.py --feed <dir> --public-key keys/official-module-public.pem`, and copies
only `recipe-packs/` to the branch. The archive is never committed or published by this repository,
and `--pack-feed-dir <feed>` imports an already extracted feed for an offline release.

Rollback restores the previous `registry` branch commit, including its `recipe-packs/` generation.
To withdraw a pack, publish a new modules feed without it, pin the new digest, and tag a new
registry release; revocation of modules remains the separate signed `revocations.json` feed.

## Relay directory

The release also publishes a signed netplay relay directory at `relays.json`, next to `index.json`
and `revocations.json` on the `registry` branch:

- `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/relays.json`
- `https://cdn.jsdelivr.net/gh/rookstudio/rook-registry@registry/relays.json`

The directory is empty unless operators add relays. The tracked source is `relays/source.json`:

```json
{
  "ttlDays": 30,
  "relays": []
}
```

`relays` is required and carries at most 16 entries. Each entry has an absolute `http` or `https`
`url` with a host, no credentials, no whitespace or control characters, and at most 512 characters;
`region` and `contact` are optional hints of at most 64 characters without control characters.
Duplicate URLs are refused. The default publication is therefore an empty but signed document.
`ttlDays` is the default validity window; `--expires-days` overrides it for one build.

An entry looks like this:

```json
{ "url": "https://relay.example/", "region": "eu-west", "contact": "ops@example" }
```

The document has kind `rook-relay-directory`, `schemaVersion` 1, `issuedAt` and `expiresAt` in the
invariant UTC `O` form `YYYY-MM-DDTHH:MM:SS.fffffffZ` (seven fractional digits), the `relays`
array, `signatureAlgorithm` `ES256`, and a base64url `signature`. The signature covers UTF-8 bytes
with `\n` line endings:

```text
rook-relay-directory
schemaVersion=1
issuedAt=<O>
expiresAt=<O>
relay=<url>
region=<region-or-empty>
contact=<contact-or-empty>
...
```

Relays stay in source order and every field is bound; an absent region or contact is empty. The
signature is the raw 64-byte IEEE-P1363 `r||s` value encoded as base64url (not DER).
`scripts/build-relay-directory.py` validates the source, writes the document, signs it with an
ECDSA P-256/SHA-256 key, and verifies the produced signature when given `--public-key`.
`scripts/release-registry.sh` signs with the registry key by default, accepts
`--relay-key`/`--relay-public-key` overrides, verifies before publishing, copies the document to
the `registry` branch, and prints both URLs. If `relays/source.json` is absent the release skips the
relay document with a warning instead of failing.

This document is data for the launcher-side verifier in `rook-modules`
(`NetplayRelayDirectory`); publishing it does not claim a live relay.

## Relay revocations

The release also publishes a signed relay revocation feed at `relay-revocations.json`, next to
`relays.json` on the `registry` branch:

- `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/relay-revocations.json`
- `https://cdn.jsdelivr.net/gh/rookstudio/rook-registry@registry/relay-revocations.json`

The feed is empty unless operators withdraw relays. The tracked source is `relays/revoked.json`:

```json
{
  "ttlDays": 30,
  "revoked": []
}
```

`revoked` is required and carries at most 64 entries. Each entry is an absolute `http` or `https`
URL with a host, no credentials, no whitespace or control characters, and at most 512 characters.
Duplicate URLs and unknown source fields are refused. The default publication is therefore an
empty but signed document: an empty revocation set still publishes a signed feed.
`ttlDays` is the default validity window; `--expires-days` overrides it for one build.

The document has kind `rook-relay-revocations`, `schemaVersion` 1, `issuedAt` and `expiresAt` in
the invariant UTC `O` form `YYYY-MM-DDTHH:MM:SS.fffffffZ` (seven fractional digits), the `revoked`
array, `signatureAlgorithm` `ES256`, and a base64url `signature`. The signature covers UTF-8 bytes
with `\n` line endings:

```text
rook-relay-revocations
schemaVersion=1
issuedAt=<O>
expiresAt=<O>
revoked=<url>
...
```

URLs stay in source order (`revoked` in the JSON document mirrors that order) and every entry is
bound. The signature is the raw 64-byte IEEE-P1363 `r||s` value encoded as base64url (not DER).
`scripts/build-relay-revocations.py` validates the source, writes the document, signs it with an
ECDSA P-256/SHA-256 key, and verifies the produced signature when given `--public-key`.
`scripts/release-registry.sh` signs with the registry key by default, accepts
`--relay-key`/`--relay-public-key` overrides, verifies before publishing, copies the document to
the `registry` branch, and prints both URLs. If `relays/revoked.json` is absent the release skips
the feed with a warning instead of failing.

This document is data for the launcher-side verifier in `rook-modules`
(`NetplayRelayRevocations`); an empty feed revokes nothing and publishing it does not claim a live
revocation.

## Trust

The index and child registries use the dedicated registry ECDSA P-256/SHA-256 key; module
manifests use the separate module anchor. The launcher embeds both official public keys
([`keys/official-registry-public.pem`](../keys/official-registry-public.pem), SHA-256
`a22393037c961f0c3066d21d07c73ad275f1a38e30c1a3b7bdc5b245454e7f6f`), so a default installation
verifies the official release. `RL_REGISTRY_TRUST_KEY` or a deployment trust-key file replaces the
anchor for another publisher. Under pinned trust every document must be signed and fresh; under
permissive trust, the default, an unsigned document is accepted with a warning. Community sources
can be added through another index; they are not implicitly trusted.

The launcher caches each index and child document under its cache directory for five minutes. On a
network failure it uses the cached document while it remains inside
`RL_MODULE_REVOCATION_GRACE_DAYS` (30 days by default); pass `--refresh` to bypass a fresh cache.
The CDN mirror is consulted only after the canonical host fails; a cached verified copy wins over
both.

## Per-game repositories

Each game or provider repository owns its module source, tests, release archive and generated child
`registry.json`. It publishes:

- `<module>-<version>.tar.gz`;
- its own signed `registry.json` containing one or more entries;
- optionally a release note with the archive SHA-256.

The central `rook-registry` repository keeps a staging copy of each official child entry so it can
build and sign the root index without cloning every publisher. When a package changes, update both
the publisher's child output and the central staging entry. Moving a game to another host or
repository changes one URL in the central index; no launcher code changes.

## Account providers

Microsoft and Ely.by are independent identity providers, not games. Both are optional entries in
the official `accounts` child registry published by
[`rook-modules`](https://github.com/rookstudio/rook-modules). The base launcher bundles neither;
a user installs the provider they want. Community publishers can still host other providers under
their own `tier: community` registries.
