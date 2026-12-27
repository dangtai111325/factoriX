# FactoriX outbound JSON v1

Use this contract for a receiver connected to an MQTT output or an HTTPS webhook. Both transports carry one UTF-8 JSON object per message, up to 128 KiB. No application key, destination password, signing key or report file belongs in the body.

## First integration

1. Open **Integrations → Outputs → New output** or expand **Details** on an existing output. Choose **Preview payload**. Select a scenario and copy the compact JSON or download the JSON Schema. Examples use fixed synthetic IDs, values and timestamps. This view has no delivery side effects and shows no captured payloads.
2. Validate the example against the receiver’s mapping. Check the unit, source ID, event type and treatment of stale and absent data. The sample IDs are fictional and the same examples can be copied more than once. Use an isolated fixture for mapping tests.
3. Configure the destination under TLS and the installation's allowed egress policy. For alarms and reports, the selected owner rule or template must also name the output as a destination. Confirm this before expecting live events.
4. **Send test** contacts the configured destination, including from a draft. It generates a new `integration.test` message. A successful test proves transport acceptance of that message only. Follow **Track event** to the retained delivery and inspect its attempts.
5. Before enabling business actions, verify an authorized live event with a test receiver. Record the event ID and resulting business record ID. Simulate a lost acknowledgement in the test receiver. Confirm the retry produces one business effect and the duplicate receives a successful acknowledgement.

## Wire contract

Every message has integer `schema_version` equal to 1, UUIDs `event_id` and `origin_id`, an offset timestamp `occurred_at`, and booleans `test` and `replay`. Reject unknown versions. Dispatch on the exact discriminator in the table. The v1 alarm key is `type`. Other messages use `event`.

| Trigger | Discriminator | Meaning | Fixture names |
| --- | --- | --- | --- |
| On a schedule | `event = latest` | Current snapshot of 1–50 selected points. | `periodic`, `unusable` |
| When values change | `event = latest` | Full snapshot when a monitored change qualifies. | `change`, `unusable` |
| Alarm events | `type = alarm.transition` | One ACTIVATE, ACK, CLEAR or ADMIN_CLOSE. | `alarm`, `alarm_ack` |
| Report events | `event = report.completed` or `report.partial` | One run notification with matching COMPLETED or PARTIAL status. | `report`, `partial` |
| Send test | `event = integration.test` | Synthetic connectivity check with `test = true` and `replay = false`. | `test` |

### Snapshots

Use the item’s `origin_id`, `point_id` and `epoch` when resolving a machine and data generation. The envelope origin identifies the sending installation. A Center can serve points originating elsewhere. Map by the point identity, independent of array position and display name. Check `usable`, `quality`, `freshness` and `reason` before acting. A stale reading may be present. A missing reading can be null. Neither case is a measured zero.

Use `acquired_at` for acquisition time when available. `served_at` is when the point was served. The envelope timestamp on Latest records enqueue time. Retain `sample_id` or `evaluation_id` when present for reconciliation. A new snapshot can carry the same physical sample with a different event ID. An inventory update must use its own business identity to prevent duplicate postings.

Change detection considers point and origin, epoch, quality, freshness, usability, reason, value and unit. A configured absolute deadband compares numeric values of the same type against the last confirmed baseline using a strict greater-than test. String values use exact comparison, including integer measurements serialized as strings. A quality or identity change can trigger a snapshot without a change in the reading. Sampling can skip intermediate states. MQTT can replace a pending snapshot before retry, while an attempted webhook retains its original payload. Use the Historian for historical reconciliation.

### Measurement precision and upgrade compatibility

New alarm and Latest **measurement values** use decimal strings for integer magnitudes above 9,007,199,254,740,991. For example the count `9007199254740993` travels as `"9007199254740993"`. The code `"0012"` remains text. Map by the configured source type. Only convert strings to exact integers for known integer points. Keep booleans, floats, nulls and safe integers in their original JSON types. This rule applies to `value`. Version, epoch and sequence metadata retain their v1 numeric types. Use a lossless integer parser for large counters.

Older builds could send large integer alarm values as JSON numbers. **Upgrade consumers before the producer** if a mapping assumes every numeric-source alarm has a JSON number. Accept both representations without converting through a floating-point type. Previously queued messages keep their original representation on retry and manual replay. The current-profile checker below flags the older unsafe representation. There is no journal rewrite, new queue or database migration.

