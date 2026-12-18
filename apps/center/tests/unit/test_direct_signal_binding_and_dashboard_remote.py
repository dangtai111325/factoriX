"""Pure-logic regression tests for direct Signal storage binding type compatibility and
read-only remote dashboard analysis (no database / network needed)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from factorix.application.dashboards import remote
from factorix.application.dashboards.documents import default_document
from factorix.modules import storage_bindings as SB


def test_signal_type_aliases_and_timestamp_binding_are_accepted() -> None:
    svc = SB.StorageBindingService()
    # Collector/Edge aliases normalize to the same compatibility class.
    assert SB.normalize_source_type("float32") == "float64"
    assert SB.normalize_source_type("Double") == "float64"
    assert SB.normalize_source_type("boolean") == "bool"
    assert SB.normalize_source_type("int32") == "int64"
    for source_type, target in (
        ("float64", "DOUBLE"),
        ("float32", "DOUBLE"),
        ("double", "FLOAT"),
        ("bool", "BOOL"),
        ("boolean", "TINYINT"),
        ("string", "VARCHAR(64)"),
        ("timestamp", "TIMESTAMP"),
        ("datetime", "BIGINT"),
        ("int64", "DOUBLE"),
    ):
        ok, message = svc.validate_binding("signal", source_type, target)
        assert ok is True, f"{source_type} -> {target}: {message}"
    ok, message = svc.validate_binding("signal", "timestamp", "DOUBLE")
    assert ok is False and message and "incompatible" in message.lower()


def test_effective_link_status_uses_heartbeat_and_terminal_states() -> None:
    now = datetime.now(timezone.utc)
    fresh = {"link_status": "ONLINE", "last_seen_at": now - timedelta(seconds=5)}
    stale = {"link_status": "ONLINE", "last_seen_at": now - timedelta(seconds=60)}
    never = {"link_status": "ONLINE", "last_seen_at": None}
    revoked = {"link_status": "OFFLINE", "last_seen_at": now}
    assert remote.effective_link_status(fresh, now=now) == "ONLINE"
    assert remote.effective_link_status(stale, now=now) == "OFFLINE"
    assert remote.effective_link_status(never, now=now) == "OFFLINE"
    assert remote.effective_link_status(revoked, now=now) == "OFFLINE"
    assert remote.effective_link_status({"link_status": "PAIRING", "last_seen_at": None}, now=now) == "PAIRING"


def test_remote_provenance_is_read_only_edge_mirror() -> None:
    now = datetime.now(timezone.utc)
    origin = str(uuid4())
    prov = remote.remote_provenance(
        {
            "origin_installation_id": origin,
            "origin_label": "Plant Edge A",
            "fleet_installation_id": str(uuid4()),
            "link_status": "ONLINE",
            "last_seen_at": now - timedelta(seconds=2),
        },
        now=now,
    )
    assert prov["owner_kind"] == "EDGE_MIRROR"
    assert prov["origin_installation_id"] == origin
    assert prov["origin_label"] == "Plant Edge A"
    assert prov["link_status"] == "ONLINE"
    assert prov["read_only"] is True
    assert "read-only" in prov["note"].lower()


def test_rewrite_uuid_refs_maps_nested_strings_only() -> None:
    edge_id, center_id = str(uuid4()), str(uuid4())
    id_map = {edge_id.lower(): center_id.lower()}
    node = {
        "settings": {"site_id": edge_id.upper()},
        "variables": [{"source": {"kind": "signal", "signal_id": edge_id}}],
        "widgets": [{"id": "w1", "binding": {"source": {"signal_id": edge_id}}, "other": 5}],
    }
    rewritten = remote.rewrite_uuid_refs(node, id_map)
    assert rewritten["settings"]["site_id"] == center_id.lower()
    assert rewritten["variables"][0]["source"]["signal_id"] == center_id.lower()
    assert rewritten["widgets"][0]["binding"]["source"]["signal_id"] == center_id.lower()
    assert rewritten["widgets"][0]["other"] == 5


def test_analyze_remote_document_metadata_only_when_missing_or_unsupported() -> None:
    missing = remote.analyze_remote_document(None)
    assert missing["metadata_only"] is True and missing["document"] is None
    assert missing["capability"] == "metadata_only"
    assert missing["capability_reason"] == "DOCUMENT_UNAVAILABLE"
    assert remote.analyze_remote_document({})["capability_reason"] == "DOCUMENT_UNAVAILABLE"

    corrupt = remote.analyze_remote_document({"schema_version": 99, "widgets": "not-a-list"})
    assert corrupt["metadata_only"] is True and corrupt["document"] is None
    assert corrupt["capability_reason"] == "DOCUMENT_UNSUPPORTED"
    assert corrupt["issues"]


def test_analyze_remote_document_valid_is_read_only_viewer() -> None:
    doc = default_document()
    out = remote.analyze_remote_document(doc)
    assert out["metadata_only"] is False
    assert out["capability"] == "read_only_viewer"
    assert out["capability_reason"] is None
    assert isinstance(out["document"], dict)
    assert out["document"]["schema_version"] == doc["schema_version"]
    assert out["document"] is not doc  # validated copy, never the stored mutable object


def test_remote_origin_references_never_fall_through_to_local_sources(monkeypatch):
    origin, mapped = str(uuid4()), str(uuid4())
    doc = {"widgets": [{"bindings": [{"source": {"kind": "signal", "signal_id": origin}}]}], "variables": []}
    def fake_analysis(raw, id_map=None):
        return {"document": remote.rewrite_uuid_refs(raw, id_map or {}), "metadata_only": False}
    monkeypatch.setattr(remote, "analyze_remote_document", fake_analysis)
    denied = remote.scoped_remote_analysis(doc, {})
    assert denied["metadata_only"] and denied["document"] is None
    assert denied["capability_reason"] == "ORIGIN_BINDINGS_UNAVAILABLE"
    allowed = remote.scoped_remote_analysis(doc, {origin: mapped})
    assert allowed["document"]["widgets"][0]["bindings"][0]["source"]["signal_id"] == mapped
    assert remote.scoped_remote_analysis({"variables": [{"id": "resource"}]}, {})["metadata_only"]
