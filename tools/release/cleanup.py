"""Remove only inventoried, expired qualified directories selected by retention."""
from pathlib import Path
import shutil
from .inventory import read_index, write_index
from .retention import retention_candidates


def cleanup(root: Path, dry_run: bool) -> dict:
    candidates = retention_candidates(root)
    result = {"dry_run": dry_run, "eligible": [str(p) for p in candidates], "removed": [],
              "cache": "Dedicated builder retains its own BuildKit-managed cache; no host prune"}
    if dry_run:
        return result
    index = read_index(root)
    for path in candidates:
        # The build-wide lock remains held throughout selection and removal.
        if path.parent != root / "qualified" or not path.is_dir() or path.is_symlink():
            raise ValueError("Unsafe cleanup candidate")
        shutil.rmtree(path)
        index["releases"][path.name]["state"] = "expired"
        write_index(root, index)
        result["removed"].append(str(path))
    return result
