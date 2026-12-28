"""Compatibility floor for the v1 Latest batch schema and its ordinary wire response."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from factorix.application.data_api.contracts_v1 import LatestBatch, LatestValue
from factorix.application.integration_access import Principal
from factorix.transport.http import data_api_v1 as api


def test_public_discriminators_are_required_on_every_mapped_variant():
    schema = api.public_schema()
    registry = schema["components"]["schemas"]

    def discriminators(node):
        if isinstance(node, dict):
            if "discriminator" in node:
                yield node["discriminator"]
            for value in node.values():
                yield from discriminators(value)
        elif isinstance(node, list):
            for value in node:
                yield from discriminators(value)

    checked = set()
    for union in discriminators(schema):
        key = union["propertyName"]
        for tag, ref in union["mapping"].items():
            assert ref.startswith("#/components/schemas/")
            name = ref.rsplit("/", 1)[1]
            branch = registry[name]
            assert key in branch["required"]
            assert branch["properties"][key]["const"] == tag
            checked.add((name, key))
    assert {("AvailableItem", "status"), ("UnavailableItem", "status")} <= checked


def test_v1_consumer_decodes_batch_and_openapi_after_optional_addition(monkeypatch):
    ctx = api.Context(None, SimpleNamespace(), Principal(uuid4(),uuid4(),uuid4(),uuid4(),1))
    monkeypatch.setitem(api.public_api.dependency_overrides,api.authenticated,lambda:ctx)
    a,b,missing = [str(uuid4()) for _ in range(3)]
    now = datetime(2026,1,1,tzinfo=timezone.utc)
    sample = LatestValue(point_id=a,origin_id=str(ctx.principal.installation_id),value=0,unit="C",
                         quality="GOOD",freshness="FRESH",acquired_at=now,served_at=now,
                         age_ms=0,age_basis="acquired_at",usable=True,reason=None)
    boolean = sample.model_copy(update={"point_id":b,"value":False,"unit":None,"evaluation_id":str(uuid4())})

    async def latest(self, principal, request):
        return LatestBatch.from_visible(request,{a:sample,b:boolean})

    monkeypatch.setattr(api.PointReader,"latest",latest)
    with TestClient(api.public_api,base_url="https://testserver") as client:
        response = client.post("/points/latest",json={"point_ids":[a,b,missing,a]})
    assert response.status_code == 200
    data = response.json()
    schema = api.public_schema()
    operation = schema["paths"]["/points/latest"]["post"]
    response_schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    registry = schema["components"]["schemas"]

    def resolve(ref):
        assert ref.startswith("#/components/schemas/")
        return registry[ref.rsplit("/",1)[-1]]

    items = resolve(response_schema["$ref"])["properties"]["items"]["items"]
    assert items["discriminator"]["propertyName"] == "status"
    variants = {k:resolve(v) for k,v in items["discriminator"]["mapping"].items()}
    assert set(variants) == {"OK","NOT_AVAILABLE"}

    def consume(row):
        # Documented minimal fields used by a v1 consumer, independent of server model classes.
        if row["status"] == "NOT_AVAILABLE":
            return row["point_id"], row["status"]
        assert row["status"] == "OK" and type(row["usable"]) is bool
        return row["point_id"], row["quality"], row["usable"], type(row["value"]), row["value"]

    for row in data["items"]:
        declaration = variants[row["status"]]
        assert set(declaration.get("required", [])) <= row.keys()
        assert set(row) <= declaration["properties"].keys()
        assert consume({**row,"future_optional":42}) == consume(row)
        # An independent tolerant reader and a strict generated reader differ here.
        assert declaration["additionalProperties"] is False
        with pytest.raises(ValidationError) as error:
            LatestBatch.model_validate({"items": [{**row, "future_optional": 42}]})
        assert error.value.errors()[0]["type"] == "extra_forbidden"
        with pytest.raises(ValidationError) as error:
            LatestBatch.model_validate({"items": [{k: v for k, v in row.items() if k != "status"}]})
        assert error.value.errors()[0]["type"] == "union_tag_not_found"
    assert [consume(row) for row in data["items"]] == [
        (a,"GOOD",True,int,0),(b,"GOOD",True,bool,False),(missing,"NOT_AVAILABLE"),(a,"GOOD",True,int,0)]


def test_mirror_keeps_origin_field_and_requires_the_same_generation():
    from factorix.application.dashboards.field_identity import FieldIdentity
    from factorix.application.dashboards.remote import rewrite_uuid_refs

    field, mapped, model, local_model = (str(uuid4()) for _ in range(4))
    source = {"kind":"model_field","model_id":model,"field_path":"value","point_id":field,"field_id":field}
    translated = rewrite_uuid_refs(source,{model:local_model, field:str(uuid4())})
    assert translated == {**source, "model_id": local_model}
    assert FieldIdentity(mapped, field, replica=True, path="value").matches(translated)
    assert not FieldIdentity(mapped, field, replica=False, path="value").matches(translated)
    assert not FieldIdentity(mapped, str(uuid4()), replica=True, path="value").matches(translated)
    assert not FieldIdentity(mapped, field, replica=True, path="value").matches({**translated,"point_id":str(uuid4())})
