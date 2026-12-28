# Legacy canonicalization golden fixtures

External, reviewable fixtures for `reactifact.legacy.canonical_json_v1`.

Rules:

- **One row per canonicalization version.** Add a new versioned legacy module
  and a new fixture/manifest entry instead of editing an existing golden.
- **Directory and manifest are one-to-one.** Every fixture file in this
  directory has exactly one manifest entry and every entry resolves to a file;
  the consistency gate fails by filename if either side is added, removed or
  duplicated.
- `manifest.json` records the frozen legacy module source sha256 plus each
  fixture's `file_sha256` and `canonical_sha256`; the fixture header carries
  `schema_version`, `canonicalization` and `canonical_sha256`, with the literal
  canonical bytes in `canonical_bytes`. The legacy module path is read from
  `legacy_module.path` in the manifest, so moving it is a manifest change the
  hash check covers.
- A deliberate re-baseline changes the fixture file and its manifest hashes in
  one diff, so reviewers see the old→new `file_sha256` and `canonical_sha256`;
  accidental drift fails the fixture/manifest consistency tests with both
  hashes.
- Never derive `canonical_bytes` or its sha from the canonicalizer under test
  in the fixture itself; the test compares the canonicalizer output to these
  pinned bytes.
