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

## Locale overlays

Prepare a separate child registry staging directory from **trusted source catalogs**, never a
running user profile. With the launcher and `rook-babel` checked out next to this repository:

```sh
dotnet build ../rook/Respect.Babel/tools/Respect.Babel.Tool -c Release
catalog=../rook/apps/desktop/Rook.Desktop.Library/Localization
python3 scripts/build-locales.py --plan --locale ru "$catalog"
python3 scripts/build-locales.py --deepseek --locale ru --license MPL-2.0 --version 1.0.0 --out build/ru --cache build/translations "$catalog"
```

`scripts/build-locales.py` is the registry packaging adapter; catalog checks, translation
generation, validation and cache live in `../rook-babel/babel_catalogs.py`. It defaults to the
workspace Release tool above and accepts `--tool` or `BABEL_TOOL` to override it. Staging requires
an explicit `--license` for the generated offers; `--plan` does not need one. Omit
`--locale` to process `requiredLocales` in `scripts/locale-policy.json`. Pass several
`Localization` directories to build one pack per target. The offline plan validates
`owner.json`, `en.json` and the optional partial target against the tool CLI. With no gaps,
no offer is created. Only `--deepseek` uses `DEEPSEEK_API_KEY` from the environment, sending
missing English messages and keys to DeepSeek in batches. `--model` selects the model. Cache
identity covers provider prompt, model, owner and target. Unchanged key/text pairs survive new
module versions; each result is validated against the new source hash and current gaps.
Alternatively pass `--responses answers` instead of `--deepseek`, with a JSON map of just the
missing translations at `answers/<id>/ru.json`. No API key is needed offline.

Review `locale.json` inside the generated archive. Overlays remain `machine-provisional`;
missing or extra keys and invalid ICU arguments stop staging. The output must start empty.
`build/ru` is a draft, not a release input. For an approved release, place the reviewed
`modules/` offers and matching `packages/` archives under `registries/locale/` beside its
approved `source.json` (`id: locale`). The publisher owns that source and its enrollment;
generation does not grant official status. The standard release checks the data with
`rl module registry check`, then signs the child and its route in the root index.
Run `RL_BINARY=/abs/rl BABEL_TOOL=/abs/Respect.Babel.Tool.dll python3 scripts/test-build-locales.py`
to check an offline draft through the launcher and sign a temporary test index.

## Rook Babel

For on-demand overlays deploy the separate `rook-babel` Worker and run its publisher from the
`rook-babel` checkout (`../rook-babel/babel.py` or `../rook-babel/drain.sh`). The Worker has no
provider or signing key. Keep the queue separate from the static registry: Babel signatures
authorize **only** a provisional translation for one module version, source hash and locale.
Never use release keys for Babel.

1. Build the Release tool as above. Follow `rook-babel/README.md` in the workspace for the
   independent D1 database, Worker deployment and `BABEL_TOKEN` secret.
2. Generate a dedicated P-256 key offline. Only its public PEM belongs on desktops. Set `BABEL_URL`
   to the Worker HTTPS origin and export `BABEL_TOKEN` on the publisher. Register **all** trusted
   catalog directories in one invocation: registration replaces the allowlist and removes retired
   jobs. Re-register after catalog releases or language policy changes. Export `BABEL_TOOL` to the
   Release DLL or pass `--tool`; the standalone runner does not depend on this checkout. Pass
   `--policy scripts/locale-policy.json` to apply this registry's language policy.
3. Run the bounded drain periodically from the registry checkout with a persistent private cache,
   `DEEPSEEK_API_KEY` and the private PEM path in `BABEL_KEY`. A new release reuses unchanged
   validated strings. For offline operation use `--responses answers` instead of `--deepseek`.

