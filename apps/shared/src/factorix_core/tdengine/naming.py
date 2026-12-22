"""Tenant database naming (R2-E B1/B7): one implementation of the four copies.

* ``platform.tdengine.tenant_database_name`` (checks the prefix first, raises ``TDEngineError``),
* ``modules.storage_dsl.tenant_td_database`` (parses the tenant id first, raises ``ValueError``),
* ``modules.storage_objects.TENANT_DB_PREFIX`` (the reserved prefix),
* ``modules.storage_topology._TENANT_DB_RE`` (recognises a tenant database name).

Callers keep their exception types through ``invalid_prefix`` and their check order through ``uuid_first``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from uuid import UUID

TENANT_DB_PREFIX = "fx_t_"
# A database created by FactoriX for one tenant (default prefix): ``fx_t_`` + 32 lowercase hex digits.
TENANT_DB_RE = re.compile(r"^fx_t_[0-9a-f]{32}$")
DB_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,15}$")


REPLICA_STABLES: dict[str, str] = {
    "float64": "rep_float64",
    "int64": "rep_int64",
    "bool": "rep_bool",
    "string": "rep_string",
    "enum": "rep_string",
    "json": "rep_json",
    "timestamp": "rep_int64",
}

def replica_subtable_name(stream_kind: str, value_type: str, mapped_id: UUID | str) -> str:
    """Deterministic, stream-kind and value-type isolated subtable name for Central TDengine replicas."""
    sk_clean = re.sub(r"[^a-z0-9_]", "_", str(stream_kind or "signal_operational").lower())
    st = REPLICA_STABLES.get(str(value_type or "float64").lower(), "rep_string")
    vt_short = st.removeprefix("rep_")
    mid = UUID(str(mapped_id)).hex
    return f"rep_{sk_clean}_{vt_short}_{mid}"


def is_replica_subtable(name: str) -> bool:
    """Reserve generated physical names without hiding user tables such as rep_daily."""
    prefix, _, suffix = name.lower().rpartition("_")
    if not re.fullmatch(r"[0-9a-f]{32}", suffix):
        return False
    stream, _, kind = prefix.rpartition("_")
    return stream.startswith("rep_") and len(stream) > 4 and f"rep_{kind}" in REPLICA_STABLES.values()


def _invalid_prefix(prefix: Any) -> Exception:
    return ValueError(f"Invalid TDengine db prefix {prefix!r}")


def _to_uuid(value: Any) -> UUID:
    return UUID(str(value))


def is_tenant_database(name: Any) -> bool:
    """``bool(TENANT_DB_RE.fullmatch(name))`` (the ``storage_topology`` check)."""
    return isinstance(name, str) and TENANT_DB_RE.fullmatch(name) is not None


def tenant_database_name(
    tenant_id: Any,
    prefix: str = TENANT_DB_PREFIX,
    *,
    invalid_prefix: Callable[[Any], BaseException] = _invalid_prefix,
    to_uuid: Callable[[Any], UUID] = _to_uuid,
    uuid_first: bool = False,
) -> str:
    """``<prefix><tenant uuid hex>``; raises ``invalid_prefix(prefix)`` for a prefix that is not ``[A-Za-z][A-Za-z0-9_]{0,15}``.

    ``to_uuid`` parses the tenant id (``UUID(str(x))`` by default; it raises ``ValueError``/``TypeError`` for bad
    input). ``uuid_first`` parses the tenant id before validating the prefix (the ``storage_dsl`` order).
    """
    if uuid_first:
        uid_hex = to_uuid(tenant_id).hex
        if not DB_PREFIX_RE.fullmatch(prefix):
            raise invalid_prefix(prefix)
        return f"{prefix}{uid_hex}"
    if not DB_PREFIX_RE.fullmatch(prefix):
        raise invalid_prefix(prefix)
    return f"{prefix}{to_uuid(tenant_id).hex}"
