"""Run reproducible build inputs on FactoriX's isolated BuildKit builder."""
from pathlib import Path
import os
import shutil
import subprocess

BUILDER = "factorix-release-builder"


def require_capacity(root: Path, gib: int = 20) -> None:
    if shutil.disk_usage(root).free < gib * 1024**3:
        raise RuntimeError(f"Release staging has less than {gib} GiB free; existing services are protected")


def docker(*args: str, capture=False) -> str:
    p = subprocess.run(["docker", *map(str, args)], check=True, text=True, capture_output=capture)
    return (p.stdout or "").strip()


def assert_local_engine() -> None:
    if os.getenv("DOCKER_HOST"):
        raise RuntimeError("A local VPS Docker context is required; unset DOCKER_HOST explicitly")
    context = docker("context", "show", capture=True)
    endpoint = docker("context", "inspect", context, "--format", "{{.Endpoints.docker.Host}}", capture=True)
    if endpoint != "unix:///var/run/docker.sock":
        raise RuntimeError("Release builds require the authorized local VPS Docker socket")
    identity = docker("info", "--format", "{{.OSType}} {{.Architecture}}", capture=True)
    if identity not in {"linux x86_64", "linux amd64"}:
        raise RuntimeError("Expected a local linux/amd64 build environment")
    docker_root = Path(docker("info", "--format", "{{.DockerRootDir}}", capture=True))
    require_capacity(docker_root)


def ensure_builder() -> None:
    p = subprocess.run(["docker", "buildx", "inspect", BUILDER], capture_output=True, text=True)
    if p.returncode:
        docker("buildx", "create", "--name", BUILDER, "--driver", "docker-container")
        p = subprocess.run(["docker", "buildx", "inspect", BUILDER], capture_output=True, text=True, check=True)
    if not any(line.split() == ["Driver:", "docker-container"] for line in p.stdout.splitlines()):
        raise RuntimeError("Existing release builder is not the required dedicated docker-container driver")
    endpoints = [line.split() for line in p.stdout.splitlines() if line.strip().startswith("Endpoint:")]
    if endpoints not in ([["Endpoint:", "unix:///var/run/docker.sock"]], [["Endpoint:", "default"]]):
        raise RuntimeError("Dedicated builder must have exactly one node on the authorized local VPS Docker socket")


def build_app(source: Path, alias: str, version: str, commit: str, created: str) -> None:
    docker("buildx", "build", "--builder", BUILDER, "--platform", "linux/amd64", "--progress", "plain", "--load", "--tag", alias,
           "--build-arg", f"FACTORIX_VERSION={version}", "--build-arg", f"FACTORIX_COMMIT={commit}",
           "--build-arg", f"FACTORIX_BUILD_DATE={created}", str(source))


def build_launchers(source: Path, out: Path) -> None:
    crate = source / "apps/bootstrap"
    docker("buildx", "build", "--builder", BUILDER, "--platform", "linux/amd64", "--progress", "plain",
           "--target", "artifacts", "--output", f"type=local,dest={out}", "-f", str(crate / "Dockerfile.builder"), str(crate))
