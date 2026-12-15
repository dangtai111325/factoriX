"""Bounded byte decoding and contiguous read planning for PLC drivers."""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable
from typing import TypeVar

T = TypeVar("T")
_FORMATS = {
    "int8": "b", "uint8": "B", "int16": "h", "uint16": "H",
    "int32": "i", "uint32": "I", "int64": "q", "uint64": "Q", "float32": "f", "float64": "d",
}


def scalar_size(native_type: str, string_length: int | None = None) -> int:
    if native_type == "bool":
        return 1
    if native_type == "string":
        if string_length is None or not 1 <= string_length <= 1024:
            raise ValueError("String length must be between 1 and 1024 bytes.")
        return string_length
    if native_type not in _FORMATS:
        raise ValueError("Unsupported scalar type.")
    return struct.calcsize(_FORMATS[native_type])


def decode_scalar(
    raw: bytes | bytearray, native_type: str, *, byte_order: str = "big", word_order: str = "ABCD",
    bit_offset: int | None = None, string_length: int | None = None,
) -> bool | int | float | str:
    if byte_order not in {"big", "little"} or word_order not in {"ABCD", "CDAB"}:
        raise ValueError("Invalid scalar byte or word order.")
    required = scalar_size(native_type, string_length)
    if native_type == "bool":
        bit = 0 if bit_offset is None else bit_offset
        if not 1 <= len(raw) <= 8 or not 0 <= bit < len(raw) * 8:
            raise ValueError("Boolean bit offset is outside the returned value.")
        return bool(int.from_bytes(raw, byte_order) & (1 << bit))
    if len(raw) != required:
        raise ValueError("Scalar length does not match the configured type.")
    if word_order == "CDAB" and len(raw) >= 4 and not len(raw) % 2:
        raw = b"".join(raw[i:i + 2] for i in range(len(raw) - 2, -1, -2))
    if native_type == "string":
        return raw.split(b"\0", 1)[0].decode("utf-8")
    value = struct.unpack((">" if byte_order == "big" else "<") + _FORMATS[native_type], raw)[0]
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("The PLC returned a non-finite numeric value.")
    return value


def plan_contiguous_spans(spans: Iterable[tuple[int, int, T]], max_units: int) -> list[tuple[int, int, list[tuple[int, int, T]]]]:
    """Merge adjacent/overlapping fields without splitting the scalar in any individual field."""
    if max_units < 1:
        raise ValueError("The read budget must be positive.")
    blocks: list[tuple[int, int, list[tuple[int, int, T]]]] = []
    for start, count, payload in sorted(spans, key=lambda span: span[0]):
        if start < 0 or not 1 <= count <= max_units:
            raise ValueError("A field is outside the permitted read span.")
        if blocks:
            first, length, items = blocks[-1]
            stop = max(first + length, start + count)
            if start <= first + length and stop - first <= max_units:
                items.append((start, count, payload))
                blocks[-1] = (first, stop - first, items)
                continue
        blocks.append((start, count, [(start, count, payload)]))
    return blocks
