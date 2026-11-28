# Registry document and signature

The launcher reads one signed JSON document of kind `re.module-registry`, schema 1. It is not a
package index and contains no package bytes: each entry carries a URL and the SHA-256 of the whole
archive.

## Canonical text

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
ordered ordinally. Booleans are lowercase `true`/`false`; missing nullable fields are empty. Text
fields must not contain tabs or newlines. Timestamps use the invariant `O` form
`YYYY-MM-DDTHH:MM:SS.fffffff+00:00` in UTC.

`build-registry.py` implements this text and signs it with `openssl dgst -sha256 -sign`. The
launcher accepts the DER signature openssl emits and IEEE P1363 signatures.

## Selection

- Installing an entry always resolves its required dependency ranges.
- Optional entries are never selected implicitly. `--with id[,id]` selects them explicitly.
- `default` and `group` are presentation metadata; they do not change dependency resolution.
- The highest published version satisfying a range wins.
- A package is downloaded, checked against `package.sha256`, extracted, checked for a matching
  manifest id/version, and then staged through the same loader and trust gate as a local install.
- A bundled module cannot be shadowed. A registry install skips it and reports why.

## Trust

The document can be signed with the same ECDSA P-256 key as module manifests
(`RL_MODULE_TRUST_KEY`). Under pinned trust the registry must be signed and fresh. Under permissive
trust an unsigned registry is accepted with a warning for development. The package archive digest
covers every private dependency, closing the per-file gap of the older local index.

The launcher caches the last verified document under its cache directory for five minutes. On a
network failure it uses the cached document while it remains inside `RL_MODULE_REVOCATION_GRACE_DAYS`
(30 days by default); pass `--refresh` to bypass a fresh cache.

## Future per-game repositories

Each game repository owns its module source, tests and release archive. It publishes:

- `<game>-<version>.tar.gz`;
- a release note containing the archive SHA-256;
- optionally its own `modules/<id>.json` fragment.

This registry repository only aggregates the fragments, hashes the staged archives, signs the
document and publishes `registry.json` plus `packages/`. A game moving repositories changes its
`package.url` and `source`; no launcher code changes.
