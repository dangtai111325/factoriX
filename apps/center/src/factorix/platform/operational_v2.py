"""Bounded, offline pilot of timestamp + epoch/UID keys for Operational History.

The normal application never constructs this adapter. It cannot redirect a live
writer or create a database, PG registry, model, Managed or replica object.
Use only on an offline copy with a single operator and all writers stopped.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
from typing import Any
from uuid import UUID

from factorix.domain.observation import MAX_EVENT_UID
from factorix.platform.tdengine import (
    OP_STABLE_COL_TYPES, SubtableWriteItem, TDEngineClient,
    op_stable_for_type, op_subtable_name, quote_fq_table, quote_ident, quote_str,
    tenant_database_name, to_td_timestamp_us, to_utc_datetime,
)


MAX_ROWS = 10_000
MAX_BYTES = 16 * 1024 * 1024
PAGE_SIZE = 128
KEY_LENGTH = 20 + MAX_EVENT_UID * 8
_DATA = ("ts", "val", "acquired_at", "source_time", "raw_quality", "reason_code", "origin", "unit",
         "event_uid", "config_rev", "data_epoch", "source_seq", "record_kind")
_TAGS = ("signal_id", "resource_id", "connection_id")
_COLUMNS = ("ts", "op_key", *_DATA[1:])
_LAYOUT = re.compile(r"^[0-9]{19}:[0-9a-f]+$")


class PilotError(RuntimeError):
    """Expose only a bounded diagnostic code to the maintenance tool."""


def event_key(epoch: int, uid: str) -> str:
    # Hex is lossless for every canonical UID, including non-ASCII, punctuation,
    # case and trailing spaces. No truncation, timestamp adjustment or UID hash.
    if type(epoch) is not int or not 1 <= epoch < 2**63:
        raise PilotError("INVALID_EPOCH")
    if not isinstance(uid, str) or not 1 <= len(uid) <= MAX_EVENT_UID or any(c in uid for c in "\r\n\0"):
        raise PilotError("INVALID_UID")
    try:
        return f"{epoch:019d}:" + uid.encode("utf-8").hex()
    except UnicodeEncodeError:
        raise PilotError("INVALID_UID") from None


def parse_key(raw: str) -> str:
    if len(raw) > KEY_LENGTH or not _LAYOUT.fullmatch(raw):
        raise PilotError("INVALID_KEY")
    try:
        epoch, encoded = raw.split(":")
        if event_key(int(epoch), bytes.fromhex(encoded).decode("utf-8")) != raw:
            raise PilotError("INVALID_KEY")
    except (ValueError, UnicodeError):
        raise PilotError("INVALID_KEY") from None
    return raw


def _stable(value_type: str) -> str:
    return op_stable_for_type(value_type).replace("op_", "op2_", 1)


def table_name(signal_id: UUID, value_type: str) -> str:
    return op_subtable_name(signal_id, value_type).replace("op_", "op2_", 1)


def _schema(value_type: str) -> dict[str, str]:
    return {
        "ts": "TIMESTAMP", "op_key": f"VARCHAR({KEY_LENGTH})", "val": OP_STABLE_COL_TYPES[op_stable_for_type(value_type)],
        "acquired_at": "TIMESTAMP", "source_time": "TIMESTAMP", "raw_quality": "NCHAR(16)",
        "reason_code": "NCHAR(64)", "origin": "NCHAR(16)", "unit": "NCHAR(32)",
        "event_uid": f"NCHAR({MAX_EVENT_UID})", "config_rev": "BIGINT", "data_epoch": "BIGINT",
        "source_seq": "BIGINT", "record_kind": "NCHAR(24)",
    }


def _ddl(db: str, value_type: str) -> str:
    columns = ", ".join(quote_ident(name) + " " + value + (" COMPOSITE KEY" if name == "op_key" else "")
                        for name, value in _schema(value_type).items())
    tags = ", ".join(quote_ident(name) + " NCHAR(36)" for name in _TAGS)
    return f"CREATE STABLE IF NOT EXISTS {quote_fq_table(db, _stable(value_type))} ({columns}) TAGS ({tags})"


def _check_schema(value_type: str, columns: list[dict]) -> None:
    expected = {**_schema(value_type), **dict.fromkeys(_TAGS, "NCHAR(36)")}
    if [c["field"] for c in columns] != list(expected):
        raise PilotError("SCHEMA_MISMATCH")
    for col in columns:
        name = col["field"]
        note = "COMPOSITE KEY" if name == "op_key" else "TAG" if name in _TAGS else ""
        found = col["type"]
        if found in {"NCHAR", "VARCHAR"}:
            found += f"({col['length']})"
        if col["note"] != note or found != expected[name]:
            raise PilotError("SCHEMA_MISMATCH")


def _timestamp(value: Any) -> datetime:
    timestamp = to_utc_datetime(value)
    if timestamp is None:
        raise PilotError("INVALID_TIMESTAMP")
    return timestamp


def observation(record: Mapping[str, Any]) -> dict:
    """Preserve the canonical event's unshifted time and original sequence."""
    stamp = _timestamp(record["event_time"])
    value = record.get("value")
    if record["value_type"] == "timestamp" and isinstance(value, datetime):
        value = to_td_timestamp_us(value)
    if record["value_type"] == "json" and value is not None and not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return dict(
        ts=stamp, val=value, acquired_at=_timestamp(record.get("acquired_at") or stamp),
        source_time=_timestamp(record["source_time"]) if record.get("source_time") is not None else None,
        raw_quality=record.get("raw_quality") or "GOOD", reason_code=record.get("reason_code"),
        origin=record.get("origin") or "LIVE", unit=record.get("unit"), event_uid=record["event_uid"],
        data_epoch=record.get("data_epoch", 1), config_rev=record.get("config_revision", 1),
        source_seq=record.get("source_seq"), record_kind=record.get("record_kind", "RAW_OPERATIONAL"),
        signal_id=str(UUID(str(record["signal_id"]))), resource_id=str(UUID(str(record["resource_id"]))),
        connection_id=str(UUID(str(record["connection_id"]))) if record.get("connection_id") else "",
    )


