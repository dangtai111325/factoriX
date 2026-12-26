# Owner alarm rules, incidents, acknowledgements and replicated events

Rule authoring, preview and revision history at the owner, signal capture and evaluation, incident clear/ACK lifecycle, owner-aware replication and optional event destinations. Public alarm reads intersect the app and source grants.

## Investigating a change

Check the rule owner, revision, source quality, condition and timing before interpreting a transition. ACK and return to normal are separate incident events. Check exact rule scope when routing an event to a destination.

The bell and Alarm summary widget use the same scoped counts. A rule remains tied to the installation, source and epoch. Verify fresh evidence after an epoch change before treating old observations as current.

## Source

- [alarms.py](../../../apps/center/src/factorix/transport/http/routers/alarms.py)
- [evaluator.py](../../../apps/center/src/factorix/application/alarms/evaluator.py)
- [worker.py](../../../apps/center/src/factorix/application/alarms/worker.py)
- [replication.py](../../../apps/center/src/factorix/application/alarms/replication.py)
- [AlarmPage.tsx](../../../apps/web/src/features/alarms/AlarmPage.tsx)

## Tests

- [test_alarm_evaluator.py](../../../apps/center/tests/unit/test_alarm_evaluator.py)
- [test_fleet_optional_transfer.py](../../../apps/center/tests/unit/test_fleet_optional_transfer.py)
- [test_alarm_lifecycle.py](../../../apps/center/tests/integration/test_alarm_lifecycle.py)\n- [test_alarm_counts.py](../../../apps/center/tests/integration/test_alarm_counts.py)
- [alarmRuleModel.test.ts](../../../apps/web/tests/alarmRuleModel.test.ts)

## Evidence boundary

A replicated incident retains its owner. Investigate owner-side event history before interpreting a delayed Center copy.

[Edge–Center acceptance runbook](../../runbooks/edge-center-acceptance.md) · [Verification runbook](../../runbooks/verification.md)

The sidebar offers Active Alarms and Alarm Rules. Open Alarm History from Active Alarms. The history URL and incident links remain directly accessible under the same read permission.
