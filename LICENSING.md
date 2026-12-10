# Licensing

The registry is split by content type.

| Path | SPDX | Why |
|---|---|---|
| `scripts/`, `*.py`, `*.sh` | Apache-2.0 | Tooling for building and signing registries |
| `registry.schema.json`, `index.schema.json` | Apache-2.0 | Interchange schemas |
| Rook-authored metadata (`source.json`, `modules/*.json`, `index.json`, `feeds/*.json`, `revocations.json`) | CC0-1.0 | Facts and records Rook owns; free to index and reuse |
| Third-party metadata (names, summaries, icons, package contents) | the source license | Rook does not relicense it |
| `docs/`, `README.md`, `RELEASING.md`, `*.md` | CC-BY-4.0 | Prose |

A published child `registry.json` is a signed release artifact. It is rebuilt and re-signed by
`scripts/release-registry.sh`, not edited by hand; the `license` field in `modules/*.json` is the
source value for the next release.

The full texts are in [`LICENSE`](LICENSE) (Apache-2.0) and [`LICENSES/`](LICENSES/).
