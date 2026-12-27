# Source map and ownership

FactoriX Git contains `apps/center` (API, ingestion, model and replication logic), `apps/acquisition` (protocol acquisition), `apps/shared` (wire/domain types), `apps/web` (React UI), infrastructure and tests. [App layout](../../apps/README.md) is the canonical package tour. The [enterprise/runtime contracts](technical-reference.md) distinguish installation capabilities (`EDGE`/`CENTER`) from user session authorization.

For local acquisition the principal path crosses process boundaries: collector config → acquisition → RabbitMQ → ingestion → latest/control and time-series storage → REST/stream → read-side UI. Never infer commit/ACK, read-only guarantees or timestamps from this simplified direction; inspect the relevant flow, failure branch and contract. Replication between installations is separate from local AMQP. User guides, risk review and task state are development material, not part of the running app.

See [industrial runtime and compatibility decisions](../../docs/industrial-runtime.md) for data ownership, operational limits, output semantics and downgrade checks.

## Installation and release boundary

`apps/bootstrap` is the native setup/Manager and lifecycle boundary; it creates an isolated four-service Compose installation (FactoriX app, PostgreSQL, RabbitMQ, TDengine). `tools/release` builds from committed VPS source and assembles the verified online ZIP; `tools.release.owner build` on Windows transfers it and exports two independently copyable platform names. Manifest and checksums bind package identities. Database services are internal; bootstrap provisions file-backed runtime credentials and checks migration/schema. This is separate from the existing development stack at `8080`. The current online ZIP enables signed application-only OTA. Host Agent maintenance is a local, signed-package operation separate from web approval. Retained storage must match the installation history. Each host Agent verifies its own installation, signed channel and compatible schema. Legacy media can lack an Agent. See the [OTA runbook](../runbooks/ota-release.md). See [installer releases](../runbooks/installer-release.md), [backlog](../../COMMERCIALIZATION_BACKLOG.md) and [schema migrations](domains/schema-migrations.md).

## HTTP transaction lifetime

Use FastAPI function scope for the shared database dependency, including authentication and nested routers. The request commits and flushes after-commit events before sending a successful response. An explicit intermediate commit is still required where a worker needs an earlier durability boundary. Keep transaction-scoped hierarchy locks in the same session as validation and catalog capture. Concurrent edits within a tenant must re-read the tree after acquiring the lock. A successful Edge request confirms a local commit. Check the applied catalog separately for Center visibility.
