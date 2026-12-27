"""A resource filter must never select a different factory's model by display name."""
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.domain.rules import Catalog
from factorix.modules import data_models as models


@pytest.mark.asyncio
async def test_machine_filter_keeps_identity_when_names_and_codes_collide(monkeypatch):
    tenant = uuid4()
    model_ids = [uuid4() for _ in range(3)]
    machines = [uuid4() for _ in range(3)]
    sensor, removed = uuid4(), uuid4()
    now = datetime.now(UTC)
    rows = [dict(id=mid, display_name=f"Model {i}", description="", state="RUNNING", version=1,
                 sample_ms=1000, sampled_at=None, created_at=now, updated_at=now, error_count=None)
            for i, mid in enumerate(model_ids)]
    refs = [dict(model_id=mid, ref_kind="resource", ref_id=rid) for mid, rid in zip(model_ids, machines, strict=True)]
    refs[0].update(ref_kind="signal", ref_id=sensor)
    catalog = Catalog(
        [dict(id=rid, type_key="machine", code="EQ-407" if i < 2 else "RV 862",
              name="EQ 407" if i < 2 else str(removed)) for i, rid in enumerate(machines)],
        [dict(id=sensor, resource_id=machines[0], key="flow")],
    )
    lookup = AsyncMock(return_value=catalog)
    monkeypatch.setattr(models.E, "load_catalog", lookup)

    async def page(**query):
        monkeypatch.setattr(models, "fetch_all", AsyncMock(side_effect=[rows, refs, []]))
        return await models.model_page(None, tenant, **query)

    initial = await page(limit=1)
    assert len(initial["items"]) == 1 and len(initial["machine_options"]) == 3
    assert len(initial["machines"]) == 2  # plain legacy name list
    assert {item["id"] for item in initial["machine_options"]} == set(map(str, machines))
    lookup.assert_awaited_once_with(None, tenant, {sensor})
    for term in ("eq407", "EQ 407", "EQ-407", "eq_407"):
        assert (await page(q=term))["matched"] == 2
    assert (await page(q="rv-862"))["matched"] == 1
    assert (await page(machine="EQ 407"))["matched"] == 2
    for i in range(2):
        filtered = await page(machine=str(machines[i]), q="eq407")
        assert [row["id"] for row in filtered["items"]] == [str(model_ids[i])]
    assert (await page(machine=str(removed)))["matched"] == 0
    assert (await page(q="___"))["matched"] == 0
