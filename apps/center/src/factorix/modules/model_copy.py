"""Pure planning for model copies. A preview fingerprint detects drift, never grants permissions."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel, Field

from factorix.domain import body as B
from factorix.domain import rules as R
from factorix.platform.errors import AppError


class CopyPlan(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


def plan_digest(*, source: str, version: int, name: str, pairs: list[tuple[str, str]], catalog: R.Catalog,
                mapping: dict[str, str], unmatched: list[dict[str, Any]]) -> str:
    signals = sorted({sid for key, value in mapping.items() if key.startswith("sig:") for sid in (key[4:], value)})
    payload = {
        "signals": [(s.id, s.key, s.resource_id, s.data_type, s.unit, s.origin_installation_id)
                    for sid in signals if (s := catalog.signal(sid))],
        "source": source, "version": version, "name": name, "pairs": pairs,
        "paths": [(catalog.path_names(a), catalog.path_names(b)) for a, b in pairs],
        "mapping": mapping, "unmatched": unmatched,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_pairs(stored: dict[str, Any], catalog: R.Catalog, pairs: list[tuple[str, str]]) -> None:
    if not pairs:
        return
    signals, resources = B.spec_refs(stored)
    owners = resources | {signal.resource_id for sid in signals if (signal := catalog.signal(sid))}
    sources: set[str] = set()
    for source, target in pairs:
        src, dst = catalog.resource(source), catalog.resource(target)
        if (not src or not dst or not catalog.resource_live(source) or not catalog.resource_live(target)
                or src.type_key != dst.type_key or source == target):
            raise AppError(422, "INVALID_TARGET", "Choose distinct, active resources of the same type.")
        if not any(_relative_path(catalog, source, owner) is not None for owner in owners):
            raise AppError(422, "SOURCE_REQUIRED", "The selected source has no references in this model.")
        if any(_relative_path(catalog, other, source) is not None or
               _relative_path(catalog, source, other) is not None for other in sources):
            raise AppError(422, "AMBIGUOUS_SOURCE", "Choose each source only once without overlapping resource branches.")
        sources.add(source)


def _relative_path(catalog: R.Catalog, ancestor_id: str, resource_id: str) -> list[R.ResourceInfo] | None:
    """Resources from just below ``ancestor_id`` down to ``resource_id``; None when not below it."""
    if resource_id == ancestor_id:
        return []
    chain: list[R.ResourceInfo] = []
    for item in catalog.lineage(resource_id):
        if item.id == ancestor_id:
            return list(reversed(chain))
        chain.append(item)
    return None


def _follow(catalog: R.Catalog, start_id: str, path: list[R.ResourceInfo]) -> R.ResourceInfo | None:
    current = catalog.resource(start_id)
    for step in path:
        if current is None:
            return None
        kids = [r for r in catalog.children(current.id) if r.active and r.type_key == step.type_key]
        # Conflicting display names and codes must not silently pick a different asset.
        match = [r for r in kids if (step.name and r.name == step.name) or (step.code and r.code == step.code)]
        current = match[0] if len(match) == 1 else None
    return current


def retarget_plan(stored: dict[str, Any], catalog: R.Catalog, pairs: list[tuple[str, str]]) -> tuple[dict[str, str], list[dict[str, Any]], int]:
    """Token mapping for re-pointing references from resource A to B (pure).

    Returns ``(mapping, unmatched, replaced)``; ``mapping`` is ``{"sig:<old>": "<new>", "res:<old>": "<new>"}``.
    """
    mapping: dict[str, str] = {}
    unmatched: list[dict[str, Any]] = []
    by_ref: dict[str, dict[str, Any]] = {}  # one entry per unmatched reference, listing every field using it (R4-DM-15)
    labels = stored.get("labels") or {}

    def miss(key: str, path: str, node: dict[str, Any], label: str, reason: str) -> None:
        entry = by_ref.get(key)
        if entry is None:
            entry = {"path": path, **({"node_id": node["id"]} if node.get("id") else {}), "ref": label, "reason": reason, "paths": [], "count": 0}
            by_ref[key] = entry
            unmatched.append(entry)
        if path not in entry["paths"]:
            entry["paths"].append(path)
            entry["count"] = len(entry["paths"])

    failed: set[str] = set()
    fields = list(B.iter_fields(stored))
    origins: dict[str, str] = {}
    for i, factory in enumerate((stored.get("strict") or {}).get("factories", [])):
        for role in ("production_rate_signal_id", "power_signal_id"):
            sid = factory.get(role)
            if sid:
                origins[sid] = str(factory.get("origin_installation_id") or "").lower()
                fields.append((["strict", "factories", i, role], {"mode": "mapping", "ref": {"signal_id": sid}}))
    signal_index: dict[str, dict[str, list[R.SignalInfo]]] = {}
    for path_parts, node in fields:
        path = B.pointer(path_parts)
        if node.get("mode") == "mapping":
            sid = (node.get("ref") or {}).get("signal_id")
            tokens = [("sig", sid)] if sid else []
        else:
            tokens = [(t.kind, t.id) for t in R.token_refs(str(node.get("expr") or ""))]
        for kind, ident in tokens:
            key = f"{kind}:{ident}"
            if key in mapping:
                continue
            if key in failed:
                miss(key, path, node, by_ref[key]["ref"], by_ref[key]["reason"])
                continue
            owner = catalog.signal(ident).resource_id if kind == "sig" and catalog.signal(ident) else (ident if kind == "res" else None)
            if owner is None or (kind == "sig" and not catalog.signal_live(ident)):
                if pairs:
                    miss(key, path, node, labels.get(key) or key, "The original signal is missing or inactive.")
                    failed.add(key)
                continue
            for source, target in pairs:
                rel = _relative_path(catalog, source, owner)
                if rel is None:
                    continue
                target_res = _follow(catalog, target, rel)
                label = R.current_label(catalog, kind, ident) or labels.get(key) or key
                target_info = catalog.resource(target)
                target_name = target_info.name if target_info else target
                if target_res is None:
                    miss(key, path, node, label, f"No resource {' › '.join(r.name for r in rel)} under {target_name}")
                    failed.add(key)
                    break
                if kind == "res":
                    mapping[key] = target_res.id
                    break
                sig = catalog.signal(ident)
                assert sig is not None
                if target_res.id not in signal_index:
                    by_key: dict[str, list[R.SignalInfo]] = {}
                    for dest in catalog.signals_of(target_res.id):
                        if catalog.signal_live(dest.id):
                            by_key.setdefault(dest.key, []).append(dest)
                    signal_index[target_res.id] = by_key
                matches = signal_index[target_res.id].get(sig.key, [])
                reason = None
                if not matches:
                    reason = f"No signal '{sig.key}' under {target_res.name}"
                elif len(matches) > 1:
                    reason = f"Several signals use '{sig.key}' under {target_res.name}"
                elif matches[0].data_type != sig.data_type:
                    reason = f"Type differs ({sig.data_type} to {matches[0].data_type})"
                elif (matches[0].unit or "") != (sig.unit or ""):
                    reason = f"Unit differs ({sig.unit or 'unspecified'} to {matches[0].unit or 'unspecified'})"
                elif ident in origins and origins[ident] != str(matches[0].origin_installation_id or "").lower():
                    reason = "The target does not belong to the confirmed Edge origin for this strict model."
                if reason:
                    miss(key, path, node, label, reason)
                    failed.add(key)
                else:
                    mapping[key] = matches[0].id
                break
    return mapping, unmatched, len(mapping)
