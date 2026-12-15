# Synthetic TUF test fixtures (TEST ONLY)

These fixtures were generated offline from synthetic, ephemeral Ed25519 signing
keys using the repository's `tools/release` python-tuf publisher and
`python-tuf 7.0.1` in a temporary Python 3.12 environment. **No private keys,
production keys, credentials, or live service data are included or used here.**
They are test-only artifacts for `apps/bootstrap` Rust tests and must never be
used for real OTA publication or trust.

Layout aligns with the Python static channel repository:

- `<fixture>/<channel>/metadata/` — `root.json`, `N.root.json`, `timestamp.json`,
  `N.snapshot.json`, `N.targets.json`
- `<fixture>/<channel>/targets/` — consistent-snapshot target storage
  (`<sha256>.<basename>` under the logical target directory)

Fixture sets:

- `staging_v1` — staging channel publishing synthetic `1.0.0-beta.1`
- `staging_v2` — same staging repository after publishing `1.0.0-beta.2`
  (metadata versions advance to 3; used for rollback/mixed-version tests)
- `withdrawn` — same staging repository after withdrawing `1.0.0-beta.2`
- `internal_v1` — internal channel publishing synthetic `1.0.0-beta.1`
- `expired` — staging channel with an expired timestamp (2020)
- `nonconsistent` — signed repository with `consistent_snapshot: false`
- `bad_unknown_field`, `bad_platform`, `bad_digest` — validly signed TUF
  metadata whose pointer/release payloads violate the strict client schema
- `signed_oci_v2` — metadata-only staging channel for synthetic `1.0.0-beta.1`
  with signed schema 2 `remote_oci` and package provenance. Generated offline
  by the existing Python publisher test fixture (synthetic OCI proof, no real
  registry) with long-lived test-only TTLs and `channel_export.export_pages`.
  It contains no installer ZIP, sidecars or private keys; its independent
  pinned root is `trusted/signed-oci-v2-root.json`. Used only for cross-language
  TUF verification with simulated Docker, not production trust or GHCR data.
- `trusted/*-root.json` — pinned test root metadata files for each key set

Metadata expiry is set well in the future for the non-expired fixtures.
