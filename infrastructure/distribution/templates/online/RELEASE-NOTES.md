# FactoriX @VERSION@

Revision `@COMMIT@`.

@UPDATE_GUIDANCE@

Agent 1.1.2 checks retained storage against the recorded installation history. For older Agents use the host maintenance procedure before repeated upgrades. Application updates do not replace the Agent.

This release verifies replication replies before advancing Edge checkpoints, scopes backfill evidence to the active epoch and requested time range, and clarifies failed connection checks and update status. It includes scoped read-only integrations, authenticated live streams, MQTT and HTTPS outputs, alarm journals, scheduled reports and operator diagnostics. Check the product capabilities for the installed role and the administrator's grant configuration before use. Preserve the original media for repairs. A change of database schema requires a separately validated migration, outside the application-only update process.

Check the separate acceptance report for exact tested platforms, modes and results. This ZIP includes only the FactoriX application image. PostgreSQL 17.11, RabbitMQ 4.4.0 and TDengine 3.4.3.9 are fetched by Docker from their official pinned digests after plan confirmation. No dependency image is bundled or redistributed. First-run network access and permission under applicable vendor terms are required. No managed database encryption or secure erase. Do not use real customer data.

The referenced TDengine image `tdengine/tsdb:3.4.3.9` (local index tag `sha256:7adea6c93115e98b5097f919fab542c9f924eb76527fdc7dc89524c6a54c8f30`, linux/amd64 config `sha256:1a17e7be96d5d7e13d4618d298e56e6ecee322b00ce526304af36703e829fbc2`) contains an entrypoint marked `LicenseRef-TAOSData-Commercial` alongside AGPLv3 core components. It is not bundled or redistributed by this package. Use only under applicable terms and obtain any required license clearance. This notice does not establish permission.
