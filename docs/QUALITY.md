# Registry quality checks

`scripts/gate.sh` proves the tree still builds canonical documents and passes the release harness.
`scripts/check-quality.py` is a separate, no-network audit of the tracked metadata that the build
would accept or defer. Neither script signs anything, publishes anything or needs a private key.

## What the quality audit checks

The audit reads `registries/*/source.json`, `registries/*/modules/*.json`, `feeds/recipes.json` and
`revocations.json` when present.

- **Publisher sources**: `id` is a safe registry id and matches its directory, `displayName` and
  `publisher` are bounded text, `tier` is `official` or `community`, `enabled`/`external` are
  booleans, `developerOnly` is a boolean when present, `channel` is `"developer"` when present,
  `developerOnly: true` and `channel: "developer"` must be paired and also set `enabled: false`,
  an external registry carries an absolute `http`/`https` URL while a local one does not, tags
  follow the lower-case grammar without duplicates, and `homepage`/`registryName` are sane.
- **Module entries**: unique `id@version` per registry, the id stays inside its registry namespace,
  `version` is semver, `kind` is one of `game`/`extension`/`assets`, `displayName`/`summary` are
  bounded text, the package object carries only `url`/`sha256`, a relative package URL is
  `<id>-<version>.tar.gz` and stays inside the registry, `sha256` is 64 hex characters when
  declared, dependencies are `{id, range}` pairs with valid ids and identifiers, `minHostApi` is an
  integer from 1 to 3, platforms use the launcher vocabulary without duplicates, `triggers` use
  the closed lower-case vocabulary with at most eight unique tokens in canonical ordinal order,
  `optional`/`default` are booleans, `license` is present, `homepage`/`source` are `http`/`https`,
  and tags follow the grammar.
- **Staged packages**: when an entry declares `package.sha256` and the referenced archive exists
  under the registry's `packages/`, the archive's SHA-256 must match. A missing `packages/`
  directory is not an error; a declared digest without a staged archive is a warning.
- **Recipe-pack feed**: `feeds/recipes.json` carries exactly the pin fields, a `modules-v*`/
  `feed-v*` release, a `recipe-packs-*.tar.gz` asset basename and a lowercase digest. The all-zero
  template digest is reported as a warning because a tagged release refuses it.
- **Module revocations**: `revocations.json` is parsed for kind, schema version 2, algorithm,
  signature presence, the `revoked` array and a valid `issuedAt`/`expiresAt` window. The summary
  reports the expiry date and whether the tracked snapshot has expired. No new revocation format
  is introduced.

Findings are labelled with a stable code such as `source.tier`, `module.package-digest` or
`feed.sha256`. Errors exit non-zero; warnings are reported but do not fail the run.

## Deliberately left to the other gates

- Canonical text, signatures, timestamps and child/index builds stay with `scripts/build-registry*.py`
  and `scripts/gate.sh`.
- Archive extraction, manifest ABI, provenance and publisher signatures stay with the native
  `rl module registry check` path in `scripts/verify-packages.sh`. The readiness script does not
  replace or weaken it.
- Release packaging, tag checks, branch commits and feed download/verification stay with
  `scripts/release-registry.sh` and the harness in `scripts/test-release-registry.sh`.
- Relay directory and relay revocation sources are covered by `scripts/gate.sh`; this audit covers
  the module revocations snapshot only.

## Negative probe

The audit ships its own probe. It builds throwaway registries in a temporary directory: one with a
mismatched declared package digest, one with an invalid source tier, one with unsorted `triggers`,
one with an enabled developer channel and one with unpaired developer-channel metadata, and
requires each finding to be refused:

```bash
python3 scripts/check-quality.py --self-test
```

It prints `quality: self-test PASS` and exits 0 only when every named finding appears. The
readiness script runs this probe on every invocation.

## Invocation

Run the complete offline readiness check before starting a release:

```bash
./scripts/check-release-readiness.sh
```

It runs `scripts/gate.sh`, `scripts/check-quality.py` and the negative probe, and prints
`RELEASE READINESS GREEN` only when all three pass. The script resolves a launcher for the native
package gate, preferring `../rook/artifacts/rl-publish/rl` and then `rl` on `PATH`; export
`RL_BINARY` to pin a specific build. It never signs, publishes or uses the network.

The audit can also be run on its own:

```bash
python3 scripts/check-quality.py
python3 scripts/check-quality.py --json
```

Then follow the signed release steps in [`RELEASING.md`](../RELEASING.md). The gate does not replace
the stricter `release-registry.sh` preflight, which requires the official module key and
`--require-all`.

Staged `packages/` directories are ignored by git. On a developer machine where only some
registries have staged archives, the native package gate inside `gate.sh` fails until every enabled
registry has packages, because it runs with `--require-all`. That is the existing gate behavior, not
the quality audit; a fresh checkout without staged archives skips the native package step and the
readiness check is green.
