# FactoriX signed application updates

This runbook applies to new online installers with an embedded public trust root and `capabilities.ota=true`. The earlier 1.0.0 installer (commit `ef5e46b`) has no enrolled Agent. Identify media by commit and SHA-256. A matching version label alone is insufficient. Repair requires the original ZIP. Never install over another instance to switch channels.

## Authority and data flow

- Each installation owns its update decision. An administrator checks, reviews a specific release and confirms downtime on that installation. Center does not initiate changes on an Edge.
- The application handles authorization and presents status. Only the host Agent operates Docker. Requests and replies are authenticated and bound to the instance, time, request direction and nonce. Do not mount the Docker socket in the app.
- The Agent reads signed TUF metadata with an embedded root and persistent version history. It verifies channel, freshness, pointer, release, artifact and package provenance. An older newly installed ZIP needs its own entry in the current signed targets. Retain older release and provenance JSON when publishing. A withdrawn pointer grants no install authority.
- Enrollment binds the actual installation, Docker identity, image, environment, Compose and manifest. A missing, stale or mismatched record blocks the update. Do not remove local TUF state to bypass a failed check.
- Application updates require a newer compatible version, the same database schema and pinned storage dependencies. The Agent rechecks the approved plan and pulls the signed linux/amd64 digest before downtime. The installer, databases and Agent are outside app-only updates.