@dataclass(frozen=True)
class Snapshot:
    rows: dict[str, dict]
    checksum: str


def snapshot(rows: Sequence[dict], signal_id: UUID) -> Snapshot:
    """A repeated identity with different evidence must never overwrite an existing row."""
    indexed: dict[str, dict] = {}
    hashes = {}
    size = 0
    tags = None
    for row in rows:
        uid = row["event_uid"]
        key = event_key(row["data_epoch"], uid)
        if row.get("op_key", key) != key:
            raise PilotError("STORED_KEY_MISMATCH")
        current_tags = tuple(row[name] for name in _TAGS)
        if row["signal_id"] != str(signal_id) or (tags is not None and tags != current_tags):
            raise PilotError("TAG_MISMATCH")
        tags = current_tags
        canonical = {k: row[k] for k in (*_DATA, *_TAGS)}
        data = json.dumps(canonical, default=lambda d: d.isoformat(), separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
        digest = hashlib.sha256(data).digest()
        if key in hashes:
            if hashes[key] != digest:
                raise PilotError("UID_CONFLICT")
            continue
        size += len(data)
        if size > MAX_BYTES or len(hashes) >= MAX_ROWS:
            raise PilotError("PILOT_SIZE_LIMIT")
        hashes[key] = digest
        indexed[key] = canonical
    return Snapshot(indexed, hashlib.sha256(b"".join(hashes[k] for k in sorted(hashes))).hexdigest())


def _item(signal: UUID, value_type: str, key: str, row: dict) -> SubtableWriteItem:
    return SubtableWriteItem(
        item_id=key, stable=_stable(value_type), subtable=table_name(signal, value_type),
        tags=tuple(row[name] for name in _TAGS), columns=_COLUMNS,
        values=tuple(row[name] if name != "op_key" else key for name in _COLUMNS),
        value_types=("timestamp", "string", "int64" if value_type == "timestamp" else value_type,
                     "timestamp", "timestamp", "string", "string", "string", "string", "string",
                     "int64", "int64", "int64", "string"),
    )


class OfflineOperationalV2:
    """Explicit shadow client for one tenant. No environment switch or implicit fallback."""

    def __init__(self, client: TDEngineClient, tenant_id: UUID):
        self._client = client
        self.tenant_id = tenant_id
        self.db = tenant_database_name(tenant_id, prefix=client.config.db_prefix)

    @property
    def config(self):
        return self._client.config

    async def query_rows(self, sql: str) -> list[dict]:
        # Reject an accidental v1 fallback from either reader. SQL is constructed
        # exclusively by the existing repository, never passed from a CLI option.
        if not sql.lstrip().upper().startswith("SELECT ") or f"`{self.db}`.`op2_" not in sql:
            raise PilotError("UNSUPPORTED_SHADOW_QUERY")
        return await self._client.query_rows(sql)

    async def _check(self, value_type: str, *, create: bool) -> None:
        db = await self._client.query_rows(
            f"SELECT `precision` AS prec FROM information_schema.ins_databases WHERE name={quote_str(self.db)}"
        )
        if db != [{"prec": "us"}]:
            raise PilotError("MICROSECOND_DATABASE_REQUIRED")
        if create:
            await self._client.execute_sql(_ddl(self.db, value_type))
        else:
            found = await self._client.query_rows(
                f"SELECT stable_name FROM information_schema.ins_stables WHERE db_name={quote_str(self.db)} "
                f"AND stable_name={quote_str(_stable(value_type))}"
            )
            if not found:
                return
        fields = await self._client.query_rows(f"DESCRIBE {quote_fq_table(self.db, _stable(value_type))}")
        _check_schema(value_type, fields)

    async def read(self, signal: UUID, value_type: str, *, legacy: bool = False) -> Snapshot:
        table = op_subtable_name(signal, value_type) if legacy else table_name(signal, value_type)
        stable = op_stable_for_type(value_type) if legacy else _stable(value_type)
        tables = await self._client.query_rows(
            f"SELECT stable_name FROM information_schema.ins_tables WHERE db_name={quote_str(self.db)} "
            f"AND table_name={quote_str(table)}"
        )
        if not tables:
            if legacy:
                raise PilotError("MISSING_V1_SUBTABLE")
            return snapshot([], signal)
        if tables != [{"stable_name": stable}]:
            raise PilotError("WRONG_PARENT")
        cols = _DATA if legacy else _COLUMNS
        fields = ", ".join(quote_ident(n) for n in (*cols, *_TAGS))
        query = f"SELECT {fields} FROM {quote_fq_table(self.db, table)}"
        after = ""
        order = " ORDER BY `ts`" + ("" if legacy else ", `op_key`")
        rows = []
        size = 0
        while True:
            page = await self._client.query_rows(f"{query}{after}{order} LIMIT {PAGE_SIZE}")
            if not page:
                break
            size += sum(len(json.dumps([r[k] for k in (*_DATA, *_TAGS)], default=str,
                                       ensure_ascii=False).encode()) for r in page)
            if size > MAX_BYTES or len(rows) + len(page) > MAX_ROWS:
                raise PilotError("PILOT_SIZE_LIMIT")
            rows.extend(page)
            stamp = to_td_timestamp_us(page[-1]["ts"])
            tie = "" if legacy else f" OR (`ts`={stamp} AND `op_key`>{quote_str(parse_key(page[-1]['op_key']))})"
            after = f" WHERE `ts`>{stamp}{tie}"
            if len(page) < PAGE_SIZE:
                break
        result = snapshot(rows, signal)
        if len(result.rows) != len(rows):
            raise PilotError("DUPLICATE_IDENTITY")
        return result

    async def write(self, signal: UUID, value_type: str, records: Sequence[Mapping[str, Any]]) -> Snapshot:
        if not records or len(records) > MAX_ROWS or any(r["value_type"] != value_type for r in records):
            raise PilotError("INVALID_PILOT_BATCH")
        incoming = snapshot([observation(r) for r in records], signal)
        return await self._apply(signal, value_type, incoming, copy=False)

    async def _match_tags(self, signal: UUID, value_type: str, incoming: Snapshot) -> None:
        # An existing but empty subtable also has immutable routing metadata.
        # INSERT ... USING cannot change it. Refuse a name collision before writing.
        tags = await self._client.query_rows(
            f"SELECT tag_name,tag_value FROM information_schema.ins_tags WHERE db_name={quote_str(self.db)} "
            f"AND table_name={quote_str(table_name(signal, value_type))}"
        )
        first = next(iter(incoming.rows.values()))
        if tags and {r["tag_name"]: r["tag_value"] for r in tags} != {k: first[k] for k in _TAGS}:
            raise PilotError("TAG_MISMATCH")

    async def _apply(self, signal: UUID, value_type: str, incoming: Snapshot, *, copy: bool) -> Snapshot:
        await self._check(value_type, create=True)
        existing = await self.read(signal, value_type)
        await self._match_tags(signal, value_type, incoming)
        missing = incoming.rows.keys() - existing.rows.keys()
        merged = snapshot([*existing.rows.values(), *incoming.rows.values()], signal)
        if copy and merged.checksum != incoming.checksum:
            raise PilotError("UNEXPECTED_V2_ROWS")
        if missing:
            items = [_item(signal, value_type, key, row) for key, row in incoming.rows.items() if key in missing]
            result = await self._client.write_batch(self.db, items)
            if result.failures or set(result.succeeded_ids) != missing:
                raise PilotError("INCOMPLETE_WRITE")
        verified = await self.read(signal, value_type)
        if verified.checksum != merged.checksum:
            raise PilotError("READBACK_MISMATCH")
        return verified

    async def compare(self, signal: UUID, value_type: str, *, apply_checksum: str | None = None) -> dict:
        """Dry run by default. Reconcile one subtable with an immutable v1 source."""
        await self._check(value_type, create=False)
        source = await self.read(signal, value_type, legacy=True)
        if not source.rows:
            raise PilotError("EMPTY_V1_SOURCE")
        if apply_checksum is not None and apply_checksum != source.checksum:
            raise PilotError("SOURCE_CHANGED")
        target = await self.read(signal, value_type)
        await self._match_tags(signal, value_type, source)
        merged = snapshot([*source.rows.values(), *target.rows.values()], signal)
        if merged.checksum != source.checksum:
            raise PilotError("UNEXPECTED_V2_ROWS")
        if apply_checksum is not None:
            target = await self._apply(signal, value_type, source, copy=True)
            if (await self.read(signal, value_type, legacy=True)).checksum != source.checksum:
                raise PilotError("SOURCE_CHANGED_DURING_COPY")
        return {
            "source_rows": len(source.rows), "verified_rows": len(target.rows),
            "source_sha256": source.checksum, "target_sha256": target.checksum,
            "equal": source.checksum == target.checksum,
            "time_basis": "legacy_physical_ts", "layout": "operational-v2-pilot",
        }
