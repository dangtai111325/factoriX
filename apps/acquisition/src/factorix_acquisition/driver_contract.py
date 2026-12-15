"""Typed boundary for read-only polling drivers and commissioning."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol


@dataclass(frozen=True, slots=True)
class ReadResult:
    field_id: str
    value: bool | int | float | str | None
    native_type: str
    acquired_at: str
    source_time: str | None = None
    quality: Literal["GOOD", "BAD", "UNCERTAIN"] = "GOOD"
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class TestStageResult:
    stage: str
    status: Literal["PASSED", "FAILED", "SKIPPED", "NOT_APPLICABLE"]
    duration_ms: float | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class TestConnectionResult:
    stages: tuple[TestStageResult, ...]
    samples: tuple[ReadResult, ...] = ()
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class BrowseResult:
    items: tuple[dict[str, Any], ...]
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class QueryPreviewResult:
    columns: tuple[dict[str, str], ...]
    rows: tuple[dict[str, Any], ...]
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class DriverHealth:
    connected: bool
    error_code: str | None = None


class ProtocolDriver(Protocol):
    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def read_batch(
        self,
        fields: list[dict[str, Any]],
        *,
        timeout_ms: int,
        job_source_config: dict[str, Any],
    ) -> list[ReadResult]: ...
    async def test_connection(self) -> TestConnectionResult: ...
    async def health(self) -> DriverHealth: ...
