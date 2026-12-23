# Registry quality checks

`scripts/gate.sh` proves the tree builds canonical documents and passes the release harness. `scripts/check-quality.py` is a separate no-network audit of tracked metadata that the build would accept or defer. Neither signs/publishes/needs a private key.

## What the audit checks

Reads `registries/*/source.json`, `registries/*/modules/*.json`, `feeds/recipes.json` and `revocations.json` when present.

- **Publisher sources:** safe `id` matching directory; bounded `displayName`/`publisher`; `tier` `official` or `community`; boolean `enabled`/`external`; `developerOnly` boolean when present; `channel` `"developer"` when present; `developerOnly: true` and `channel: "developer"` paired and both require `enabled: false`; external registry has absolute `http`/`https` URL and local one does not; lower-case tag grammar without duplicates; sane `homepage`/`registryName`.
- **Module entries:** unique `id@version` per registry; id inside registry namespace; semver version; `kind` `game`/`extension`/`assets`; bounded `displayName`/`summary`; package object only `url`/`sha256`; relative package URL `<id>-<version>.tar.gz` inside registry; `sha256` 64 hex when declared; dependencies `{id, range}` with valid ids/identifiers; `minHostApi` integer 1..5; platforms in launcher vocabulary without duplicates; `triggers` closed lower-case vocabulary ≤8 unique tokens in canonical ordinal order; boolean `optional`/`default`; `license` present; `http`/`https` `homepage`/`source`; tag grammar.
- **Staged packages:** when `package.sha256` declared and archive exists under `packages/`, SHA-256 must match; missing `packages/` not error; declared digest without staged archive warns.
- **Recipe-pack feed:** `feeds/recipes.json` exactly pin fields, `modules-v*`/`feed-v*` release, `recipe-packs-*.tar.gz` asset basename, lowercase digest; all-zero template warns (tagged release refuses).
- **Module revocations:** `revocations.json` kind, schema version 2, algorithm, signature presence, `revoked` array, valid `issuedAt`/`expiresAt` window; summary reports expiry and whether tracked snapshot expired. No new format.

Stable codes (e.g. `source.tier`, `module.package-digest`, `feed.sha256`); errors exit nonzero, warnings report only.

## Left to other gates

Canonical text/signatures/timestamps/child+index builds stay with `build-registry*.py`/`gate.sh`. Archive extraction, manifest ABI, provenance and publisher signatures stay with native `rl module registry check` in `verify-packages.sh` (readiness doesn't replace/weaken it). Release packaging, tag checks, branch commits and feed download/verification stay with `release-registry.sh` and `test-release-registry.sh`. Relay directory/revocation sources are covered by `gate.sh`; this audit covers module revocations snapshot only.

## Negative probe and invocation

The probe builds throwaway temp registries (mismatched digest, invalid source tier, unsorted `triggers`, enabled developer channel, unpaired developer-channel metadata) and requires each finding refused:

```bash
python3 scripts/check-quality.py --self-test   # prints "quality: self-test PASS" only when all findings appear
./scripts/check-release-readiness.sh           # gate.sh + check-quality.py + probe; prints RELEASE READINESS GREEN
python3 scripts/check-quality.py [--json]
```

Readiness resolves launcher preferring `../rook/artifacts/rl-publish/rl` then `rl` on `PATH`; `RL_BINARY` pins a build. Never signs/publishes/networks. Then follow signed steps in [`RELEASING.md`](../RELEASING.md); gate does not replace stricter `release-registry.sh` preflight (`--require-all` + official module key). Staged `packages/` is gitignored: partial machine staging fails native gate in `gate.sh` until every enabled registry has packages; fresh checkout without staged archives skips native package step and readiness is green.
