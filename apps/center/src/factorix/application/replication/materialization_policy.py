"""Pure inbox admission rules. The batch coordinator owns every lock, write, confirmation and commit."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from factorix.application.replication.policy import filter_model_body, is_record_authorized
from factorix.modules.common import as_uuid

MAPPING_ORIGIN_CONFLICT = "MAPPING_ORIGIN_CONFLICT"
SOURCE_NOT_AUTHORIZED = "SOURCE_NOT_AUTHORIZED"
SOURCE_RETIRED = "SOURCE_RETIRED"


@dataclass(frozen=True, slots=True)
class InboxDecision:
    action: Literal["FENCED", "WAITING_METADATA", "QUARANTINED", "POLICY_EXCLUDED", "APPLY"]
    reason: str


# Reuse immutable outcomes across a batch. APPLY admits a write attempt only.
_FENCED = InboxDecision("FENCED", "EPOCH_FENCED")
_WAIT_EPOCH = InboxDecision("WAITING_METADATA", "EPOCH_PENDING")
_WAIT_SOURCE = InboxDecision("WAITING_METADATA", "UNKNOWN_SOURCE_METADATA")
_CONFLICT = InboxDecision("QUARANTINED", MAPPING_ORIGIN_CONFLICT)
_DENIED = InboxDecision("POLICY_EXCLUDED", SOURCE_NOT_AUTHORIZED)
_RETIRED = InboxDecision("POLICY_EXCLUDED", SOURCE_RETIRED)
_POLICY_DENIED = InboxDecision("POLICY_EXCLUDED", "POLICY_DENIED")
_APPLY = InboxDecision("APPLY", "")


def source_disposition(
    *, source_epoch: int, active_epoch: int, mapped_id: UUID | None, mapping_conflict: bool,
    source_kind: str, metadata: dict[str, Any] | None,
) -> InboxDecision | None:
    """An early disposition, or None to proceed to the resource and policy checks."""
    if source_epoch < active_epoch:
        return _FENCED
    if source_epoch > active_epoch:
        return _WAIT_EPOCH
    if mapped_id is None:
        return _WAIT_SOURCE
    if mapping_conflict:
        return _CONFLICT
    if source_kind not in {"signal", "model"}:
        return _DENIED
    if not metadata or not metadata.get("project_exists"):
        return _RETIRED if metadata and metadata.get("retired") else _WAIT_SOURCE
    status = str(metadata.get("status") or "").upper()
    if not metadata.get("accessible") or status != "ACTIVE":
        return _RETIRED if status == "ARCHIVED" else _DENIED
    return None


def has_explicit_policy(export_scope: dict[str, Any] | None, policy: dict[str, Any] | None) -> bool:
    if policy is not None or export_scope is None:
        return True
    if str(export_scope.get("mode") or "ALL").upper() != "ALL":
        return True
    return any(export_scope.get(key) for key in ("denied_resource_ids", "denied_signal_ids", "denied_field_paths"))


def _catalog_resource_chain(
    mapped_resource_id: UUID | None, resources: dict[UUID, dict[str, Any]] | None
) -> tuple[list[str] | None, str | None]:
    if mapped_resource_id is None:
        return [], None
    if resources is None:
        return None, SOURCE_NOT_AUTHORIZED
    chain: list[str] = []
    seen: set[UUID] = set()
    current: UUID | None = mapped_resource_id
    while current is not None:
        if current in seen or current not in resources:
            return None, SOURCE_NOT_AUTHORIZED
        seen.add(current)
        node = resources[current]
        status = str(node.get("status") or "").upper()
        if not node.get("accessible") or status != "ACTIVE":
            return None, SOURCE_RETIRED if status == "ARCHIVED" else SOURCE_NOT_AUTHORIZED
        chain.append(str(node["origin_id"]))
        parent = node.get("mapped_parent_id")
        current = as_uuid(parent) if parent else None
    return chain, None


def policy_disposition(
    *, mapped_resource_id: UUID | None, resources: dict[UUID, dict[str, Any]] | None,
    export_scope: dict[str, Any] | None, policy: dict[str, Any] | None,
    stream_kind: str, source_kind: str, source_id: UUID, payload: dict[str, Any],
) -> InboxDecision:
    """Apply the same original resource ancestry, field grants and policy as the sender."""
    chain, reason = _catalog_resource_chain(mapped_resource_id, resources)
    if chain is None:
        return _RETIRED if reason == SOURCE_RETIRED else _DENIED
    if export_scope is None:
        return _POLICY_DENIED
    if not has_explicit_policy(export_scope, policy):
        return _APPLY
    source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    field = source.get("field_path") or payload.get("field_path")
    resource_id, ancestors = (chain[0] if chain else None), chain[1:]
    if not is_record_authorized(
        stream_kind=stream_kind, export_scope=export_scope, policy=policy, resource_id=resource_id,
        ancestor_resource_ids=ancestors, source_kind=source_kind, source_id=str(source_id),
        field_path=str(field) if field else None,
    ):
        return _POLICY_DENIED
    body = payload.get("value")
    if stream_kind in {"latest_model", "model_snapshot"} and isinstance(body, dict):
        _, excluded_fields = filter_model_body(
            body, model_id=str(source_id), resource_id=resource_id, ancestors=ancestors,
            export_scope=export_scope, policy=policy,
        )
        if excluded_fields:
            return _POLICY_DENIED
    return _APPLY
