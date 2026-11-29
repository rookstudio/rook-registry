# Registry documents and signatures

The launcher reads a signed root **index** of kind `re.module-registry-index`, schema 1. The index
contains no module metadata and no package bytes. It routes discovery to one or more independently
published child registries of kind `re.module-registry`, schema 1.

## Root index canonical text

The signature covers UTF-8 bytes with `\n` line endings:

```text
re.module-registry-index
1
<name>
<issuedAt>
<expiresAt>
<id>\t<displayName>\t<url>\t<publisher>\t<tier>\t<sha256>\t<tags>\t<homepage>
...
```

Registries are ordered by `id`; tags are ordered ordinally. Missing nullable fields are empty.
Text fields must not contain tabs or newlines. Timestamps use the invariant `O` form
`YYYY-MM-DDTHH:MM:SS.fffffff+00:00` in UTC. `url` is absolute or relative to the index document.

`scripts/build-registry-set.py` writes this text and signs it with OpenSSL. The child registry URL
and its whole-document SHA-256 are signed together, so a static host cannot swap a registry for a
different one.

## Child registry canonical text

The signature covers UTF-8 bytes with `\n` line endings:

```text
re.module-registry
1
<name>
<issuedAt>
<expiresAt>
<id>\t<version>\t<kind>\t<displayName>\t<summary>\t<package.url>\t<package.sha256>\t<optional>\t<default>\t<group>\t<minHostApi>\t<dep-id=range,...>\t<tags>\t<homepage>\t<source>\t<license>
...
```

Entries are ordered by `id`, then `version`. Dependencies are ordered by id, then range; tags are
ordered ordinally. Booleans are lowercase `true`/`false`; missing nullable fields are empty.
`package.url` is absolute or relative to the child registry document.

## Loading and selection

1. The launcher reads the index and verifies its signature and freshness.
2. Each enabled child document is downloaded, checked against the index `sha256`, then verified as a
   signed registry.
3. A broken child is reported and skipped; remaining sources stay usable.
4. Entries from all children form one catalog. Duplicate id/version offers must carry the same
   archive digest; a conflict is refused.
5. Installing an entry resolves its required dependency ranges across the catalog.
6. Optional entries are never selected implicitly. `--with id[,id]` selects them explicitly.
7. The package is downloaded, checked against `package.sha256`, extracted, checked for a matching
   manifest id/version, then staged through the same loader and trust gate as a local install.
8. A bundled module cannot be shadowed. A registry install skips it and reports why.

The highest published version satisfying a range wins. `default` and `group` are presentation
metadata; they do not change resolution.

## Published location

The official index is published to the generated `registry` branch and served from
`https://raw.githubusercontent.com/rookstudio/rook-registry/registry/index.json`. The launcher
tries `https://cdn.jsdelivr.net/gh/rookstudio/rook-registry@registry/index.json` when that host
fails. Both are static files; no launcher request uses the GitHub REST API, so discovery does not
consume API quota. Child document URLs are relative to the index, and official package URLs point
at immutable assets under `releases/download/<tag>/`.

## Trust

The index and child registries use the same ECDSA P-256/SHA-256 key as module manifests. The
launcher embeds the official public key
([`keys/official-registry-public.pem`](../keys/official-registry-public.pem), SHA-256
`f2c4b8bea365d725fddfa185b2466dc55281ebb6a34c23ceefbcb6b819f30f4e`), so a default installation
verifies the official release. `RL_REGISTRY_TRUST_KEY` or a deployment trust-key file replaces the
anchor for another publisher. Under pinned trust every document must be signed and fresh; under
permissive trust an unsigned document is accepted with a warning for development. Community
sources can be added through another index; they are not implicitly trusted.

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
