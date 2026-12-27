"""Applied receipt evidence for a complete replica history window, independent of the UI cursor."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from factorix.modules.history_budget import MAX_ROWS
from factorix.modules.storage_bindings import split_field_path


def window_params(
    tenant: UUID, permitted: list[dict[str, Any]], modes: tuple[str, ...], start: datetime, end: datetime,
) -> dict[str, Any]:
    """Only grant-checked paths can participate in matching a receipt."""
    if "model_snapshot" in modes:
        permitted = [
            {**item, "paths": [split_field_path(path) for path in item["fields"] if path]}
            for item in permitted
        ]
    return {
        "tid": tenant, "permitted": json.dumps(permitted), "hm": modes[0], "other_mode": modes[-1],
        "fts": start, "tts": end, "row_limit": MAX_ROWS + 1,
    }


# Budget the journal BEFORE touching the inbox. Never use a prefix as a sample
# of the requested window. The lateral lookup uses the unique event index, not
# a scan by generation. Attach fields once per source, not to each journal row.
WINDOW_EVIDENCE = """
    WITH permitted AS MATERIALIZED (
        SELECT a.*, COALESCE(ep.current_epoch, 1) AS epoch
        FROM jsonb_to_recordset(CAST(:permitted AS jsonb))
             AS a(mapped uuid, origin uuid, otid uuid, source uuid, fields jsonb, paths jsonb)
        LEFT JOIN replica_origin_epochs ep ON ep.tenant_id=:tid
          AND ep.origin_installation_id=a.origin AND ep.origin_tenant_id=a.otid
    ), journal AS MATERIALIZED (
        SELECT p.mapped, history.*
        FROM permitted p CROSS JOIN LATERAL (
            SELECT h.event_key, h.content_hash, h.event_time, h.stream_kind
            FROM replica_history_records h
            WHERE h.tenant_id=:tid AND h.mapped_source_id=p.mapped
              AND h.origin_installation_id=p.origin AND h.origin_epoch=p.epoch
              AND (h.stream_kind=:hm OR h.stream_kind=:other_mode)
              AND h.event_time >= :fts AND h.event_time < :tts
            LIMIT :row_limit
        ) history
        LIMIT :row_limit
    ), budget AS (
        SELECT count(*) >= :row_limit AS exceeded FROM journal
    ), matched AS MATERIALIZED (
        SELECT p.mapped, p.epoch, h.stream_kind, h.event_time, receipt.stream_generation
        FROM journal h JOIN permitted p USING (mapped)
        CROSS JOIN LATERAL (
            SELECT e.stream_generation FROM replication_inbox e
            WHERE e.tenant_id=:tid AND e.origin_installation_id=p.origin
              AND e.stream_kind=h.stream_kind AND e.event_key=h.event_key
              AND e.origin_tenant_id=p.otid AND e.origin_source_id=p.source
              AND e.source_epoch=p.epoch AND e.state='APPLIED' AND e.content_hash=h.content_hash
              AND CASE h.stream_kind
                WHEN 'model_recorded' THEN e.source_kind='model'
                  AND jsonb_exists(p.fields, e.payload_json #>> '{source,field_path}')
                  AND ((e.payload_json #>> '{value,model_field_path}') IS NULL
                       OR e.payload_json #>> '{value,model_field_path}' = e.payload_json #>> '{source,field_path}')
                WHEN 'model_snapshot' THEN e.source_kind='model' AND EXISTS (
                    SELECT 1 FROM jsonb_array_elements(p.paths) AS field(parts)
                    WHERE CASE
                      WHEN jsonb_typeof(e.payload_json->'value')='string' THEN
                        CASE WHEN pg_input_is_valid(e.payload_json->>'value','jsonb')
                             THEN CAST(e.payload_json->>'value' AS jsonb) END
                      ELSE e.payload_json->'value'
                    END #> ARRAY(SELECT jsonb_array_elements_text(field.parts)) IS NOT NULL
                )
                ELSE e.source_kind='signal'
              END
            LIMIT 1
        ) receipt
        WHERE NOT (SELECT exceeded FROM budget)
    )
"""

HISTORY_WITNESSES = WINDOW_EVIDENCE + """
    SELECT m.stream_kind AS stream, m.stream_generation, count(m.stream_generation) AS observed,
           b.exceeded, p.epoch
    FROM budget b CROSS JOIN permitted p
    LEFT JOIN matched m ON m.mapped=p.mapped
    GROUP BY b.exceeded, p.epoch, m.stream_kind, m.stream_generation
"""

# A receipt identifies the logical field even when the physical column has
# another name. Only return scope comparisons, never a sibling's path or value.
RECORDED_SCOPE = """
    SELECT k.event_key, k.stamp,
           i.origin_source_id=:source AND i.origin_tenant_id=:otid AND i.source_kind='model'
           AND i.source_epoch=:epoch AND i.state='APPLIED'
           AND EXISTS (
              SELECT 1 FROM replica_history_records h
              WHERE h.tenant_id=:tid AND h.mapped_source_id=:mapped AND h.origin_installation_id=:origin
                AND h.stream_kind='model_recorded' AND h.event_key=k.event_key AND h.event_time=k.stamp
                AND h.origin_epoch=:epoch AND h.content_hash=i.content_hash
           )
           AND i.payload_json #>> '{source,field_path}'=:path
           AND ((i.payload_json #>> '{value,model_field_path}') IS NULL
                OR i.payload_json #>> '{value,model_field_path}'=:path) AS exact
    FROM unnest(CAST(:keys AS text[]), CAST(:times AS timestamptz[])) AS k(event_key, stamp)
    CROSS JOIN LATERAL (
        SELECT * FROM replication_inbox r WHERE r.tenant_id=:tid AND r.origin_installation_id=:origin
          AND r.stream_kind='model_recorded' AND r.event_key=k.event_key
        LIMIT 1
    ) i
"""