```sh
export BABEL_TOOL="$PWD/../rook/Respect.Babel/tools/Respect.Babel.Tool/bin/Release/net11.0/Respect.Babel.Tool.dll"
python3 ../rook-babel/babel.py register "$catalog" --url "$BABEL_URL" --policy scripts/locale-policy.json
python3 ../rook-babel/babel.py drain "$catalog" --url "$BABEL_URL" --key "$BABEL_KEY" --limit 16 --deepseek --cache build/babel-cache --policy scripts/locale-policy.json
```

For multiple models, use `../rook-babel/drain.sh` instead of the single-provider drain command;
set `BABEL_POLICY="$PWD/scripts/locale-policy.json"` when this registry's policy is required.
`drain.sh` defaults to the local publisher and `../rook-babel/locale-policy.json`. The
[Babel runner](https://github.com/rookstudio/rook-babel#private-translation-runner) owns route
priorities, credentials, rate limits and failover. The runner validates the entire overlay
against its source and signs it locally, never on a model server.

The tool's `locales` command enumerates platform cultures, including regional targets like `es-CO`.
Synthetic tags are not public targets by default. `experimentalLocales` in
`scripts/locale-policy.json` (and the runner's own policy) allows a publisher to explicitly admit
extra canonical variants without changing the public request format. A custom client must opt into
offering them. Never accept arbitrary prompts or catalog URLs.

The Worker README owns the HTTP contract, signature envelope and quotas. To exercise the runner
offline without a registry checkout, run
`BABEL_TOOL="$PWD/../rook/Respect.Babel/tools/Respect.Babel.Tool/bin/Release/net11.0/Respect.Babel.Tool.dll" ../rook-babel/gate.sh`
from this checkout with Wrangler on PATH. This uses isolated D1 state, file responses and
a temporary key, not production credentials.

## Project profiles

An offer can include a `project` object, using the same fields as `project.json` beside a
package’s `module.json`. For example, the [Library import offer](../registries/library/modules/library.import.json)
shares a project with the installation and metadata offers. Keep each module’s own `id`,
`displayName` and `summary`; omit `project` entirely if there is no profile.

- Required: `id` (publisher-scoped, `[a-z0-9][a-z0-9._-]{0,63}`) and `name` (1–100).
- Optional: `summary` (1–400), `organization` and `publisher` (1–100 each), `credits`
  (1–16 objects with `name` 1–100 and `role` 1–60), `maintenance` (`active`, `stable`,
  `experimental`, `seeking-maintainers` or `archived`).
- `homepage`, `source`, `support` and `community` are optional absolute HTTPS links
  (at most 512 each, no credentials, whitespace or backslashes). Omit unknown values.
  All text must be trimmed, without controls, line separators or bidi formatting.
  Lengths are in UTF-16 code units. Do not add other fields.
- `logo` and `gallery` (1–8 distinct images in display order) are optional package-relative
  paths such as `images/logo.webp`. Use PNG, JPEG or WebP up to 8 MiB each. Use letters and
  digits (ASCII), `.`, `_` and `-`, with `/` between segments. No empty, `.` or `..` segments;
  limit each to 100 characters and the full path to 260.

For local archives, `build-registry.py` reads those files at the package root or under the
module ID. For an absolute package URL, supply `art/<project.id>/<path>` in the feed instead.
Publish the generated `media/` directory next to `registry.json`, including on community
hosts. Serve it directly over public HTTPS without redirects. The builder writes `projectMedia`
beside `project`, mapping each path to the lowercase SHA-256 filename under `media/`. Do not
add this generated map to the source offer. Workshop checks the digest before displaying
each preview; it does not fetch the package to browse a project.

**Deploy profile-aware clients before publishing on a shared channel.** Older schema 3
clients reject the entire child if an offer has an unknown field. Neither `project` nor
`projectMedia` is in the child signature above. The launcher uses them only when the verified signed index pins
the exact child bytes by SHA-256. Rebuild the index and sign it again after a profile edit.
Profile credits and maintenance are descriptive, not trust or compatibility claims.
The signed index supplies the publishing identity and tier; profiles grant no permissions.

## Community submissions

Keep your project name, ownership, credits, community and support links. You can distribute
directly or run an independent feed without a listing. A listing in the default index is
optional discovery under `tier: "community"`, not official status, a built-in nomination,
a ranking advantage or permission to run code.

### Prepare a candidate

Choose an unused lower-case registry ID such as `indie` (not `dev`). Each module ID and
`project.id` must equal that ID or start with it followed by a dot. One project can ship
several modules; include one version per module ID. Give each offer a [project profile](#project-profiles)
with at least one named credit and role, and a `publisher` matching the source exactly.
The publisher is responsible for this release; preserve authorship even after a handover.

In your own publishing directory, put the archive in `packages/` and the offer in
`modules/indie.maps.json`, for example:

```json
{
  "id": "indie.maps", "version": "1.0.0", "kind": "extension",
  "displayName": "Star Maps", "summary": "Browse local maps.",
  "optional": true, "default": false, "minHostApi": 5, "license": "MIT",
  "project": {
    "id": "indie.atlas", "name": "North Star", "publisher": "Indie Studio",
    "credits": [{"name": "Alex", "role": "Author"}],
    "support": "https://indie.example/support"
  },
  "package": {"url": "packages/indie.maps-1.0.0.tar.gz"}
}
```

From the registry checkout run `python3 scripts/build-registry.py --dir "$feed" --name "North Star"`
with `feed` pointing to your publishing directory. This produces an **unsigned candidate**
`$feed/registry.json` and fills in the archive SHA-256. For an immutable absolute HTTPS package
URL, supply `package.sha256` yourself. Use a nonzero digest, no embedded credentials and no
duplicate JSON keys. Relative packages resolve beside the hosted child: use slash-separated
names containing letters, digits, `.`, `_`, `~`, `+` or `-`, without empty, `.` or `..` segments.

### Request review and publish

1. [Request community review](https://github.com/rookstudio/rook-registry/issues/new?template=community.yml) with the proposed
   ID, project and publisher, maintainer contact, candidate, intended HTTPS location, immutable
   package and source links, license, release notes and how to reproduce and test this version.
   Describe permissions and data use. Share **public keys only** if needed to verify your work.
   Never send a private key, credential or signing token.
2. Maintainers check namespace ownership and attribution, distribution rights, package digests,
   provenance, declared behavior, privacy and compatibility evidence. They record the versions,
   checks, decision and reasons on the issue, including changes needed for a retry. Payment and
   partnership are not criteria. For an approved candidate the **registry authority** signs the
   child and returns the signed file. The default index and its children use the same official
   registry key. A publisher's own signature or a matching digest alone cannot substitute for it.
3. Host that signed file unchanged over HTTPS at the reviewed location. In a pull request linked
   to the issue, add `registries/<id>/source.json` and `registries/<id>/reviewed.json`, the latter
   an exact copy of the hosted child, not a reformatted export. Do not stage `modules/` or
   `packages/` in that directory. For example, with the signed file in `$feed/registry.json`:

```bash
mkdir -p registries/indie
cp "$feed/registry.json" registries/indie/reviewed.json
digest=$(sha256sum registries/indie/reviewed.json | cut -d' ' -f1)
cat > registries/indie/source.json <<EOF
{
  "id": "indie", "displayName": "North Star", "publisher": "Indie Studio",
  "tier": "community", "external": true, "enabled": true,
  "url": "https://indie.example/releases/1/registry.json", "sha256": "$digest"
}
EOF
python3 scripts/check-community-submission.py \
  --source registries/indie/source.json --registry registries/indie/reviewed.json
```

The check is offline. It checks the exact pin, current signed lifetime (`issuedAt ≤ now < expiresAt`),
offers and authority signature against `keys/official-registry-public.pem`. It does not fetch
the URL or test packages. Reviewers compare the served bytes with the snapshot before merging.
The index routes to **your HTTPS URL**, not to the review copy. The signed index pin protects
credits and other profile fields omitted from the child signature. Repeat review before expiry,
on a move or for any byte change. Publish new package bytes under a new version.

For **your own index**, sign the child with your own registry authority and pass its public
PEM to the same check with `--public-key /path/to/registry-public.pem`. Use that authority
for the index too (`build-registry-set.py --community-public-key /path/to/registry-public.pem`
alongside the index signing options). This does not change the official trust key or make a
custom signature eligible for the default index. Module and archive trust checks remain separate.

### Withdraw or appeal

Request withdrawal on the original issue or open a new one linking the listing and affected
versions. Maintainers disable the source (`enabled: false`) or remove it and republish the index.
Delisting stops new discovery after refresh; it does not delete installed copies or revoke a key.
Maintainers record the reason and scope of any suspension or removal. To appeal a rejection or
removal, link the decision and supply corrections or evidence on the issue; request a second
maintainer's review. Record the outcome and reasons there before relisting.

## Direct support

The [web Workshop](../README.md#web-workshop) lists enabled public projects, grouped by registry
and project ID. It links people to credited roles, not verified accounts. Independent registries
have separate credit pages even for identical display names. Credits from the same official
publisher are grouped across its registries. No ranking is sold.

Use the [listing form](https://github.com/rookstudio/rook-registry/issues/new?template=community.yml)
to add, change or withdraw a funding link. Include a short goal, the direct HTTPS destination and
evidence from the project's own channel that the maintainers approve the recipient. Reviewers
check the relationship and destination, then add `funding` to that project's entry in
[`workshop.json`](../workshop.json) or create one:

```json
{
  "project": "indie/indie.atlas",
  "funding": {
    "publisher": "Indie Studio", "tier": "community",
    "goal": "Test map importing on Linux", "url": "https://indie.example/fund"
  }
}
```

Recheck the recipient after a handover. Remove the entry when withdrawing a listing and rebuild
the site. Optional `art` chooses a local illustration. Neither field belongs in a signed offer.
`project.support` remains a help link. Payments happen outside Rook; no commission or paid placement.

## Ecosystem proposals

[Propose a grant](https://github.com/rookstudio/rook-registry/issues/new?template=grant.yml)
or offer help on a public proposal. **No Rook funding round is open.** Proposals are not awards.
Keep sensitive and payment details private. Maintainers record the community need, feasibility,
cost, verifiable milestone and maintenance plan on the issue; disclose conflicts and ask an
independent reviewer to decide instead. Record reasons for requesting changes, closing or
accepting a proposal for sponsorship. A sponsor and maintainer must agree on funding separately.
Record completion with a link to the delivered work and acceptance checks. Audience size and
official status do not determine eligibility. Neither funding nor a proposal changes module review.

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

Official index is published to generated `registry` branch at `https://raw.githubusercontent.com/rookstudio/rook-registry/registry/index.json`, falling back to `https://cdn.jsdelivr.net/gh/rookstudio/rook-registry@registry/index.json`. Both static; no launcher request uses GitHub REST API. Locally built children are relative to the index; community routes retain their external HTTPS URLs. Official package URLs point at immutable assets under `releases/download/<tag>/`. `index.json`, `relays.json`, `relay-revocations.json`, `recipe-packs/` and `registries/*/registry.json` are generated on `registry` branch, never `main`. CI `gate.sh` validates sources/entries, runs native `rl module registry check` when staged packages + `RL_BINARY` exist, builds child/relay docs unsigned in temp and runs a hermetic release harness. `check-quality.py` adds the offline [metadata audit](QUALITY.md).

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

An independent publisher owns the module source, tests, release archive and hosted child. Official releases build children from central staging entries. For an external [community submission](#community-submissions), keep the reviewed snapshot and source pin in sync with the signed file on the publisher's host.

Microsoft and Ely.by are independent identity providers, not games; both are optional entries in official `accounts` child registry published by [`rook-modules`](https://github.com/rookstudio/rook-modules). Base launcher bundles neither; user installs wanted provider. Community publishers may host others under `tier: community` registries.
