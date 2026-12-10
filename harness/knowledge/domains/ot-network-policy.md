# OT endpoint allowlist and SSRF checks

The allowlist that decides which network endpoints may be contacted at all. It is a security boundary in front of every OT socket, not a hint.

## What it owns

- Endpoint parsing and normalisation from connection configuration.
- The assertion used before a connection is created.
- Host resolution checks that stop a permitted name from resolving to a forbidden address.

## Entry points

- [apps/center/src/factorix/domain/network.py](../../../apps/center/src/factorix/domain/network.py)
- [apps/acquisition/src/factorix_acquisition/config_provider.py](../../../apps/acquisition/src/factorix_acquisition/config_provider.py)

## Where the data lives

- The allowlist itself is part of the Center configuration snapshot; this domain only enforces it.
- Violations are errors, not retries.

## How to verify

- [apps/center/tests/unit/test_domain.py](../../../apps/center/tests/unit/test_domain.py)
- [apps/acquisition/tests/unit/test_acq_time_network_http.py](../../../apps/acquisition/tests/unit/test_acq_time_network_http.py)

## Related flows

- `start-collecting` — Start collecting: an operator config change becomes running acquisition jobs
- `center-ot-egress` — Center-owned OT configuration reaching a device: allowlist, secret, failure attribution

## Invariants that hold here

- `ot-allowlist-before-socket` — No OT socket is opened without an allowlist match

## Gotchas

- Assert at creation time, not after connect. A refused endpoint must never receive a packet.
- Do not add a bypass for commissioning or tests; the tests inject a policy instead.
