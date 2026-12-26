"""Bind published field references to the immutable, installation-scoped point known at publication."""
from typing import NamedTuple
from uuid import UUID

from factorix.application.dashboards.documents import iter_bindings
from factorix.modules.common import fetch_all
from factorix.platform.errors import AppError


class FieldIdentity(NamedTuple):
    point_id: str
    field_id: str
    replica: bool
    path: str

    def matches(self, source):
        if self.field_id != source.get("field_id"):
            return False
        # An Edge-owned model has identical serving and origin field IDs. Only a
        # real replica of that exact field may translate its original serving ID.
        return self.point_id == source.get("point_id") or (
            self.replica and self.field_id == source.get("point_id")
        )


def field_ref(source):
    return (source["model_id"], source["field_path"], source.get("field_id"))


async def current_field_points(session, tenant, sources, *, lock=False):
    refs = list(dict.fromkeys(field_ref(src) for src in sources if src["kind"] == "model_field"))
    if not refs:
        return {}
    rows = await fetch_all(session, """
        SELECT b.model_id, b.path AS requested_path, b.field_id AS requested_field,
               f.field_path, f.point_id, f.field_id, f.replica
          FROM unnest(CAST(:models AS uuid[]), CAST(:paths AS text[]), CAST(:fields AS uuid[]))
               AS b(model_id, path, field_id)
          JOIN integration_model_fields f ON f.model_id=b.model_id AND (
               (b.field_id IS NULL AND f.field_path=b.path) OR f.field_id=b.field_id)
         WHERE f.tenant_id=:tenant AND f.active
    """ + (" FOR SHARE OF f" if lock else ""), {
        "tenant": tenant,
        "models": [UUID(model) for model, _, _ in refs],
        "paths": [path for _, path, _ in refs],
        "fields": [UUID(field) if field else None for _, _, field in refs],
    })
    mapping = {}
    for row in rows:
        key = (str(row["model_id"]), row["requested_path"], str(row["requested_field"]) if row["requested_field"] else None)
        mapping[key] = None if key in mapping else FieldIdentity(
            str(row["point_id"]), str(row["field_id"]), row["replica"], row["field_path"])
    return mapping


async def pin_published_fields(session, tenant, document):
    sources = [binding["source"] for _,binding in iter_bindings(document) if binding["source"]["kind"] == "model_field"]
    points = await current_field_points(session, tenant, sources, lock=True)
    for src in sources:
        point = points.get(field_ref(src))
        if src.get("point_id") and (point is None or not point.matches(src)):
            raise AppError(409, "SOURCE_IDENTITY_CHANGED", "A dashboard field was replaced. Select its current source before publishing.")
        if point:
            src["point_id"], src["field_id"], src["field_path"] = point.point_id, point.field_id, point.path