### Alarm and report identity

For alarms, group by origin and `incident_id`. Each transition has its own `event_id`. The `sequence` belongs to the origin journal within its epoch. A destination receives a subset of rules, so nonconsecutive sequence numbers alone cannot establish loss. The message omits operator notes and actor details.

For reports, `event_id` equals `run_id`. Keep `template_id`, `version` and `status` for reconciliation. Decide explicitly whether a PARTIAL result may enter downstream planning. The message carries no download link or grant. The public report API requires its own scoped application access to the exact run and its sources, including download permission for files. Selecting templates in the output does not grant access to future runs.

## Safe receipt and deduplication

For HTTPS, verify the signature over the **original body bytes** before parsing. Use the secret for the configured receiver route and validate the timestamp against your clock and allowed skew. The sender computes `v1=` followed by the lowercase hex HMAC-SHA256 of ASCII timestamp, a single ASCII dot, and the raw body. The secret is UTF-8. A change in whitespace or JSON property order changes the signed bytes. Compare with a constant-time library function. Check `X-Factorix-Event-Id` against the signed body. Delivery and attempt headers are diagnostic metadata outside the signed bytes.

| Header | Use |
| --- | --- |
| `X-Factorix-Event-Id` | Event ID inside the body, stable across retries and manual replay. |
| `X-Factorix-Delivery-Id` | Queue record for one destination. |
| `X-Factorix-Attempt-Id` | One transport attempt, useful when tracing a timeout. |
| `X-Factorix-Timestamp` | Unix seconds used for the signature. |
| `X-Factorix-Signature` | Signature for this timestamp and body. |

For MQTT, verify broker identity and restrict topic permissions by installation. Publishing uses TLS and retain off. QoS 1 waits for broker acknowledgement. Subscriber processing requires separate evidence. QoS 0 only confirms local send completion and has no retry or replay. Only snapshot outputs allow QoS 0.

A receiver can use a durable inbox with the following steps.

1. Bind the tenant and intended receiving workflow from authenticated configuration. Validate the v1 body and keep synthetic tests outside production processing.
2. Insert one inbox row under a unique key covering the configured tenant, receiving workflow, `origin_id` and `event_id`. Record any processing job atomically with that insert. A verified duplicate should acknowledge the existing receipt. Compare the immutable content on duplicates and flag inconsistencies. Manual replay changes the `replay` flag.
3. Commit before acknowledging. For a webhook return a small 2xx response such as 204. The sender limits responses to 16 KiB, follows no redirects and has a five-second attempt budget. HTTP 408, 429 and 5xx can be retried. A timeout can occur after the original receipt committed.
4. Apply the business effect once under a stable business key. Reconcile downstream processing independently. A webhook 2xx or broker acknowledgement does not prove a warehouse transaction committed.

Retries can repeat the same event with `replay = false`. Manual replay sets `replay = true` and keeps the event and delivery IDs. Keep deduplication evidence for at least the sender's 24-hour retry window plus any downstream queue and recovery interval. A replay requires an active output, matching revision, current permission, a failed non-test delivery, a retained body, fewer than 20 attempts and an unexpired window. The management response exposes `body_retained` as a boolean. The server checks eligibility again. Body retention alone grants no permission.

## Offline contract checks

Run from a checkout with the Center dependencies installed. No database, signing key or receiver connection is needed. The checker reads one raw body from standard input and prints only a validation result. It checks duplicate fields, size, payload types, unsafe integer measurements, report identity and status, and distinct snapshot point IDs. It does not check signatures, grants or delivery outcomes.

```sh
export PYTHONPATH=.:apps/center/src:apps/shared/src
python tools/diagnostics/output_v1.py --check
python tools/diagnostics/output_v1.py --schema
python tools/diagnostics/output_v1.py --example alarm | python tools/diagnostics/output_v1.py
python tools/diagnostics/output_v1.py < receiver-body.json
```

