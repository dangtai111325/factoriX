"""Published synchronization response shapes. Optional keys preserve the legacy role-specific wire format."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from typing_extensions import NotRequired, TypedDict


class SyncStreamCount(TypedDict):
    stream_kind: str
    state: str
    cnt: int
    origin_installation_id: NotRequired[UUID]
    peer_installation_id: NotRequired[UUID]
    stream_generation: NotRequired[UUID]
    source_epoch: NotRequired[int]
    oldest_at: NotRequired[datetime]
    latest_application: NotRequired[datetime | None]


class SyncCheckpoint(TypedDict):
    peer_installation_id: UUID
    stream_kind: str
    stream_generation: UUID
    contiguous_received: int
    contiguous_applied: int
    next_send_seq: int
    updated_at: datetime
    # Full view only. The ledger returns counts instead of interval arrays.
    tenant_id: NotRequired[UUID]
    received_ranges_json: NotRequired[list[tuple[int, int]]]
    applied_ranges_json: NotRequired[list[tuple[int, int]]]
    live_transport: NotRequired[str | None]
    first_applied_after_break: NotRequired[int | None]
    received_after_break: NotRequired[int]
    applied_after_break: NotRequired[int]


class SyncProgressResponse(TypedDict):
    role: Literal["EDGE", "CENTER"]
    stream_counts: list[SyncStreamCount]
    checkpoints: list[SyncCheckpoint]
    view: NotRequired[Literal["active", "ledger"]]
    sampled_at: NotRequired[datetime]


class SyncGap(TypedDict):
    id: UUID
    tenant_id: UUID
    origin_installation_id: UUID
    peer_trust_id: UUID | None
    mapped_source_id: UUID | None
    source_label: str | None
    stream_kind: str
    stream_generation: UUID | None
    source_epoch: int
    from_ts: datetime | None
    to_ts: datetime | None
    from_seq: int | None
    to_seq: int | None
    reason: str
    estimated_count: int | None
    resolution: Literal["UNRESOLVED", "RECOVERED", "PERMANENTLY_UNAVAILABLE"]
    created_at: datetime
    updated_at: datetime


class SyncQuarantineItem(TypedDict):
    id: UUID
    origin_installation_id: NotRequired[UUID]
    stream_kind: str
    stream_generation: UUID
    source_epoch: int
    seq: int
    event_key: str
    error_code: str | None
    error_message: NotRequired[str | None]
    updated_at: datetime


class _LocalPage(TypedDict):
    scope: Literal["LOCAL"]
    as_of: str
    next_cursor: str | None


class SyncGapPage(_LocalPage):
    total: int
    unresolved: int
    items: list[SyncGap]


class SyncQuarantinePage(_LocalPage):
    items: list[SyncQuarantineItem]