For repeated app updates, storage labels may legitimately predate the current application. Agent 1.1.2 checks retained versions against recorded history, while still verifying ownership and identity. Reject unknown labels. Never relabel storage or edit enrollment manually. With a pending signed target, follow [host Agent maintenance](../../wiki/README.md#agent-maintenance) before updating older installations. Test a mismatched package first, ensure the Agent reconnects and confirm that the registered digest and running app are unchanged. Then refresh from the matching ZIP, recheck the channel in each console, confirm downtime and compare installation, storage IDs, signals and site settings after reconnection. Archive the results by platform and commit.

Versions 1.1.0, 1.1.1 and 1.1.2 use `0040_output_policy`. The Agent must reject an update from any installation with a different Alembic head, including the older v1.0.0 baseline. Check the two release manifests before assessing eligibility. A new installer does not authorize a schema upgrade or a repair with different media.

## Operator acceptance

Use **Check for updates** in Administration → Software Updates for each installation. Compare the running build, Agent registration, installed version and target. A release in GitHub Releases alone does not establish eligibility. When a signed plan is available, cancel once and confirm that the running version stays unchanged. Recheck and choose **Install update** and **Confirm downtime and install** on the intended machine. After reconnecting, reload the tab, compare the commit, check readiness and storage identities, and verify the linked sources before continuing. A host-side image override cannot demonstrate this flow. Never manufacture an enrollment record or roll application binaries back across a schema change.

## Build and qualify

Start from a committed, clean checkout on the VPS. Follow [installer preparation](installer-release.md) and keep output outside Git. Use distinct versions and output roots for independent test runs. Production signing keys never go to the builder or CI.

```sh
python3 -B -m tools.release build --ref "$SHA" --version "$VERSION" \
  --platform linux/amd64 --package online --output-root "$OUT"
```

For a private prerelease append `--staging-root "$STAGING_PUBLIC_ROOT"`. Only pass the public root JSON. The builder verifies its pinned hash and expiry and substitutes it inside the temporary source archive. Check the selected channel and root hash in build-info. A regular online build uses the committed internal root. Offline and legacy installer-only media cannot initialize this channel.

Linux acceptance owns disposable isolated projects. Hold other Docker deployments during its before/after inventory. Leave the optional host probe disabled unless the service on 8080 is explicitly in scope. Inspect the exact ZIP, per-gate JSON and Markdown reports. Investigate an unexpected resource by project and immutable ID before touching it. A failed candidate stays unqualified.

Use the matching release tools in the native Windows Python environment. Set `$Version` and `$Out` to the qualified version and its absolute VPS output root. Use `staging` for the private test and `demo` for the public build.

```powershell
python -B -m tools.release.owner init --profile demo
python -B -m tools.release.owner accept-windows --profile demo --version $Version --remote-root $Out
python -B -m tools.release.owner view --remote-root $Out
```

Check that the receipt binds the same source SHA and ZIP hash as Linux. A packaged executable, a successful preflight or a report for another commit does not qualify the release. A Windows-only skip on Linux requires the corresponding Windows evidence. Keep the reports and rollback package outside the source tree.

## Channels and publishing

| Profile | Signed channel | Metadata base | GHCR package |
|---|---|---|---|
| staging | staging | `http://127.0.0.1:18971/ota/` | `ghcr.io/dangtai111325/factorix-appliance-staging`, private |
| demo | internal | `https://dangtai111325.github.io/factoriX/ota/` | `ghcr.io/dangtai111325/factorix-appliance`, public |

Use separate signing roots, keys, working directories and installer versions. Keep the staging export on loopback. Never publish a staging snapshot on Pages. Do not expose owner credentials to a customer installation. Public downloads must work with no account. Verify who owns each package and its visibility before releasing.

1. Review the candidate, approvals and exact Windows and Linux reports. Confirm the source branch CI matches the SHA. Archive the previous release and its five assets and tag identity before any authorized replacement.
2. Run `python -B -m tools.release.owner publish --profile staging --version $Version --remote-root $Out` for a qualified private build. Serve only its metadata export on the host's loopback base. Use a Docker context authorized to read private test images. Check that an anonymous pull is denied.
3. Exercise A → B, late installation of A after B, stale metadata, bad provenance, interrupted download, rejected duplicate requests and recovery from a failed candidate. Verify history, service identities, volumes, spool and replication after each attempt.
4. For the public demo use the same command with `--profile demo`. Review the exact candidate confirmation and approved digest. The first public GHCR package may require a separate visibility change by the package owner. Do not continue to metadata activation until anonymous manifest and image identity verification pass.
5. GitHub Releases holds the two aliases for one universal ZIP, their two checksum files and the install guide. A pre-existing published release must already have the approved files, notes and tag. The ordinary publisher refuses to overwrite different bytes. A same-version installer-only replacement is a one-time owner migration, never a routine OTA update.
6. The Pages environment must allow `ota-pages-*-files` and `ota-pages-*-timestamp` tags. Publish immutable metadata first. Wait for public retrieval before promoting timestamp. Keep branch CI separate from the Pages job. Verify a clean client can read the final timestamp and all referenced JSON. Verify the [download page](https://dangtai111325.github.io/factoriX/) and its latest-release link separately. The Pages workflow generates index.html in the deployment artifact only. Keep the signed JSON tree and immutable Git snapshots free of HTML. Check for updates on all three installations.
7. Record exact timestamps, digests, channel, CI and deployment links in handoff. Public demo validity durations are 30 days for timestamp, 60 for snapshot and 90 for targets. Check weekly. Use `python -B -m tools.release.owner refresh --profile demo --within-days 7` and verify the public copy after renewal. Review root expiry separately. Never change machine clocks to extend trust.

## Failure and recovery

The host locks the daemon and instance, records the transaction and confirms a clean exit of the old app before replacement. An abnormal application exit cancels replacement. The candidate starts with an Agent-owned, read-only control mount. It verifies schema and loads application code before starting HTTP or ingestion. A private Linux socket proves the candidate is held. Container health during this interval is distinct from application readiness. The host verifies image, network, PostgreSQL, RabbitMQ and TDengine before persisting commit intent.

| Journal state | Recovery action |
|---|---|
| Staged | Check the previous placement, restart only the verified old app if needed. |
| ReplacementIntent, CandidateVerified, RollbackIntent | If the candidate is placed, first verify its write gate is still held for that version. Stop the candidate, recheck the fence, verify the prior image and restore only the previous app. Preserve all storage services and volumes. |
| CommitIntent, Committed | Finish forward, open the writer gate for the verified candidate and check live readiness before final baseline promotion. |
| Invalid journal, changed daemon, ambiguous inventory, missing/open/mismatched candidate fence or unavailable prior image | Preserve evidence. Use Manager and inspect the exact installation. Never force a rollback, delete the journal or edit the gate manually. |

After commit intent the forwarded port may briefly accept TCP and close before returning HTTP headers. The Agent retries a pending health read within its bounded verification loop. It validates the expected source, version, schema and gate on each attempt. A configuration file replaced during a crash must match a digest in the installation or its validated update journal. An unknown file blocks automatic startup.

For a destructive rehearsal, isolate a disposable installation and keep a known record in its database. Interrupt only its registered Agent, first while the candidate is held and then in a separate run after durable commit intent. Reopen Manager or restart that Agent. Require the terminal status to match the side of the commit boundary, the journal to be cleared, the original storage service IDs to match and the record to be readable. A reachable web UI alone cannot confirm a successful update.

Use Manager on the host while the web service restarts. Opening Manager attempts to resume already registered Agents independently. If an Agent cannot restart, Manager remains available for repair. Recovery is scoped to the affected instance. Record `update-status.json`, `update.log`, the journal phase and sanitized diagnostics. Keep the original secret files, database volumes and private signing material out of screenshots and tickets. If the host goes offline after a POST, check status before attempting another operation.

## Existing site bridge

A managed application can retain an explicitly bound local site bridge. Provision the network name, full Docker network ID and alias as a single set of `FX_SITE_NETWORK`, `FX_SITE_NETWORK_ID` and `FX_SITE_ALIAS` in the installation environment before enrollment. The environment digest protects this selection. If the app requires additional OT endpoints on this bridge, supply an explicit list of site aliases and ports in `FX_SITE_OT_ENDPOINTS` during provisioning, for example `line-a:1102,line-b:5001`. The app receives these entries in `FACTORIX_OT_ALLOWLIST`. No endpoint is inferred from an asset name. A partial binding, changed network ID or unexpected endpoint blocks replacement. No additional bridge is attached to data services or maintenance jobs. Do not edit an enrolled environment by hand.

The optional `FX_SITE_LOCAL_RELAY` setting is for a site with an explicitly trusted loopback-only host relay. Both HTTP and HTTPS must bind to 127.0.0.1. Provide one private IPv4 matching the gateway of the installation's managed Docker network. The Agent checks identity and port bindings, and passes the verified address only to the application. This requires host tooling version 1.1.1 or later. An app-only update does not upgrade an older Agent or authorize a new relay.

See [technical contracts](../../docs/README.md) and [remaining commercialization work](../../COMMERCIALIZATION_BACKLOG.md). Record actual pass/fail per ZIP. This guide describes the procedure and does not certify a particular build.
