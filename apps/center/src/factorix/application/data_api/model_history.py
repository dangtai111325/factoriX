"""Verify retained model snapshots against the evaluation transaction before projecting one field."""
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from factorix.application.data_api.history_contracts import HistoryPoint
from factorix.application.data_api.model_contracts import _body
from factorix.domain.quality import Quality
from factorix.modules.common import fetch_all
from factorix.modules.storage_bindings import extract_field
from factorix.platform.errors import AppError


async def model_snapshot_points(provider, tenant_id: UUID, target: dict, start: datetime, end: datetime,
                                limit: int, *, session, after_ts_us=None, newest=False) -> list[HistoryPoint]:
    if target["replica"] or start < target["valid_from"] or not 1 <= limit <= 1001:
        raise AppError(422, "HISTORY_UNAVAILABLE", "No verified snapshot coverage for this window.")
    order = "DESC" if newest else "ASC"
    rows = await fetch_all(session, f"""
        SELECT sampled_at, evaluation_id, body_digest, field_outcomes -> CAST(:path AS text) AS outcome
          FROM integration_model_receipts WHERE tenant_id=:tenant AND model_id=:model
           AND evaluation_epoch=:epoch AND schema_revision=:revision AND sampled_at>=:start AND sampled_at<:end
           AND (CAST(:after AS bigint) IS NULL OR sampled_at > TIMESTAMPTZ 'epoch' + CAST(:after AS bigint) * interval '1 microsecond')
         ORDER BY sampled_at {order} LIMIT :limit
    """, {"tenant": tenant_id, "model": target["model_id"], "epoch": target["epoch"], "revision": target["schema_revision"],
          "path": target["field_path"], "start": start, "end": end, "after": after_ts_us, "limit": limit})
    if not rows:
        return []
    samples = await provider.snapshots_at(tenant_id, target["model_id"], [row["sampled_at"] for row in rows],
                                          epoch=target["epoch"])
    source = {s.sampled_at: s for s in samples if s.data_epoch == target["epoch"] and s.group_id == target["model_id"]}
    points = []
    for row in rows:
        sample = source.get(row["sampled_at"])
        if sample is None or sha256(sample.body.encode("utf-8")).digest() != bytes(row["body_digest"]):
            raise AppError(503, "HISTORY_UNAVAILABLE", "The snapshot does not match its committed evaluation.")
        found, value = extract_field(_body(sample.body), target["field_path"])
        outcome = row["outcome"] or {}
        try:
            quality = Quality(outcome.get("quality"))
        except ValueError:
            quality = Quality.BAD
        if not found:
            quality = Quality.BAD
        points.append(HistoryPoint(id=str(row["evaluation_id"]), timestamp=sample.sampled_at,
                                   source_time=outcome.get("source_time"), unit=target["unit"], quality=quality,
                                   value=value if quality == Quality.GOOD else None))
    return sorted(points, key=lambda point: point.timestamp)
