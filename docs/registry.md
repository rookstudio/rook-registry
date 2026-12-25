Status: current · Owner: rook-registry · Read next: [publisher guide](../README.md)

# Registry documents and signatures

Launcher reads a signed root **index** (`re.module-registry-index`, schema 2) containing no module metadata/package bytes; it routes discovery to independently published child registries (`re.module-registry`, schema 3).

## Canonical text

Root index signature covers UTF-8 bytes with `\n` endings:

```text
re.module-registry-index
2
<name>
<issuedAt>
<expiresAt>
<id>\t<displayName>\t<url>\t<publisher>\t<tier>\t<sha256>\t<tags>\t<homepage>
...
```

Registries ordered by `id`; tags ordered ordinally; missing nullable fields empty; no tabs/newlines inside fields; timestamps invariant UTC `O` form `YYYY-MM-DDTHH:MM:SS.fffffff+00:00`; `url` absolute or relative to index. `scripts/build-registry-set.py` writes canonical text and signs with OpenSSL. When index records child digest, child URL + whole-document SHA-256 are signed together, preventing compromised static host swap; child without digest relies on its own signature.

Child registry canonical text:

```text
re.module-registry
3
<name>
<issuedAt>
<expiresAt>
<id>\t<version>\t<kind>\t<displayName>\t<summary>\t<package.url>\t<package.sha256>\t<optional>\t<default>\t<group>\t<minHostApi>\t<dep-id=range,...>\t<tags>\t<homepage>\t<source>\t<license>\t<platforms>\t<triggers>
...
```

Entries ordered by `id` then `version`; dependencies by id then range; tags/platforms/triggers ordinal; booleans lowercase `true`/`false`; missing nullable fields empty; `package.url` absolute or relative. Schema 3 appends sorted comma-separated `<platforms>` and `<triggers>`; empty platforms = every platform, empty triggers = none. Host accepts exactly schema 3, refusing schema 1/2 without migration shim.

`triggers`: optional bounded closed vocabulary of lower-case `namespace:name` (`app-installed:discord`, `app-installed:epic`, `app-installed:steam`), ≤8 unique tokens ≤64 chars, ordinal order. Advisory discovery only: host may suggest when local detector sees the app; triggers never supply paths/commands/scripts or authorize install/execution.

`kind`: `game`, `extension` or `assets`. `assets` is a data-only theme/locale archive with no assembly/`module.json`; launcher still verifies registry signature + `package.sha256`, then routes to asset installer. Asset entries may not declare dependencies and are never mixed with executable modules in one install resolution.

## Discovery links

Use signed **module** `tags` for optional discovery. Each tag is at most 32 characters;
use lowercase letters, digits, dots and hyphens, starting with a letter. Matches are exact.

- `<identity-kind>.<value>` associates a game or extension with a store card, e.g. `steam-app.548430`.
- `game.<module-id>` targets a game module without requiring it to be installed.
- A consumer declares `accepts.<key>` and independent extensions declare `provides.<key>`.
  For example, `accepts.minecraft-session` matches both sign-in extensions without listing either by name.
- A required `dependencies` edge already connects an extension to its game. Do not duplicate it
  in tags. Sharing a dependency does not make two modules compatible.

These are suggestions, not install instructions or evidence of runtime authority. A user selects
an optional module; only required dependencies enter the resolver automatically.

## Developer-only sources

`source.json` may mark a developer publisher with `channel: "developer"` and `developerOnly: true`, which must also set `enabled: false`. Builder metadata only, ignored by signed index/child schemas. `gate.sh`, `verify-packages.sh` and `check-quality.py` reject unpaired fields or enabled developer-channel source. Builder skips disabled sources, so `registries/dev` produces no child `registry.json` or root entry; normal catalog, release bundle and official-addons allowlist never see `dev`. Packaging/verification/signing skip disabled sources by default; explicit module/registry id still selects one for local authoring.

