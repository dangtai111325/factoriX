"""Retain intermediate live samples for enabled rules inside the ingest commit."""

from itertools import chain
import json


async def capture(conn, tenant, latest, prior, committed):
    if not committed:
        return
    interested = await conn.fetch(
        """SELECT DISTINCT source_id FROM alarm_rules WHERE tenant_id=$1
        AND enabled AND source_kind='signal' AND source_id=ANY($2::uuid[])""",
        tenant,
        list(committed),
    )
    required = {r["source_id"] for r in interested}
    if not required:
        return
    payload = []
    for newest in latest:
        sid = newest["signal_id"]
        if sid not in required:
            continue
        from factorix.application.ingestion.latest_state import _latest_key

        floor = committed[sid].get("_alarm_previous_key")
        for row in chain(prior.get(sid, ()), (newest,)):
            # Replayed, test and synthetic values never drive an owner's live incident lifecycle.
            if str(row.get("origin")) != "LIVE" or (floor is not None and _latest_key(row) <= floor):
                continue
            value = row.get("value")
            if not isinstance(value, (bool, int, float, str)) or (isinstance(value, str) and len(value) > 4096):
                value = None
            payload.append(
                {
                    "sid": str(sid),
                    "epoch": row["data_epoch"],
                    "event": str(row.get("event_uid") or row["observation_id"])[:256],
                    "source_at": row["event_time"].isoformat(),
                    "received_at": row["received_time"].isoformat(),
                    # This private queue used to contain only scalar JSON. Keep
                    # scalar rows readable and carry the sequence durably for
                    # sequenced observations without altering their event UID.
                    "value": value if row.get("source_sequence") is None else {
                        "version": 1, "sequence": row["source_sequence"], "value": value,
                    },
                    "quality": row["quality"],
                }
            )
    if payload:
        # The latest-state transaction can use asynchronous WAL, including
        # the fallback without an outbox. Alarm evidence must survive its ACK.
        await conn.execute("SET LOCAL synchronous_commit = on")
        await conn.execute(
            """INSERT INTO alarm_pending_samples(tenant_id,rule_id,rule_revision,epoch,event_id,
                    source_at,received_at,value_json,quality)
            SELECT r.tenant_id,r.id,r.revision,x.epoch,x.event,x.source_at,x.received_at,x.value,x.quality
              FROM jsonb_to_recordset($2::jsonb) x(sid uuid,epoch bigint,event text,source_at timestamptz,
                    received_at timestamptz,value jsonb,quality text)
              JOIN alarm_rules r ON r.tenant_id=$1 AND r.enabled AND r.source_kind='signal' AND r.source_id=x.sid
             WHERE x.received_at >= r.updated_at
            ON CONFLICT DO NOTHING""",
            tenant,
            json.dumps(payload),
        )
