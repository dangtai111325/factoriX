"""Render exact-ZIP acceptance evidence as machine-readable and human-readable reports.

The JSON report is the authoritative artifact; the Markdown report is a faithful
rendering of the same dictionary.  Neither report adds a claim that is absent from
the gate matrix, so ``NOT_RUN`` platform coverage can never read as a pass.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

JSON_NAME = "acceptance-report.json"
MARKDOWN_NAME = "acceptance-report.md"
STATUSES = ("PASS", "FAIL", "INCOMPLETE", "BLOCKED")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value: Any, limit: int = 600) -> str:
    """Single-line, pipe-safe text for a Markdown table cell."""
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    text = str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _status(value: Any) -> str:
    text = str(value or "").strip().upper()
    return text if text in STATUSES else "INCOMPLETE"


def _table(rows: list[list[Any]], headers: list[str]) -> str:
    if not rows:
        return "_None._\n"
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_text(cell, 900) for cell in row) + " |")
    return "\n".join(lines) + "\n"


def _section(title: str, body: str) -> str:
    return f"## {title}\n\n{body.rstrip()}\n"


def render(report: dict[str, Any]) -> str:
    """Render one acceptance report dictionary as Markdown."""
    report = report or {}
    status = _status(report.get("status"))
    summary = report.get("summary") or {}
    package = report.get("package") or {}
    environment = report.get("environment") or {}
    platform = report.get("platform") or {}
    sentinel = report.get("sentinel") or {}
    qualification = report.get("platform_qualification") or {}
    gates = list(report.get("gates") or [])
    instances = list(report.get("instances") or [])
    stages = list(report.get("stages") or [])
    footprints = report.get("footprints") or {}
    notes = list(report.get("notes") or [])

    out: list[str] = []
    out.append(f"# FactoriX acceptance report — {_text(package.get('version') or 'unknown version', 120)}\n")
    out.append(
        f"**Status: {status}**  \n"
        f"Generated: {_text(report.get('generated_at') or _now(), 80)}  \n"
        f"Started: {_text(report.get('started_at') or '', 80)}  \n"
        f"Finished: {_text(report.get('finished_at') or '', 80)}  \n"
        f"Duration: {_text(report.get('duration_s'), 40)} s\n"
    )
    if status != "PASS":
        out.append(
            "\n> This candidate is **not qualified**. Do not promote or distribute it. "
            "Every unexecuted or blocked required gate is reported below; nothing is inferred.\n"
        )
    else:
        out.append(
            "\n> All required gates for the runner platform passed. Coverage for other "
            "platforms is listed separately and is not inferred.\n"
        )

    out.append(_section("Package identity", _table([
        ["ZIP", package.get("path")],
        ["ZIP SHA-256", package.get("sha256")],
        ["ZIP size (bytes)", package.get("size_bytes")],
        ["Version", package.get("version")],
        ["Source commit", package.get("source_commit")],
        ["Alembic head", package.get("alembic_head")],
        ["Manifest", package.get("manifest")],
    ], ["Field", "Value"])))

    sizes = report.get("sizes") or {}
    size_rows = [["ZIP bytes", sizes.get("zip_bytes")]]
    archive = sizes.get("image_archive") or {}
    if isinstance(archive, dict):
        for key, value in sorted(archive.items()):
            size_rows.append([f"Image archive {key}", value])
    else:
        size_rows.append(["Image archive", archive])
    for service, value in sorted((sizes.get("images") or {}).items()):
        size_rows.append([f"{service} image bytes", value])
    out.append(_section("Measured sizes", _table(size_rows, ["Measure", "Value"])))

    digests = report.get("digests") or {}
    digest_rows = [["ZIP SHA-256", digests.get("zip_sha256")]]
    for service, value in sorted((digests.get("images") or {}).items()):
        digest_rows.append([service, (value or {}).get("image_id"), (value or {}).get("manifest_digest")])
    if len(digest_rows) > 1:
        out.append(_section("Image identity digests", _table(
            digest_rows[1:], ["Image", "Config image_id", "OCI manifest_digest"]
        )))
        out.append(f"ZIP SHA-256: `{_text(digests.get('zip_sha256'), 120)}`\n")


    out.append(_section("Runner and tools", _table([
        ["Runner platform", platform.get("qualification_platform") or platform.get("os")],
        ["OS", platform.get("platform")],
        ["Python", platform.get("python")],
        ["Docker server", environment.get("docker_server")],
        ["Docker Compose", environment.get("docker_compose")],
        ["Docker client", environment.get("docker_client")],
        ["Isolated LOCALAPPDATA probe", environment.get("isolated_localappdata_probe")],
        ["Managed state root", environment.get("managed_root")],
    ], ["Field", "Value"])))

    out.append(_section("Platform qualification", _table([
        [name, value] for name, value in sorted(qualification.items())
    ] or [["linux", "NOT_RUN"], ["windows", "NOT_RUN"]], ["Platform", "Result"])))
    out.append(
        "A `NOT_RUN` platform means this run produced no evidence for it. "
        "It is not a pass and must be qualified separately on that platform.\n"
    )

    counts = [
        ["Required gates", summary.get("required")],
        ["Required passed", summary.get("required_passed")],
        ["Required unmet", ", ".join(summary.get("required_unmet") or []) or "none"],
        ["Gates passed", summary.get("passed")],
        ["Gates failed", summary.get("failed")],
        ["Gates blocked", summary.get("blocked")],
        ["Gates skipped", summary.get("skipped")],
    ]
    out.append(_section("Gate summary", _table(counts, ["Measure", "Value"])))

    gate_rows = []
    for gate in gates:
        gate_rows.append([
            gate.get("id"),
            ", ".join(gate.get("contract") or []) or "—",
            "yes" if gate.get("required") else "no",
            gate.get("status"),
            gate.get("title"),
            gate.get("detail"),
            gate.get("duration_s"),
        ])
    out.append(_section("Gate matrix", _table(
        gate_rows, ["ID", "Contract", "Required", "Status", "Check", "Observed result", "Seconds"]
    )))

    if instances:
        out.append(_section("Instances exercised", _table([
            [i.get("role"), i.get("instance_id"), i.get("project"), i.get("url"),
             i.get("state"), i.get("final_state")]
            for i in instances
        ], ["Role", "Instance", "Docker project", "URL", "Installed state", "Final state"])))

    sentinel_rows = [
        ["Containers identical", sentinel.get("containers_identical")],
        ["Volumes identical", sentinel.get("volumes_identical")],
        ["Networks identical", sentinel.get("networks_identical")],
        ["Pre-existing objects unchanged", sentinel.get("identical")],
        ["Production 8080 before", _text(sentinel.get("production_before"), 160)],
        ["Production 8080 after", _text(sentinel.get("production_after"), 160)],
    ]
    out.append(_section("VPS sentinel", _table(sentinel_rows, ["Check", "Observed"])))
    changes = sentinel.get("changes") or []
    if changes:
        out.append("Unexpected Docker changes:\n\n```json\n"
                   + json.dumps(changes, ensure_ascii=False, indent=2, sort_keys=True, default=str)
                   + "\n```\n")
    external = sentinel.get("external_additions") or []
    if external:
        out.append(_section("External Docker additions observed", _table([
            [item.get("kind"), item.get("name") or item.get("id"), item.get("image"), item.get("status")]
            for item in external
        ], ["Kind", "Name / ID", "Image", "Status"])))
        out.append("These objects were not present before acceptance and are not attributed to it.")

    external_changes = sentinel.get("external_changes") or []
    if external_changes:
        out.append(_section("External Docker changes observed", _table([
            [item.get("kind"), item.get("change"), item.get("name") or item.get("id")]
            for item in external_changes
        ], ["Kind", "Change", "Name / ID"])))
        out.append("These unrelated objects changed outside acceptance and are not attributed to it.")


    out.append(_section("Acceptance footprints", _table([
        ["Docker resources before cleanup", footprints.get("docker_before")],
        ["Docker resources after cleanup", footprints.get("docker_after")],
        ["Images retained (package media)", ", ".join(footprints.get("images_retained") or []) or "none"],
        ["Managed state root", footprints.get("managed_root")],
        ["Managed state root removed", footprints.get("managed_root_removed")],
        ["Extracted package directories removed", footprints.get("extracted_removed")],
        ["Ports released", ", ".join(str(p) for p in (footprints.get("ports_released") or [])) or "none"],
        ["Preserved for recovery", ", ".join(footprints.get("preserved") or []) or "none"],
    ], ["Measure", "Value"])))

    if stages:
        out.append(_section("Stage timings", _table([
            [s.get("name"), s.get("started_at"), s.get("duration_s"), s.get("status")]
            for s in stages
        ], ["Stage", "Started", "Seconds", "Result"])))

    if notes:
        out.append(_section("Notes and limits", "\n".join(f"- {_text(note, 1200)}" for note in notes) + "\n"))

    out.append(
        "\n---\n"
        "This report is evidence, not a warranty. Container-level checks ran only where the "
        "gate matrix says `PASS`; browser end-to-end acceptance is reported only if it was "
        "actually observed.\n"
    )
    return "\n".join(out)


def _write_atomic(path: Path, text: str, encoding: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(text, encoding=encoding, newline="\n")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_reports(dir: Path, report: dict[str, Any]) -> dict[str, Path]:
    """Write ``acceptance-report.json`` and ``acceptance-report.md``.

    Returns the two created paths.  The caller owns the directory; this function
    creates it when absent and never writes outside it.  Reports are written even
    for failed acceptance so the evidence survives the caller's exception.
    """
    target = Path(dir)
    target.mkdir(parents=True, exist_ok=True)
    payload = dict(report or {})
    payload.setdefault("status", "INCOMPLETE")
    payload["status"] = _status(payload.get("status"))
    payload.setdefault("generated_at", _now())
    json_path = target / JSON_NAME
    markdown_path = target / MARKDOWN_NAME
    _write_atomic(
        json_path,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n",
        "utf-8",
    )
    _write_atomic(markdown_path, render(payload), "utf-8")
    return {"json": json_path, "markdown": markdown_path}


__all__ = ["render", "write_reports", "JSON_NAME", "MARKDOWN_NAME"]
