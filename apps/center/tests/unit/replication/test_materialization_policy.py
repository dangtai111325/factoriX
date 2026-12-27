"""Pure materializer admission, without SQL, TD calls or transport state."""

from uuid import uuid4

import pytest

from factorix.application.replication.materialization_policy import policy_disposition, source_disposition


@pytest.mark.parametrize(("override", "expected"), [
    ({"source_epoch": 1, "mapping_conflict": True}, ("FENCED", "EPOCH_FENCED")),
    ({"source_epoch": 3, "mapped_id": None}, ("WAITING_METADATA", "EPOCH_PENDING")),
    ({"mapped_id": None}, ("WAITING_METADATA", "UNKNOWN_SOURCE_METADATA")),
    ({"mapping_conflict": True, "source_kind": "storage"}, ("QUARANTINED", "MAPPING_ORIGIN_CONFLICT")),
    ({"source_kind": "storage"}, ("POLICY_EXCLUDED", "SOURCE_NOT_AUTHORIZED")),
    ({"metadata": None}, ("WAITING_METADATA", "UNKNOWN_SOURCE_METADATA")),
    ({"metadata": {"retired": True}}, ("POLICY_EXCLUDED", "SOURCE_RETIRED")),
    ({"metadata": {"project_exists": True, "status": "ACTIVE"}}, ("POLICY_EXCLUDED", "SOURCE_NOT_AUTHORIZED")),
    ({"metadata": {"project_exists": True, "status": "ARCHIVED"}}, ("POLICY_EXCLUDED", "SOURCE_RETIRED")),
])
def test_source_disposition_precedence(override, expected):
    candidate = dict(source_epoch=2, active_epoch=2, mapped_id=uuid4(), mapping_conflict=False, source_kind="signal",
                     metadata={"project_exists": True, "status": "ACTIVE", "accessible": True})
    assert source_disposition(**candidate) is None
    result = source_disposition(**{**candidate, **override})
    assert (result.action, result.reason) == expected


def test_policy_rechecks_each_attempt_and_rejects_incomplete_ancestry():
    child, parent, root = uuid4(), uuid4(), uuid4()
    resources = {child: dict(origin_id=uuid4(), status="ACTIVE", accessible=True, mapped_parent_id=parent),
                 parent: dict(origin_id=root, status="ACTIVE", accessible=True, mapped_parent_id=None)}
    request = dict(mapped_resource_id=child, resources=resources, source_kind="signal", source_id=uuid4(),
                   stream_kind="signal_operational", payload={}, export_scope={"mode": "ALL"}, policy=None)
    assert policy_disposition(**request).action == "APPLY"
    narrowed = {"mode": "ALL", "denied_resource_ids": [str(root)]}
    for scope in (None, narrowed):
        result = policy_disposition(**{**request, "export_scope": scope})
        assert (result.action, result.reason) == ("POLICY_EXCLUDED", "POLICY_DENIED")
    resources[parent]["mapped_parent_id"] = child
    assert policy_disposition(**request).reason == "SOURCE_NOT_AUTHORIZED"
    resources[parent]["status"] = "ARCHIVED"
    assert policy_disposition(**request).reason == "SOURCE_RETIRED"
    del resources[parent]
    assert policy_disposition(**request).reason == "SOURCE_NOT_AUTHORIZED"