Developers use a separate feed: `../rook-modules/scripts/build-dev-registry.sh --out DIR` requires explicit output outside source checkouts, never ancestor of workspace/`$HOME`/`$TMPDIR`; packs module (or `--package FILE`), emits standalone root index, child registry and package; `--force` replaces only recognizable prior developer feed. Point launcher explicitly with `--registry DIR/index.json` or `RL_REGISTRY=DIR/index.json`; default index never points there. `test-dev-registry.sh` proves normal root excludes `dev`, explicit feed contains it, normal packaging/signing skips it.

## Loading, selection, location

1. Read index; verify signature and freshness. 2. Download each enabled child; check index `sha256` when present; verify signed registry. 3. Broken child reported/skipped; remaining sources usable. 4. Entries form one catalog; duplicate id/version offers must share archive digest or conflict is refused. 5. Install resolves required dependency ranges across catalog. 6. Optional entries never implicit; `--with id[,id]` selects. 7. Offer whose `platforms` excludes current host is hidden and refused before download (missing/empty = universal). 8. Download package, check `package.sha256`, extract, check matching manifest id/version, stage through same loader/trust gate as local install. 9. Bundled module cannot be shadowed; registry install skips it and reports why. Highest published version satisfying a range wins; `default`/`group` are presentation metadata only.

Official index is published to generated `registry` branch at `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/index.json`, falling back to `https://cdn.jsdelivr.net/gh/rookstudio/rook-registry@registry/index.json`. Both static; no launcher request uses GitHub REST API. Child URLs are relative to index; official package URLs point at immutable assets under `releases/download/<tag>/`. `index.json`, `relays.json`, `relay-revocations.json`, `recipe-packs/` and `registries/*/registry.json` are generated on `registry` branch, never `main`; CI `gate.sh` validates sources/entries, runs native `rl module registry check` when staged packages + `RL_BINARY` exist, builds child/relay docs unsigned in temp, runs hermetic harness with throwaway keys/local bare remote (no production key/network/tracked-file writes). `check-quality.py` adds offline metadata/feed/revocation audit ([QUALITY.md](QUALITY.md)).

## Recipe-pack feed

Signed pack data, not a package kind/registry entry, published under `recipe-packs/` on `registry` branch (`raw.githubusercontent.com/.../recipe-packs/index.json`, jsDelivr mirror):

```text
recipe-packs/index.json      ordered {"schema": 1, "packs": [...]} index
recipe-packs/index.sig       base64 DER ECDSA P-256/SHA-256 signature over exact index bytes
recipe-packs/<pack>.json     one pack per index entry
```

Entry: `id`, `version`, `sha256` (64 lowercase hex), `file` safe basename `<id>.json`. Signature uses module publisher key, verified with `keys/official-module-public.pem` (feed adds no secret). Launcher verifies `index.sig` over exact bytes, every pack digest, then pack id/version; refuses symlinks, unlisted/missing files, uppercase digests, duplicate ids, unsafe names, bad signature. Install directly after audit bootstraps revocation cache: `rl module audit`, `rl feed install --from https://raw.githubusercontent.com/rookstudio/rook-registry/registry/recipe-packs --yes`.

Pin on `main` in `feeds/recipes.json`: `schemaVersion: 1`, `id: "recipes"`, `release` (`rook-modules` tag), `asset` (`recipe-packs-*.tar.gz`), lowercase `sha256` (archive digest published as `.sha256`). `feed-v*` carries only feed; `modules-v*` can carry feed beside module archives. All-zero pin refused by tagged release. Update order: publish feed/modules release, commit real pin, push registry tag. Before release, publisher compares built child registries with live branch: newer version allowed; downgrade or changed digest under same version refused. Release fetches public `https://github.com/rookstudio/rook-modules/releases/download/<tag>/<asset>` with `curl` (no cross-repo token), checks digest, rejects unsafe archive members, extracts to scratch, runs `scripts/verify-pack-feed.py --feed <dir> --public-key keys/official-module-public.pem`, copies only `recipe-packs/` to branch; archive never committed/published here; `--pack-feed-dir <feed>` imports extracted feed offline. Rollback restores previous branch commit including `recipe-packs/` generation; to withdraw a pack publish new modules feed without it, pin new digest, tag new registry release; module revocation remains separate signed `revocations.json`.

