"""Release artifact retention; distributed/pinned versions are never candidates."""
from pathlib import Path
from .inventory import read_index


def retention_candidates(root: Path, limit: int = 3) -> list[Path]:
    rows = read_index(root)["releases"]
    eligible = sorted(
        ((r.get("qualified_at", ""), version) for version, r in rows.items()
         if r.get("state") == "qualified" and not (r.get("pinned") or r.get("distributed") or r.get("active_channels"))),
        reverse=True,
    )
    parent = root / "qualified"
    if parent.is_symlink():
        raise ValueError("Unsafe qualified directory")
    return [parent / version for _, version in eligible[limit:] if (parent / version).is_dir() and not (parent / version).is_symlink()]
