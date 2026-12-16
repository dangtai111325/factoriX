"""Lock local Docker identities and inspect all exported image layers."""
import gzip
import json
import re
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile

from .builder import docker, require_capacity
from .source import scan_stream, sensitive_name


def image_id(alias: str) -> str | None:
    output = docker("image", "ls", "--no-trunc", "--filter", f"reference={alias}", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}", capture=True)
    for row in output.splitlines():
        tag, _, identity = row.partition(" ")
        if tag == alias:
            return identity
    return None


def inspect(alias: str) -> dict:
    item = json.loads(docker("image", "inspect", "--format", "{{json .}}", alias, capture=True))
    if (item.get("Os"), item.get("Architecture")) != ("linux", "amd64"):
        raise ValueError(f"Unexpected image platform for {alias}")
    return item


def online_dependency_images(lock: Path) -> dict:
    """Return the schema-v2 metadata pins without inspecting or pulling any image."""
    config = json.loads(lock.read_text(encoding="utf-8"))
    if config.get("platform") != "linux/amd64" or set(config.get("images", {})) != {"postgres", "rabbitmq", "tdengine"} or config.get("schema_version") != 1:
        raise ValueError("Unrecognized dependency image lock")
    repositories = {"postgres": "postgres", "rabbitmq": "rabbitmq", "tdengine": "tdengine/tsdb"}
    result = {}
    for service, spec in config["images"].items():
        source = spec.get("source")
        if not isinstance(source, str) or ":" not in source or source.rpartition(":")[0] != repositories[service] or source.rpartition(":")[2] == "latest":
            raise ValueError(f"Dependency source for {service} is not pinned to its official repository")
        digest = re.compile(r"sha256:[0-9a-f]{64}")
        if not all(isinstance(spec.get(key), str) and digest.fullmatch(spec[key]) for key in ("image_id", "manifest_digest", "config_digest")):
            raise ValueError(f"Incomplete online digest pins for {service}")
        if not isinstance(spec.get("alias"), str) or not spec["alias"]:
            raise ValueError(f"Missing dependency alias for {service}")
        result[service] = {"alias": spec["alias"], "image_id": spec["config_digest"], "manifest_digest": spec["manifest_digest"]}
    return result


def locked_images(lock: Path) -> dict:
    config = json.loads(lock.read_text(encoding="utf-8"))
    if config.get("platform") != "linux/amd64" or set(config["images"]) != {"postgres", "rabbitmq", "tdengine"}:
        raise ValueError("Unrecognized dependency image lock")
    result = {}
    try:
        for service, spec in config["images"].items():
            item = inspect(spec["source"])
            ident = spec["image_id"]
            if item["Id"] != ident:
                raise ValueError(f"Local dependency image for {service} differs from lock")
            alias = spec["alias"]
            platform_id = docker("image", "inspect", "--platform", "linux/amd64", "--format", "{{.Id}}", spec["source"], capture=True)
            prior = image_id(alias)
            if prior is not None and prior not in {ident, platform_id}:
                raise ValueError(f"Refusing to overwrite existing alias {alias}")
            if prior is None:
                docker("image", "tag", ident, alias)
            result[service] = {**spec, "temporary_alias": prior is None, "platform_identity": platform_id, "repo_digests_observed": item.get("RepoDigests", [])}
    except Exception:
        remove_export_aliases(result)
        raise
    return result


def export_images(images: dict, dest: Path) -> dict:
    require_capacity(dest.parent)
    raw = dest.parent.parent / "exported-images.tar"
    approved = {service: {**spec, "platform_identity": docker("image", "inspect", "--platform", "linux/amd64", "--format", "{{.Id}}", spec["alias"], capture=True)} for service, spec in images.items()}
    try:
        subprocess.run(["docker", "image", "save", "--platform", "linux/amd64", "-o", str(raw),
                        *(image["alias"] for image in images.values())], check=True)
        identities = inspect_archive(raw, approved)
        require_capacity(dest.parent)
        with raw.open("rb") as inp, dest.open("xb") as out, gzip.GzipFile(fileobj=out, mode="wb", compresslevel=5, mtime=0, filename="") as zipped:
            shutil.copyfileobj(inp, zipped, 4 * 1024 * 1024)
        return {"compressed_bytes": dest.stat().st_size, "uncompressed_bytes": raw.stat().st_size, "identities": identities}
    finally:
        raw.unlink(missing_ok=True)