## Relay directory and revocations

Signed netplay relay directory at `relays.json` (`raw.githubusercontent.com/.../relays.json`, jsDelivr mirror); empty unless operators add relays. Source `relays/source.json`: `{ "ttlDays": 30, "relays": [] }`. `relays` required, ≤16 entries; each absolute `http`/`https` URL with host, no credentials/whitespace/control chars, ≤512 chars; optional `region`/`contact` ≤64 chars without control chars; duplicate URLs refused. Default publication is empty signed doc; `ttlDays` default validity, `--expires-days` overrides one build. Entry `{ "url": "https://relay.example/", "region": "eu-west", "contact": "ops@example" }`. Document kind `rook-relay-directory`, `schemaVersion` 1, `issuedAt`/`expiresAt` invariant UTC `O` with seven fractional digits + `Z`, `relays`, `signatureAlgorithm` `ES256`, base64url signature over UTF-8 `\n` lines:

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

Source order and every field bound; absent region/contact empty; signature raw 64-byte IEEE-P1363 `r||s` base64url (not DER). `build-relay-directory.py` validates/signs/verifies with `--public-key`; `release-registry.sh` signs with registry key by default, accepts `--relay-key`/`--relay-public-key`, verifies before publishing, copies both docs to branch and prints URLs; absent source skips with warning. This is data for launcher verifier `NetplayRelayDirectory`; publishing does not claim a live relay.

Relay revocations at `relay-revocations.json` (same hosts); source `relays/revoked.json`: `{ "ttlDays": 30, "revoked": [] }`; `revoked` required, ≤64 absolute `http`/`https` URLs with host, no credentials/whitespace/control chars, ≤512 chars; duplicates/unknown source fields refused; empty set still publishes signed feed. Document kind `rook-relay-revocations`, `schemaVersion` 1, same UTC `O` timestamps, `revoked`, `ES256`, base64url signature over:

```text
rook-relay-revocations
schemaVersion=1
issuedAt=<O>
expiresAt=<O>
revoked=<url>
...
```

URLs in source order, each bound; raw 64-byte IEEE-P1363 `r||s` base64url (not DER). `build-relay-revocations.py` validates/signs/verifies; release signs with registry key or relay overrides, verifies, copies and prints URLs; absent source skips with warning. Data for launcher verifier `NetplayRelayRevocations`; empty feed revokes nothing and publication does not claim a live revocation.

## Trust, per-game repos, account providers

Index/child registries use dedicated registry ECDSA P-256/SHA-256 key; module manifests use separate module anchor. Launcher embeds both official public keys ([`keys/official-registry-public.pem`](../keys/official-registry-public.pem), SHA-256 `a22393037c961f0c3066d21d07c73ad275f1a38e30c1a3b7bdc5b245454e7f6f`), so default installs verify the official release. `RL_REGISTRY_TRUST_KEY` or deployment trust-key file replaces anchor for another publisher. Pinned trust requires signed/fresh documents; permissive trust (default) accepts unsigned with warning. Community sources added via another index are not implicitly trusted. Launcher caches each document for five minutes; on network failure uses cached doc within `RL_MODULE_REVOCATION_GRACE_DAYS` (30 days default); `--refresh` bypasses fresh cache; CDN mirror consulted only after canonical host failure; cached verified copy wins over both.

Each game/provider repo owns module source, tests, release archive and generated child `registry.json`, publishing `<module>-<version>.tar.gz`, its own signed `registry.json` (one or more entries), optionally release note with archive SHA-256. Central `rook-registry` keeps a staging copy of each official child entry to build/sign root index without cloning every publisher; when a package changes update both publisher child output and central staging entry. Moving a game to another host/repo changes one URL in central index, no launcher code.

Microsoft and Ely.by are independent identity providers, not games; both are optional entries in official `accounts` child registry published by [`rook-modules`](https://github.com/rookstudio/rook-modules). Base launcher bundles neither; user installs wanted provider. Community publishers may host others under `tier: community` registries.
