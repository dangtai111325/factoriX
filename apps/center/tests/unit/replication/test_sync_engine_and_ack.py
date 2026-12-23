"""Phase 4 Gate G4 tests: policy precedence, capture quota, dual ACK state machine, dedup, fairness, epoch isolation, and backfill."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from factorix.application.fleet.endpoint_policy import set_test_requester
from factorix.application.replication import capture as cap_mod
from factorix.application.replication import delivery as del_mod
from factorix.application.replication import (
    capture_records,
    confirm_prepared_records,
    create_backfill_job,
    handle_epoch_transition,
    ingest_replication_batch,
    query_ingest_acks,
    resolve_effective_mode,
    run_backfill_job_on_edge,
    run_center_materializer_cycle,
    run_edge_sender_cycle,
)
from factorix.application.replication.policy import validate_policy_payload
from factorix.platform.errors import AppError
from factorix.platform.security import encrypt_secret, new_fernet


async def _val(v: Any) -> Any:
    return v


def test_inherited_rules_follow_the_current_path_and_do_not_cache_grants() -> None:
    policy = {
        "origin_installation_id": "edge",
        "rules": [
            {"selector_kind": "edge", "selector_id": "edge", "mode": "LATEST"},
            {"selector_kind": "resource", "selector_id": "site", "mode": "LOCAL_ONLY"},
            {"selector_kind": "resource", "selector_id": "line", "mode": "FULL_HISTORY",
             "history_modes": ["model_recorded"]},
            {"selector_kind": "model", "selector_id": "model", "mode": "LATEST"},
            {"selector_kind": "field", "selector_id": "model", "field_path": "tank.level", "mode": "LOCAL_ONLY"},
        ],
    }
    scope = {"mode": "SELECTED", "resource_ids": ["site", "other"]}

    def resolve(path, model="sibling", field=None):
        return resolve_effective_mode(
            export_scope=scope, policy=policy, resource_id="machine", ancestor_resource_ids=path,
            source_kind="model", source_id=model, field_path=field,
        )

    path = ["line", "site"]
    mode, history = resolve(path)
    assert (mode, history) == ("FULL_HISTORY", ["model_recorded"])
    history.clear()
    assert resolve(path) == ("FULL_HISTORY", ["model_recorded"])
    assert resolve(["site", "line"]) == ("LOCAL_ONLY", [])
    assert resolve(["other"]) == ("LATEST", [])
    assert resolve(["line"]) == ("LOCAL_ONLY", [])
    assert resolve(path, "model") == ("LATEST", [])
    assert resolve(path, "model", "tank.level") == ("LOCAL_ONLY", [])
    scope["denied_resource_ids"] = ["site"]
    assert resolve(path, "model") == ("LOCAL_ONLY", [])


def test_policy_precedence_and_duplicate_tie_rejection() -> None:
    sig_id = str(uuid4())
    res_child = str(uuid4())
    res_parent = str(uuid4())
    policy = {
        "default_mode": "LATEST",
        "rules_json": [
            {"selector_kind": "resource", "selector_id": res_parent, "mode": "LOCAL_ONLY"},
            {"selector_kind": "resource", "selector_id": res_child, "mode": "FULL_HISTORY", "history_modes": ["signal_operational"]},
            {"selector_kind": "signal", "selector_id": sig_id, "mode": "LATEST"},
        ],
    }

    # Closest ancestor resource overrides parent
    mode1, h1 = resolve_effective_mode(
        export_scope={"mode": "ALL"},
        policy=policy,
        resource_id=res_child,
        ancestor_resource_ids=[res_parent],
        source_kind="signal",
        source_id=str(uuid4()),
    )
    assert mode1 == "FULL_HISTORY" and h1 == ["signal_operational"]

    # Signal rule overrides resource ancestor
    mode2, _ = resolve_effective_mode(
        export_scope={"mode": "ALL"},
        policy=policy,
        resource_id=res_child,
        ancestor_resource_ids=[res_parent],
        source_kind="signal",
        source_id=sig_id,
    )
    assert mode2 == "LATEST"

    # Local deny ALWAYS wins over FULL_HISTORY or LATEST rule
    mode3, _ = resolve_effective_mode(
        export_scope={"mode": "ALL", "denied_resource_ids": [res_parent]},
        policy=policy,
        resource_id=res_child,
        ancestor_resource_ids=[res_parent],
        source_kind="signal",
        source_id=sig_id,
    )
    assert mode3 == "LOCAL_ONLY"

    # Duplicate rule tie rejected explicitly
    with pytest.raises(AppError) as exc:
        validate_policy_payload(
            default_mode="LATEST",
            rules=[
                {"selector_kind": "signal", "selector_id": sig_id, "mode": "LATEST"},
                {"selector_kind": "signal", "selector_id": sig_id, "mode": "FULL_HISTORY"},
            ],
        )
    assert exc.value.status == 422 and exc.value.code == "DUPLICATE_POLICY_RULE"


async def test_capture_quota_gap_and_prepared_to_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id = uuid4()
    inst_id = uuid4()
    ptid = uuid4()
    sig_id = uuid4()

    db_state: dict[str, Any] = {
        "used_bytes": 0,
        "outbox": [],
        "seq": {},
        "gaps": [],
    }

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if "FROM peer_trust" in sql:
            return {"id": ptid, "peer_installation_id": uuid4(), "export_scope_json": {"mode": "ALL"}}
        if "FROM sync_policies" in sql:
            return {"default_mode": "FULL_HISTORY", "rules_json": [], "revision": 2}
        if "OCTET_LENGTH" in sql:
            return {"used_bytes": db_state["used_bytes"]}
        if "FROM replication_outbox" in sql and "event_key = :ek" in sql:
            return next((r for r in db_state["outbox"] if r["ek"] == params["ek"] and r["skind"] == params["skind"]), None)
        if "INSERT INTO replication_checkpoints" in sql:
            k = (params["skind"], params["sgen"])
            nxt = db_state["seq"].get(k, 1)
            db_state["seq"][k] = nxt + 1
            return {"assigned_seq": nxt}
        return None

    async def fake_execute(_s: Any, sql: str, params: dict[str, Any]) -> None:
        if "INSERT INTO replication_gap_ranges" in sql:
            db_state["gaps"].append(params)
        elif "INSERT INTO replication_outbox" in sql:
            db_state["outbox"].append({**params, "state": params["st"]})

    async def fake_fetch_all(_s: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "UPDATE replication_outbox" in sql and "SET state = 'READY'" in sql:
            out = []
            for r in db_state["outbox"]:
                if r["state"] == "PREPARED" and r["ek"] in params["keys"]:
                    r["state"] = "READY"
                    out.append({"id": r["id"]})
            return out
        return []

    monkeypatch.setattr(cap_mod, "get_profile", lambda _s: _val({"role": "EDGE", "installation_id": inst_id}))
    monkeypatch.setattr(cap_mod, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(cap_mod, "execute", fake_execute)
    monkeypatch.setattr(cap_mod, "fetch_all", fake_fetch_all)

    # 1. PREPARED capture transitions cleanly to READY on confirm_prepared_records
    res = await capture_records(
        SimpleNamespace(),  # type: ignore[arg-type]
        tenant_id=tenant_id,
        records=[{"stream_kind": "signal_operational", "source_kind": "signal", "source_id": sig_id, "event_key": "ev-1", "value": 42.5}],
        confirm_ready=False,
    )
    assert res["captured"] == 1 and db_state["outbox"][0]["state"] == "PREPARED"
    n = await confirm_prepared_records(SimpleNamespace(), tenant_id=tenant_id, event_keys=["ev-1"])  # type: ignore[arg-type]
    assert n == 1 and db_state["outbox"][0]["state"] == "READY"

    # 2. Exceeded quota logs SYNC_CAPACITY_EXCEEDED without raising/blocking local OT ingestion
    monkeypatch.setenv("FACTORIX_SYNC_QUOTA_MB", "1")
    db_state["used_bytes"] = 2 * 1024 * 1024
    res_q = await capture_records(
        SimpleNamespace(),  # type: ignore[arg-type]
        tenant_id=tenant_id,
        records=[{"stream_kind": "signal_operational", "source_kind": "signal", "source_id": sig_id, "event_key": "ev-2", "value": 43.0}],
    )
    assert res_q["quota_gaps"] == 1 and len(db_state["gaps"]) == 1
    assert db_state["gaps"][0]["reason"] == "SYNC_CAPACITY_EXCEEDED"

    # One duplicate at capacity is free. Only a prefix of this UTF-8 batch fits.
    record = dict(stream_kind="signal_operational", source_kind="signal", source_id=sig_id,
                  value_type="string", value="mét", event_time=datetime.now(timezone.utc))
    db_state["used_bytes"] = 0
    await capture_records(SimpleNamespace(), tenant_id=tenant_id, records=[dict(record, event_key="ev-2")])
    size = db_state["outbox"][-1]["pbytes"]
    assert size == len(db_state["outbox"][-1]["payload"].encode("utf-8"))
    db_state["used_bytes"] = 1024**2 - size
    batch = [dict(record, event_key=f"ev-{i}") for i in (2, 3, 4)]
    limited = await capture_records(SimpleNamespace(), tenant_id=tenant_id, records=batch, backfill=True)
    assert limited["captured"] == limited["deferred"] == limited["existing"] == 1
    assert not limited["quota_gaps"] and len(db_state["gaps"]) == 1
    assert [r["seq"] for r in db_state["outbox"]] == [1, 2, 3]
    db_state["used_bytes"] = 1024**2 - size + 1
    missing = await capture_records(SimpleNamespace(), tenant_id=tenant_id, records=batch)
    assert missing["quota_gaps"] == 1 and missing["captured"] == 0
    assert db_state["gaps"][-1]["cnt"] == 1
    db_state["used_bytes"] = 0
    await capture_records(SimpleNamespace(), tenant_id=tenant_id, records=batch)
    assert [r["seq"] for r in db_state["outbox"]] == [1, 2, 3, 4]


async def test_dual_ack_fairness_identity_conflict_latest_monotonicity_and_epoch_fence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")
    data_key = new_fernet.__globals__["Fernet"].generate_key().decode("ascii")
    settings_obj = SimpleNamespace(data_key=data_key, data_dir="/tmp")
    monkeypatch.setattr(del_mod, "get_settings", lambda: settings_obj)

    edge_inst = uuid4()
    edge_b_inst = uuid4()
    edge_tenant = uuid4()
    center_inst = uuid4()
    center_tenant = uuid4()
    ptid = uuid4()
    sig_origin = uuid4()
    sig_center = uuid4()
    sig_b_center = uuid4()
    sgen_live = uuid4()
    sgen_hist = uuid4()
    tok = "secret-machine-token"
    now = datetime.now(timezone.utc)

    store: dict[str, Any] = {
        "trust": {
            "id": ptid,
            "tenant_id": edge_tenant,
            "direction": "EDGE_TO_CENTER",
            "peer_installation_id": center_inst,
            "peer_endpoint": "https://127.0.0.1:8443",
            "peer_tls_fingerprint": "c" * 64,
            "encrypted_token": encrypt_secret(data_key, tok),
            "sync_paused": False,
            "state": "ACTIVE",
        },
        "outbox": [
            {
                "id": uuid4(),
                "tenant_id": edge_tenant,
                "peer_trust_id": ptid,
                "stream_kind": "latest_signal",
                "stream_generation": sgen_live,
                "seq": 1,
                "source_kind": "signal",
                "source_id": sig_origin,
                "source_epoch": 1,
                "event_key": "live-new",
                "metadata_revision": 1,
                "policy_revision": 1,
                "payload_json": (p_live := {"protocol_version": 1, "event_time": (now - timedelta(seconds=5)).isoformat(), "quality": "GOOD", "value": 99.0, "data_type": "float64"}),
                "content_hash": __import__("factorix.application.replication.catalog_export", fromlist=["canonical_hash"]).canonical_hash(p_live),
                "state": "READY",
                "attempt_count": 0,
                "next_attempt_at": None,
                "receipt_at": None,
            },
            {
                "id": uuid4(),
                "tenant_id": edge_tenant,
                "peer_trust_id": ptid,
                "stream_kind": "signal_operational",
                "stream_generation": sgen_hist,
                "seq": 1,
                "source_kind": "signal",
                "source_id": sig_origin,
                "source_epoch": 1,
                "event_key": "hist-old",
                "metadata_revision": 1,
                "policy_revision": 1,
                "payload_json": (p_hist := {"protocol_version": 1, "event_time": (now - timedelta(hours=2)).isoformat(), "quality": "UNCERTAIN", "value": 12.0, "data_type": "float64"}),
                "content_hash": __import__("factorix.application.replication.catalog_export", fromlist=["canonical_hash"]).canonical_hash(p_hist),
                "state": "READY",
                "attempt_count": 0,
                "next_attempt_at": None,
                "receipt_at": None,
            },
        ],
        "inbox": [],
        "ckpts": {},
        "epochs": {},
        "latest": {
            str(sig_b_center): {"origin_installation_id": edge_b_inst, "origin_epoch": 1, "event_time": now, "value": 7.0, "source_quality": "GOOD"}
        },
        "history": {},
    }

    class FakeSession:
        def __init__(self, role: str) -> None:
            self.role = role

        async def commit(self) -> None:
            return None

    async def fake_fetch_one(s: FakeSession, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if "UPDATE replication_outbox" in sql and "RETURNING stream_kind" in sql:
            for row in store["outbox"]:
                if row["id"] != params["id"]:
                    continue
                if "ltok" in params and (row["state"] != "IN_FLIGHT" or row.get("lease_token") != params["ltok"]):
                    assert "state = 'IN_FLIGHT'" in sql
                    return None
                if "ltok" not in params and row["state"] != "RECEIPTED":
                    return None
                row.update(state="ACKED", applied_at=params["now"], lease_token=None)
                return {k: row[k] for k in ("stream_kind", "stream_generation", "source_epoch", "seq")}
            return None
        if s.role == "EDGE" and "FROM replication_checkpoints" in sql and "FOR UPDATE" in sql:
            return store.get("edge_ckpts", {}).get((params["kind"], params["generation"]))
        if "FROM peer_trust" in sql:
            return store["trust"]
        if "FROM replication_inbox" in sql and "event_key = :ek" in sql:
            return next((x for x in store["inbox"] if x["stream_kind"] == params["skind"] and x["event_key"] == params["ek"]), None)
        if "FROM replication_inbox" in sql and "seq = :seq" in sql:
            return next((x for x in store["inbox"] if x["stream_kind"] == params["skind"] and x["seq"] == params["seq"]), None)
        if "INSERT INTO replica_origin_epochs" in sql:
            store["epochs"][str(params["oiid"])] = params["ep"]
            return {"current_epoch": params["ep"]}
        if "FROM replica_origin_epochs" in sql:
            ep = store["epochs"].get(str(params["oiid"]))
            return {"current_epoch": ep} if ep else None
        if "FROM replica_identity_map" in sql:
            if str(params["oiid"]) == str(edge_inst):
                return {"center_id": sig_center, "project_exists": True, "accessible": True,
                        "status": "ACTIVE", "mapped_resource_id": None, "retired": False}
            return None
        if "FROM replica_latest" in sql:
            return store["latest"].get(str(params["msid"]))
        return None

    async def fake_fetch_all(s: FakeSession, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "peer_trust" in sql and "live_transport" in sql:
            return [
                {
                    "tid": tid,
                    "oiid": oiid,
                    "otid": otid,
                    "peer_trust_id": uuid4(),
                    "live_transport": "LEGACY",
                    "export_scope_json": {"mode": "ALL"},
                }
                for tid, oiid, otid in zip(params["tids"], params["oiids"], params["otids"])
            ]
        if "FROM replication_outbox" in sql and "stream_kind = ANY" in sql:
            return [r for r in store["outbox"] if r["state"] == "READY" and r["stream_kind"] in params["kinds"]]
        if "FROM replication_outbox" in sql and "state = 'RECEIPTED'" in sql:
            return [r for r in store["outbox"] if r["state"] == "RECEIPTED"]
        if "FROM replication_inbox" in sql and "state IN ('RECEIVED', 'WAITING_METADATA')" in sql:
            return [r for r in store["inbox"] if r["state"] in {"RECEIVED", "WAITING_METADATA"}]
        if "FROM replication_inbox" in sql and "state = 'RECEIVED'" in sql:
            return [r for r in store["inbox"] if r["state"] == "RECEIVED"]
        if "FROM replication_inbox" in sql and "state = 'WAITING_METADATA'" in sql:
            return [r for r in store["inbox"] if r["state"] == "WAITING_METADATA"]
        if "SELECT seq FROM replication_inbox" in sql:
            rows = [r for r in store["inbox"] if r["stream_kind"] == params["skind"]]
            if "APPLIED" in sql:
                rows = [r for r in rows if r["state"] in {"APPLIED", "FENCED", "POLICY_EXCLUDED"}]
            return sorted(rows, key=lambda x: x["seq"])
        return []

    async def fake_execute(s: FakeSession, sql: str, params: dict[str, Any]) -> None:
        if "UPDATE replication_outbox" in sql:
            for r in store["outbox"]:
                match_ids = "id = ANY(:ids)" in sql and r["id"] in params["ids"] and r["state"] == "READY"
                match_one = "WHERE id = :id" in sql and r["id"] == params["id"]
                if match_ids:
                    r["state"] = "IN_FLIGHT"
                    r["lease_token"] = params["ltok"]
                elif match_one:
                    if "SET state = 'RECEIPTED'" in sql:
                        r["state"] = "RECEIPTED"
                        r["receipt_at"] = params["now"]
                        r["lease_token"] = None
                    elif "SET state = 'ACKED'" in sql:
                        r["state"] = "ACKED"
                        r["applied_at"] = params["now"]
                        r["lease_token"] = None
                    elif "SET state = 'QUARANTINED'" in sql:
                        r["state"] = "QUARANTINED"
                    elif "SET state = :dst" in sql:
                        r["state"] = params["dst"]
        elif "INSERT INTO replication_applied_coverage" in sql:
            assert s.role == "EDGE" and params["tid"] == edge_tenant and params["ptid"] == ptid
            store.setdefault("coverage_updates", []).append((params["epoch"], params["kind"], params["generation"], params["seqs"]))
        elif "INSERT INTO replication_inbox" in sql:
            store["inbox"].append(
                {
                    "id": params["id"],
                    "tenant_id": params["tid"],
                    "origin_installation_id": params["oiid"],
                    "origin_tenant_id": params["otid"],
                    "stream_kind": params["skind"],
                    "stream_generation": params["sgen"],
                    "seq": params["seq"],
                    "event_key": params["ek"],
                    "source_kind": params["srckind"],
                    "origin_source_id": params["srcid"],
                    "source_epoch": params["epoch"],
                    "policy_revision": params["prev"],
                    "payload_json": json.loads(params["payload"]),
                    "content_hash": params["chash"],
                    "state": "RECEIVED",
                    "received_at": params["now"],
                }
            )
        elif "INSERT INTO replication_checkpoints" in sql:
            if "crec" in params:
                store["ckpts"][params["skind"]] = {"received": params["crec"], "applied": 0}
            else:
                store.setdefault("edge_ckpts", {})[(params["kind"], params["generation"])] = {
                    "contiguous_applied": params["ca"], "applied_ranges_json": json.loads(params["ranges"]),
                }
        elif "UPDATE replication_checkpoints" in sql:
            if params["skind"] in store["ckpts"]:
                store["ckpts"][params["skind"]]["applied"] = max(store["ckpts"][params["skind"]]["applied"], params["ca"])
        elif "INSERT INTO replica_latest" in sql:
            store["latest"][str(params["msid"])] = {
                "origin_installation_id": params["oiid"],
                "origin_tenant_id": params.get("otid"),
                "origin_epoch": params["epoch"],
                "event_time": params["et"],
                "value": json.loads(params["vj"])["v"],
                "source_quality": params["qual"],
            }
        elif "UPDATE replica_latest" in sql and "origin_epoch < :ep" in sql:
            for msid, v in store["latest"].items():
                if str(v["origin_installation_id"]) == str(params["oiid"]) and v["origin_epoch"] < params["ep"]:
                    v["source_quality"] = "STALE"
        elif "INSERT INTO replica_history_records" in sql:
            store["history"][params["ek"]] = json.loads(params["vj"])["v"]
        elif "UPDATE replication_inbox" in sql:
            for r in store["inbox"]:
                if r["id"] == params["id"]:
                    r["state"] = "APPLIED" if "APPLIED" in sql else ("FENCED" if "FENCED" in sql else "WAITING_METADATA")

    monkeypatch.setattr(del_mod, "get_profile", lambda s: _val({"role": s.role, "installation_id": edge_inst if s.role == "EDGE" else center_inst}))
    monkeypatch.setattr(del_mod, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(del_mod, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(del_mod, "execute", fake_execute)

    edge_s = FakeSession("EDGE")
    center_s = FakeSession("CENTER")
    peer_ctx = {"tenant_id": center_tenant, "origin_installation_id": edge_inst, "origin_tenant_id": edge_tenant, "fleet_installation_id": None}

    fence_during_batch = False

    async def peer_http(_base: str, path: str, *, method: str = "GET", json_body: Any = None, **_kw: Any) -> tuple[int, dict[str, Any], str]:
        if path == "/api/v1/replication/ingest/batch":
            response = await ingest_replication_batch(center_s, peer=peer_ctx, body=json_body)  # type: ignore[arg-type]
            if fence_during_batch:
                store["outbox"][0]["state"] = "FENCED"  # Reset preserves the old lease token.
            return 200, response, "c" * 64
        if path.startswith("/api/v1/replication/ingest/acks"):
            keys = path.split("keys=", 1)[1]
            return 200, await query_ingest_acks(center_s, peer=peer_ctx, keys=keys), "c" * 64  # type: ignore[arg-type]
        return 404, {}, "c" * 64

    set_test_requester(peer_http)
    try:
        # Step 1: Edge sender runs BEFORE Center materializer -> BOTH live and historical batches get RECEIPTED (NOT ACKED!)
        r1 = await run_edge_sender_cycle(edge_s)  # type: ignore[arg-type]
        assert r1["receipted"] == 2 and r1["acked"] == 0
        assert all(x["state"] == "RECEIPTED" for x in store["outbox"])

        # Step 2: Center materializer runs -> applies both cleanly; older history (hist-old, UNCETRAIN) does NOT overwrite newer latest (live-new, GOOD)!
        m1 = await run_center_materializer_cycle(center_s)  # type: ignore[arg-type]
        assert m1["applied"] == 2
        assert store["latest"][str(sig_center)]["value"] == 99.0
        assert store["latest"][str(sig_center)]["source_quality"] == "GOOD"
        assert store["history"]["hist-old"] == 12.0

        # Step 3: Edge sender polls final APPLIED ACKs -> advances RECEIPTED -> ACKED
        r2 = await run_edge_sender_cycle(edge_s)  # type: ignore[arg-type]
        assert r2["acked"] == 2
        assert store["edge_ckpts"] == {
            (kind, generation): {"contiguous_applied": 1, "applied_ranges_json": []}
            for kind, generation in [("latest_signal", sgen_live), ("signal_operational", sgen_hist)]
        }
        assert all(x["state"] == "ACKED" for x in store["outbox"])
        assert store.pop("coverage_updates") == [
            (1, "latest_signal", sgen_live, [1]), (1, "signal_operational", sgen_hist, [1]),
        ]

        # Replaying already-applied rows gets a direct ACK only if the lease still owns an IN_FLIGHT row.
        for row in store["outbox"]:
            row["state"] = "READY"
        fence_during_batch = True
        assert (await run_edge_sender_cycle(edge_s))["acked"] == 1  # type: ignore[arg-type]
        assert store.pop("coverage_updates") == [(1, "signal_operational", sgen_hist, [1])]
        assert store["outbox"][0]["state"] == "FENCED"

        # Step 4: Semantic dedup rejects same event_key with different valid payload/content_hash cleanly
        tampered_payload = {"protocol_version": 1, "event_time": now.isoformat(), "quality": "GOOD", "value": 999.0, "data_type": "float64"}
        conflict = await ingest_replication_batch(
            center_s,  # type: ignore[arg-type]
            peer=peer_ctx,
            body={"batch_id": "b-dup", "events": [{"stream_kind": "signal_operational", "stream_generation": str(sgen_hist), "seq": 1, "source_kind": "signal", "origin_source_id": str(sig_origin), "event_key": "hist-old", "content_hash": __import__("factorix.application.replication.catalog_export", fromlist=["canonical_hash"]).canonical_hash(tampered_payload), "payload": tampered_payload}]},
        )
        assert conflict["results"][0]["status"] == "IDENTITY_CONFLICT"

        # Step 5: Epoch transition fences Edge A ONLY and leaves Edge B untouched
        await handle_epoch_transition(center_s, peer=peer_ctx, body={"new_epoch": 2, "reason": "RESET_A"})  # type: ignore[arg-type]
        assert store["latest"][str(sig_center)]["source_quality"] == "STALE"
        assert store["latest"][str(sig_b_center)]["source_quality"] == "GOOD"
    finally:
        set_test_requester(None)


async def test_backfill_idempotent_creation_and_deterministic_paging(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id = uuid4()
    inst_id = uuid4()
    sig_id = uuid4()
    res_id = uuid4()
    jobs: dict[str, Any] = {}
    captured_Batches: list[list[dict[str, Any]]] = []

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if "client_request_id = :crid" in sql:
            return next((j for j in jobs.values() if j["client_request_id"] == params["crid"]), None)
        if "FROM replication_backfill_jobs WHERE id = :id" in sql:
            return jobs.get(str(params["id"]))
        return None

    async def fake_execute(_s: Any, sql: str, params: dict[str, Any]) -> None:
        if "INSERT INTO replication_backfill_jobs" in sql:
            assert "ON CONFLICT (tenant_id, client_request_id) DO NOTHING" in sql
            if any(job["client_request_id"] == params["crid"] for job in jobs.values()):
                return
            jobs[str(params["id"])] = {
                "coverage_json": json.loads(params["coverage"]),
                "id": params["id"],
                "tenant_id": params["tid"],
                "origin_installation_id": params["oiid"],
                "client_request_id": params["crid"],
                "selector_json": json.loads(params["sel"]),
                "history_mode": params["hm"],
                "from_ts": params["fts"],
                "to_ts": params["tts"],
                "status": "QUEUED",
                "produced_count": 0,
            }
        elif "UPDATE replication_backfill_jobs" in sql:
            j = jobs[str(params["id"])]
            j["status"] = params["st"]
            j["produced_count"] += params["pcount"]

    t0 = datetime.now(timezone.utc) - timedelta(hours=1)
    t1 = t0 + timedelta(minutes=10)

    async def fake_fetch_all(_s: Any, _sql: str, _p: Any) -> list[dict[str, Any]]:
        return [
            {"signal_id": sig_id, "resource_id": res_id, "event_time": t0, "source_time": t0, "received_time": t0, "value_type": "float64", "value_json": {"v": 5.5}, "unit": "C", "quality": "GOOD", "event_uid": "bf-1", "data_epoch": 1}
        ]

    async def fake_cap(_s: Any, *, tenant_id: Any, records: list[dict[str, Any]], confirm_ready: bool = True, backfill: bool = False) -> dict[str, int]:
        del tenant_id, confirm_ready
        captured_Batches.append(records)
        return {"captured": len(records), "skipped_policy": 0, "quota_gaps": 0}

    monkeypatch.setattr(del_mod, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(del_mod, "execute", fake_execute)
    monkeypatch.setattr(del_mod, "fetch_all", fake_fetch_all)
    from unittest.mock import AsyncMock

    audit = AsyncMock()
    monkeypatch.setattr(del_mod, "audit", audit)
    monkeypatch.setattr(del_mod, "capture_records", fake_cap)

    other = uuid4()
    args = dict(
        tenant_id=tenant_id, actor_id=uuid4(), origin_installation_id=inst_id,
        client_request_id="req-1", selector={"signal_ids": [str(sig_id), str(other)]},
        history_mode="signal_operational", from_ts=t0, to_ts=t1, local_edge=True,
    )
    session = SimpleNamespace()
    j1 = await create_backfill_job(session, **args)
    args["selector"] = {"signal_ids": [str(other), str(sig_id), str(other)]}
    j2 = await create_backfill_job(session, **args)
    assert j1["id"] == j2["id"] and j1["_created"] and not j2["_created"]
    assert j2["coverage_json"] == {} and jobs[j1["id"]]["coverage_json"]["_edge_local"]
    for change in (
        {"selector": {"signal_ids": [str(sig_id)]}}, {"origin_installation_id": uuid4()},
        {"history_mode": "signal_recorded"}, {"from_ts": t0 + timedelta(seconds=1)},
        {"to_ts": t1 + timedelta(seconds=1)},
    ):
        with pytest.raises(del_mod.AppError) as exc:
            await create_backfill_job(session, **{**args, **change})
        assert exc.value.code == "BACKFILL_REQUEST_CONFLICT"
    audit.assert_awaited_once()
    assert len(jobs) == 1

    ran = await run_backfill_job_on_edge(session, tenant_id=tenant_id, job_id=UUID(j1["id"]))
    assert ran["status"] == "COMPLETE" and ran["produced_count"] == 1
    assert captured_Batches[0][0]["event_key"] == "bf-1"
