# Source map and ownership

FactoriX Git contains `apps/center` (API, ingestion, model and replication logic), `apps/acquisition` (protocol acquisition), `apps/shared` (wire/domain types), `apps/web` (React UI), infrastructure and tests. [App layout](../../apps/README.md) is the canonical package tour. The [enterprise/runtime contracts](technical-reference.md) distinguish installation capabilities (`EDGE`/`CENTER`) from user session authorization.

For local acquisition the principal path crosses process boundaries: collector config → acquisition → RabbitMQ → ingestion → latest/control and time-series storage → REST/stream → read-side UI. Never infer commit/ACK, read-only guarantees or timestamps from this simplified direction; inspect the relevant flow, failure branch and contract. Replication between installations is separate from local AMQP. User guides, risk review and task state are development material, not part of the running app.
