"""Read-only consistency checks for a scoped industrial delivery. No network or deployment."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath

from . import repo
from .delivery import IMAGE_ID, SHA


REVIEW = ("general", "architecture", "contracts", "flows", "docs", "regression", "cleanup")
BUILD_DIRS = frozenset({
    "__pycache__", ".pytest_cache", ".venv", ".mypy_cache", ".ruff_cache", "node_modules",
    ".cache", "coverage", "htmlcov", "target", "dist", "test-results", "playwright-report",
})
TEMP_SUFFIXES = (".pyc", ".pyo", ".tsbuildinfo", ".tmp", ".swp", ".bak", ".orig", ".rej", ".log")


def artifacts(names):
    for name in names:
        path = PurePosixPath(name.lower())
        if (BUILD_DIRS.intersection(path.parts[:-1]) or path.name.endswith(TEMP_SUFFIXES)
                or path.name in {".ds_store", "thumbs.db", ".coverage"}):
            yield name


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key in delivery evidence")
        out[key] = value
    return out


def _object(value):
    if not isinstance(value, dict):
        raise ValueError("expected an evidence object")
    return value


def _load(path: Path):
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("evidence index exceeds 4 MiB")
    return _object(json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique))


def _ids(value, *, empty=False):
    if (not isinstance(value, list) or (not empty and not value)
            or not all(isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", key)
                       for key in value)
            or len(value) != len(set(value))):
        raise ValueError("expected a list of distinct identifiers")
    return set(value)


def check(root, scope_file, results_file, phase):
    """Validate supplied observations against a clean local checkout.

    The scope is fixed by the approved plan and must be reviewed independently.
    An evidence reference proves file presence only. Review its contents separately.
    """
    if phase not in ("candidate", "final"):
        raise ValueError("unknown handoff phase")
    paths = [Path(p).resolve(strict=True) for p in (scope_file, results_file)]
    if any(p.is_relative_to(root.resolve()) for p in paths):
        raise ValueError("store delivery evidence outside the checkout")
    scope, observed = map(_load, paths)
    items = _ids(scope["items"])
    targets = _ids(scope["targets"], empty=True)
    if not isinstance(scope["merge"], bool):
        raise ValueError("merge must be a boolean")
    head = repo.git(root, "rev-parse", "HEAD").decode().strip()
    findings = list(artifacts(repo.tracked(root)))
    if repo.git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all"):
        findings.append("checkout contains staged, unstaged or untracked changes")
    if observed.get("revision") != head:
        findings.append("observations must match HEAD")

    def passed(name, record):
        row = _object(record)
        ref = row.get("evidence")
        proof = repo.safe_file(paths[1].parent, ref) if isinstance(ref, str) and ref else None
        if row.get("status") != "PASS" or not proof or not proof.stat().st_size:
            findings.append(f"{name} needs PASS and a nonempty evidence file")
        return row

    def records(key, expected):
        group = _object(observed.get(key))
        if set(group) != expected:
            findings.append(f"{key} differs from planned IDs (missing {len(expected - set(group))}, extra {len(set(group) - expected)})")
        return {k: passed(f"{key}.{k}", v) for k, v in group.items() if k in expected}

    item_rows = records("items", items)
    for name, row in item_rows.items():
        if row.get("assessment") != "PASS":
            findings.append(f"items.{name} needs full acceptance against the planned criteria")
        if not isinstance(row.get("reason"), str) or not row["reason"].strip():
            findings.append(f"items.{name} needs an acceptance rationale")
    # A focused test result and the acceptance decision are distinct. Bind
    # observations to the approved plan when an external matrix is provided.
    if "criteria" in scope:
        ref = scope["criteria"]
        plan = repo.safe_file(paths[0].parent, ref) if isinstance(ref, str) and ref else None
        if not plan or not 0 < plan.stat().st_size <= 4 * 1024 * 1024:
            findings.append("planned criteria file missing, empty or oversized")
        else:
            digest = hashlib.sha256(plan.read_bytes()).hexdigest()
            if digest != scope.get("criteria_sha256") or digest != observed.get("criteria_sha256"):
                findings.append("the approved criteria and observed checks must have the same digest")
    elif "criteria_sha256" in scope or "criteria_sha256" in observed:
        findings.append("missing criteria reference")
    records("review", set(REVIEW))
    deployed = records("targets", targets)
    for name, row in deployed.items():
        image = row.get("image")
        if (not isinstance(image, str) or not IMAGE_ID.fullmatch(image)
                or row.get("running_image") != image):
            findings.append(f"{name} image mismatch")
        for key in ("built", "running", "served"):
            if row.get(key) != head:
                findings.append(f"{name}.{key} differs from HEAD")
        for key in ("health", "data_flow", "browser"):
            if row.get(key) != "PASS":
                findings.append(f"{name}.{key} needs PASS")
    if phase == "final" and scope["merge"]:
        remote = _object(observed["integration"])
        for key in ("merged", "synced"):
            if remote.get(key) != head:
                findings.append(f"integration.{key} differs from HEAD")
        candidate = remote.get("candidate")
        if not isinstance(candidate, str) or not SHA.fullmatch(candidate):
            raise ValueError("full candidate revision required")
        for key, revision in (("premerge", candidate), ("postmerge", head)):
            row = passed(key, remote[key])
            if row.get("commit") != revision or row.get("conclusion") != "success":
                findings.append(f"{key} needs successful CI for the expected commit")
    return {"status": "FAIL" if findings else "PASS", "phase": phase, "revision": head,
            "scope_items": len(items), "scope_targets": len(targets), "findings": findings,
            "basis": "Local Git state and supplied evidence. No independent remote or business approval."}