def inspect_archive(path: Path, expected: dict) -> dict:
    import hashlib

    with tarfile.open(path) as outer:
        manifest = json.load(outer.extractfile("manifest.json"))
        observed, layers, configs = {}, set(), set()
        for item in manifest:
            config = item["Config"]
            config_bytes = outer.extractfile(config).read(16 * 1024 * 1024 + 1)
            if len(config_bytes) > 16 * 1024 * 1024:
                raise ValueError("Image config exceeds validation limit")
            ident = "sha256:" + hashlib.sha256(config_bytes).hexdigest()
            for tag in item["RepoTags"]:
                if tag in observed:
                    raise ValueError("Duplicate image alias in export")
                observed[tag] = ident
            configs.add(config)
            layers.update(item["Layers"])
        if set(observed) != {x["alias"] for x in expected.values()} or len(set(observed.values())) != len(observed):
            raise ValueError("Exported image aliases differ from release inputs")
        identities = {alias: {"image_id": cid} for alias, cid in observed.items()}
        try:
            index_stream = outer.extractfile("index.json")
        except KeyError:
            index_stream = None
        if index_stream is not None:
            with index_stream:
                index = json.load(index_stream)
            image_manifests, attachments = {}, []
            for item in index["manifests"]:
                ident = item["digest"]
                config = _oci_metadata(outer, ident)
                origin = item.get("annotations", {}).get("io.containerd.manifest.subject")
                if origin:
                    attachments.append((origin, config))
                    continue
                platform = item.get("platform", {})
                if platform and (platform.get("os"), platform.get("architecture")) != ("linux", "amd64"):
                    raise ValueError("Export contains an unexpected platform")
                cfg = config["config"]["digest"]
                if cfg not in observed.values() or cfg in image_manifests:
                    raise ValueError("OCI descriptor does not uniquely correspond to an expected image config")
                image_manifests[cfg] = ident
                for descriptor in [config["config"], *config["layers"]]:
                    if _oci_path(descriptor["digest"]) not in configs | layers:
                        raise ValueError("OCI archive references data not present in the legacy image list")
            if set(image_manifests) != set(observed.values()):
                raise ValueError("OCI index and Docker export list disagree")
            for subject, attached in attachments:
                if subject not in image_manifests.values():
                    raise ValueError("OCI archive has an attachment without an expected image")
                for descriptor in [attached["config"], *attached["layers"]]:
                    _oci_metadata(outer, descriptor["digest"])
            for alias, cid in observed.items():
                identities[alias]["manifest_digest"] = image_manifests[cid]
        # Scan referenced image configs and every layer, including lower layers
        # whose files appear deleted in the final filesystem.
        for name in sorted(configs):
            with outer.extractfile(name) as stream:
                scan_stream(stream, name, image=True)
        for layer in sorted(layers):
            with outer.extractfile(layer) as stream, tarfile.open(fileobj=stream, mode="r|*") as tree:
                for member in tree:
                    if not member.isfile():
                        continue
                    name = PurePosixPath(member.name).name
                    if sensitive_name(name) and not name.endswith(".pem"):
                        raise ValueError(f"Sensitive path stored in image layer: {member.name}")
                    with tree.extractfile(member) as file:
                        scan_stream(file, member.name, image=True)

        resolved = {service: {"alias": spec["alias"], **identities[spec["alias"]]} for service, spec in expected.items()}
        for service, spec in expected.items():
            if "platform_identity" in spec and spec["platform_identity"] not in {resolved[service]["image_id"], resolved[service].get("manifest_digest")}:
                raise ValueError(f"Exported image digest differs from the approved linux/amd64 input: {service}")
        return resolved


def _oci_path(digest: str) -> str:
    import re
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Unsupported OCI content digest")
    return "blobs/sha256/" + digest[7:]


def _oci_metadata(archive, digest: str) -> dict:
    import hashlib
    name = _oci_path(digest)
    with archive.extractfile(name) as inp:
        data = inp.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != digest[7:]:
        raise ValueError("OCI metadata does not match its descriptor digest")
    from io import BytesIO
    scan_stream(BytesIO(data), name, image=True)
    return json.loads(data)


def remove_export_aliases(images: dict) -> None:
    for spec in images.values():
        if spec.get("temporary_alias"):
            alias = spec["alias"]
            if image_id(alias) != spec["image_id"]:
                raise ValueError("Release export alias changed; no removal attempted")
            docker("image", "rm", "--no-prune", alias)
