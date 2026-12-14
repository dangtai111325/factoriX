"""Build metadata and migration identity for the offline package."""
import ast
import json
from pathlib import Path


def alembic_head(source: Path) -> str:
    revisions = {}
    for p in sorted((source / "apps/center/migrations/versions").glob("[0-9]*.py")):
        values = {}
        for node in ast.parse(p.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                        values[target.id] = ast.literal_eval(node.value)
        rev = values["revision"]
        if rev in revisions:
            raise ValueError(f"Duplicate migration revision: {rev}")
        revisions[rev] = values["down_revision"]
    parents = set()
    for down in revisions.values():
        if isinstance(down, str):
            parents.add(down)
        elif down is not None:
            parents.update(down)
    heads = revisions.keys() - parents
    if len(heads) != 1 or parents - revisions.keys():
        raise ValueError("Expected a single complete Alembic migration graph")
    return heads.pop()


def make_manifest(source: Path, version: str, commit: str, images: dict) -> dict:
    return {"schema_version": 1, "version": version, "source_commit": commit, "alembic_head": alembic_head(source),
            "capabilities": {"ota": False, "managed_database_encryption": False},
            "images": {service: {key: image[key] for key in ("alias", "image_id", "manifest_digest") if key in image} for service, image in images.items()}}


def dump(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