The [schema](../apps/web/src/features/integrations/output-v1.schema.json) describes the structural contract. The [eight example bodies](../apps/web/src/features/integrations/output-v1.examples.json) are also used in Preview. The [contract test](../apps/center/tests/contracts/test_output_v1.py) compares compact JSON with the actual producer bytes before encryption. The [wire models](../apps/center/src/factorix/application/integration_outputs/wire_v1.py), [transport](../apps/center/src/factorix/application/integration_outputs/transport.py) and [worker](../apps/center/src/factorix/application/integration_outputs/worker.py) define the implementation boundaries.

## Exercise a local Python receiver

Run `python tools/examples/output_v1_receiver.py` with the same environment as the contract checker. The [example receiver](../tools/examples/output_v1_receiver.py) creates a temporary signing key and an in-memory SQLite inbox. It opens no listener. The simulated sender uses FactoriX’s actual webhook header builder.

```text
ACCEPTED
DUPLICATE
DUPLICATE
IGNORED_TEST
Inbox rows 1
```

The first snapshot represents a commit followed by a lost HTTP response. The second call is an automatic retry. The third call is a newly signed manual replay. The fourth is a synthetic connectivity test. The [receiver tests](../apps/center/tests/contracts/test_output_receiver.py) also reopen a file-backed inbox and cover conflicting content, duplicate headers, altered body bytes, a read-only database and clock skew.

The example uses Python’s standard `hmac`, `hashlib` and `sqlite3` libraries and calls the same Pydantic contract checker as the CLI. The receive path permits legacy integer alarm values and keeps the exact original bytes. It checks a 60-second window in either direction as a local example policy. Configure the window for your own clock discipline. Pass the unmodified body and all individual header pairs, including duplicates. Configure the account and signing key on the receiver. Limit the incoming body before buffering it.

In a real endpoint, send 204 after an accepted or verified duplicate transaction commits. Keep tests outside production effects. Treat an identity conflict as a reconciliation issue. On a temporary database failure, return a retryable failure such as 503 without exception details. Protect stored payloads and define your own retention. The sample exercises a single receiving workflow using a dedicated connection. It does not implement HTTPS termination, secret distribution, machine mapping, downstream processing or high availability.

The signature comparison uses [Python hmac.compare_digest](https://docs.python.org/3.12/library/hmac.html#hmac.compare_digest). The inbox uses a [SQLite uniqueness conflict handler](https://www.sqlite.org/lang_upsert.html) in an explicit transaction. A broker can send PUBACK before a downstream subscriber has acted. [MQTT 3.1.1, section 4.3.2](https://docs.oasis-open.org/mqtt/mqtt/v3.1.1/os/mqtt-v3.1.1-os.html)

### Outage behavior

A waiting synthetic retry has its own deadline and cannot delay a due live event. A ready test takes priority, and an in-flight attempt fences both queues. Live events retain their relative ordering. The webhook sender understands delay seconds and HTTP dates in `Retry-After` for 408, 429 and 5xx, with the existing FactoriX cap of five minutes per retry. This is a per-delivery policy and does not enforce a receiver-wide quota. [HTTP Semantics, section 10.2.3](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3) [429 Too Many Requests](https://www.rfc-editor.org/rfc/rfc6585.html#section-4)

A replacement MQTT QoS 1 snapshot inherits the current transport backoff. During an outage, a short sampling interval can defer further readings to the retry deadline. Intermediate snapshots may be skipped. A replacement has its own ID and attempt count. A successful publish ends the run of superseded retries. An explicit broker refusal is recorded separately from a retryable unavailable broker. The sender still needs the broker and subscriber to recover independently.

### Correct a configuration error

For an active periodic or change output, a live connection rejection, invalid configuration, TLS rejection, MQTT input topic overlap, denied destination or HTTP 401/403 delays **new sampling** for at least five minutes. A longer configured sampling interval remains in force. Check **Outputs → Details** for the next sample check as of the last refresh and **Deliveries** for individual attempts. The next sample check does not guarantee a send. Change detection and authorization still apply.

Correct the receiver or network policy first. Send test and eligible manual replay remain available during the delay. A successful manual check can end this specific wait and allow live sampling to resume immediately on an active output. A failed test cannot shorten the wait. Normal cadence, paused and draft outputs, and alarm or report event delivery do not acquire this configuration delay. Reactivating a paused output starts a new schedule and can cancel pending snapshots, so review its queue first.
