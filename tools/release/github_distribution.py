"""Fixed, non-interactive GitHub/GHCR distribution helpers for FactoriX release owners.

This module owns the exact public distribution coordinates and performs only
bounded, argument-vector (no shell) operations with the locally authenticated
``gh``, ``git`` and ``regctl`` clients.  It never accepts a token on a command
line, never pushes to the source branch, never changes the staging
package visibility and never publishes an installer ZIP to GitHub Pages.
"""
from __future__ import annotations

from contextlib import contextmanager

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterable, Mapping, Sequence

OWNER = "dangtai111325"
SOURCE_REPO = "factoriX"
DISTRIBUTION_REPO = SOURCE_REPO
DISTRIBUTION_REPOSITORY = f"{OWNER}/{DISTRIBUTION_REPO}"
SOURCE_REPOSITORY = f"{OWNER}/{SOURCE_REPO}"
DISTRIBUTION_BRANCH = "iiot-platform"
DISTRIBUTION_GIT_URL = f"https://github.com/{DISTRIBUTION_REPOSITORY}.git"
PAGES_URL = f"https://{OWNER}.github.io/{DISTRIBUTION_REPO}/"
PAGES_OTA_URL = PAGES_URL + "ota/"

PACKAGE_STAGING = f"ghcr.io/{OWNER}/factorix-appliance-staging"
PACKAGE_INTERNAL = f"ghcr.io/{OWNER}/factorix-appliance"
PACKAGE_BY_CHANNEL = {"staging": PACKAGE_STAGING, "internal": PACKAGE_INTERNAL}
PACKAGE_NAME_BY_CHANNEL = {"staging": "factorix-appliance-staging", "internal": "factorix-appliance"}
PUBLIC_PACKAGE_NAME = "factorix-appliance"
STAGING_PACKAGE_NAME = "factorix-appliance-staging"
PUBLIC_CHANNEL = "internal"
PRIVATE_CHANNEL = "staging"
INTERNAL_RELEASE_TITLE_PREFIX = "FactoriX Demo"
INTERNAL_RELEASE_MARKER = "Internal Demo / prerelease"

DEFAULT_REGCTL_TIMEOUT = 1800
DEFAULT_GIT_TIMEOUT = 300
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_CONFIG_BYTES = 4 * 1024 * 1024
MAX_EXPORT_FILE_BYTES = 2 * 1024 * 1024
MAX_EXPORT_FILES = 512

_OCI_MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,80}")
_REL_PART_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SECRET_RES = (
    re.compile(r"(?i)gh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?i)github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"(?is)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
)
_SENSITIVE_SUFFIXES = frozenset({".pem", ".key", ".pfx", ".p12", ".dump", ".sqlite", ".sqlite3"})
_SENSITIVE_NAMES = frozenset({"id_rsa", "id_ed25519", "root.pem", "targets.pem", "snapshot.pem", "timestamp.pem"})


class DistributionError(RuntimeError):
    """A fixed distribution operation failed safely."""


class DistributionUnavailable(DistributionError):
    """A required local client or authenticated service is unavailable."""


class DistributionBlocked(DistributionError):
    """A safety or immutability guard refused the operation."""


def scrub_text(value: str | bytes, limit: int = 1200) -> str:
    """Return bounded, credential/PEM-redacted text suitable for errors/logs."""
    if isinstance(value, (bytes, bytearray)):
        text = bytes(value).decode("utf-8", errors="replace")
    else:
        text = str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    for pattern in _SECRET_RES:
        text = pattern.sub("[REDACTED]", text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _require_tool(name: str) -> str:
    if name not in {"gh", "git", "regctl"}:
        raise DistributionError("Unsupported distribution client")
    executable = shutil.which(name)
    if executable:
        return executable
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        if name == "gh":
            candidate = Path(local_app_data) / "FactoriXRelease" / "gh-cli" / "Program Files" / "GitHub CLI" / "gh.exe"
        elif name == "regctl":
            candidate = Path(local_app_data) / "FactoriXRelease" / "tools" / "regctl.exe"
        else:
            candidate = None
        if candidate is not None and candidate.is_file() and not candidate.is_symlink():
            return str(candidate)
    raise DistributionUnavailable(f"Required local client {name!r} was not found on PATH or in the prepared release-tools directories")


def _run(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    input_bytes: bytes | None = None,
    timeout: int = 120,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    if not isinstance(argv, (list, tuple)) or not argv:
        raise DistributionError("Command vector must be a non-empty list")
    parts: list[str] = []
    for item in argv:
        if not isinstance(item, str) or not item or "\x00" in item:
            raise DistributionError("Command argument is invalid")
        parts.append(item)
    executable = Path(parts[0])
    if executable.is_absolute():
        if not executable.is_file():
            raise DistributionUnavailable(f"Required local client {executable.name!r} was not found")
    elif shutil.which(parts[0]) is None:
        raise DistributionUnavailable(f"Required local client {parts[0]!r} was not found on PATH")
    child_env = os.environ.copy()
    child_env.setdefault("GH_PROMPT_DISABLED", "1")
    child_env.setdefault("GIT_TERMINAL_PROMPT", "0")
    child_env.setdefault("NO_COLOR", "1")
    if env:
        for key, value in env.items():
            if isinstance(key, str) and isinstance(value, str):
                child_env[key] = value
    try:
        return subprocess.run(
            parts,
            cwd=str(cwd) if cwd is not None else None,
            input=input_bytes,
            stdin=None if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            shell=False,
            env=child_env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise DistributionError(f"Command {parts[0]} timed out") from None
    except OSError:
        raise DistributionUnavailable(f"Unable to start {parts[0]}") from None


def _failure(label: str, proc: subprocess.CompletedProcess[bytes]) -> DistributionError:
    message = scrub_text(proc.stderr or proc.stdout or b"")
    return DistributionError(f"{label} failed (exit {proc.returncode}): {message}" if message else f"{label} failed (exit {proc.returncode})")


def _gh_path(endpoint: str) -> str:
    if endpoint == "user":
        return endpoint
    if not isinstance(endpoint, str) or not endpoint.startswith(("repos/", "user/packages/container/")) or ".." in endpoint:
        raise DistributionError("Unsupported GitHub API endpoint")
    return endpoint


def _gh_api_json(endpoint: str, *, allow_404: bool = False) -> Any:
    endpoint = _gh_path(endpoint)
    gh = _require_tool("gh")
    proc = _run(
        [gh, "api", "--header", "Accept: application/vnd.github+json", endpoint],
        timeout=60,
    )
    if proc.returncode != 0:
        text = scrub_text(proc.stderr or b"")
        lowered = text.lower()
        if "http 404" in lowered or "not found" in lowered:
            if allow_404:
                return None
            raise DistributionError(f"GitHub resource was not found: {endpoint}")
        if any(token in lowered for token in ("not logged into", "authentication", "requires authentication", "bad credentials", "gh auth login", "http 401")):
            raise DistributionUnavailable("gh CLI is not authenticated; run `gh auth login` on the release machine")
        raise DistributionError(f"GitHub API request failed: {text or 'exit ' + str(proc.returncode)}")
    if len(proc.stdout) > 2 * 1024 * 1024:
        raise DistributionError("GitHub API response exceeds its size bound")
    try:
        return json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DistributionError("GitHub API response was not valid JSON") from None


def _gh_api_text(endpoint: str, *, method: str = "GET", fields: Mapping[str, str] | None = None, allow_404: bool = False) -> str | None:
    endpoint = _gh_path(endpoint)
    gh = _require_tool("gh")
    argv = [gh, "api", "--method", method, endpoint]
    for key, value in (fields or {}).items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key):
            raise DistributionError("Invalid GitHub API field name")
        if not isinstance(value, str) or len(value) > 512:
            raise DistributionError("Invalid GitHub API field value")
        argv.extend(["-f", f"{key}={value}"])
    proc = _run(argv, timeout=60)
    if proc.returncode != 0:
        text = scrub_text(proc.stderr or b"")
        lowered = text.lower()
        if "http 404" in lowered or "not found" in lowered:
            if allow_404:
                return None
            raise DistributionError(f"GitHub resource was not found: {endpoint}")
        if any(token in lowered for token in ("not logged into", "authentication", "requires authentication", "bad credentials", "gh auth login", "http 401")):
            raise DistributionUnavailable("gh CLI is not authenticated; run `gh auth login` on the release machine")
        raise DistributionError(f"GitHub API request failed: {text or 'exit ' + str(proc.returncode)}")
    return proc.stdout.decode("utf-8", errors="replace").strip()


def preflight_distribution() -> dict[str, Any]:
    """Read-only verification of the two repositories, Pages source and package visibility."""
    checks: dict[str, Any] = {}
    blockers: list[str] = []
    warnings: list[str] = []
    try:
        user = _gh_api_json("user")
        login = user.get("login") if isinstance(user, dict) else None
        checks["authenticated_login"] = login
        if login != OWNER:
            blockers.append("owner_login_mismatch")
        source = _gh_api_json(f"repos/{SOURCE_REPOSITORY}")
        if not isinstance(source, dict) or source.get("full_name") != SOURCE_REPOSITORY:
            raise DistributionError("Source repository identity did not match")
        checks["source_repo"] = {
            "repository": SOURCE_REPOSITORY, "private": source.get("private"),
            "default_branch": source.get("default_branch"),
        }
        if source.get("private") is not False:
            blockers.append("distribution_repo_not_public")
        if source.get("default_branch") != DISTRIBUTION_BRANCH:
            blockers.append("unexpected_default_branch")
        if (source.get("permissions") or {}).get("push") is not True:
            blockers.append("missing_repository_write_access")

        branch = _gh_api_json(
            f"repos/{DISTRIBUTION_REPOSITORY}/git/ref/heads/{DISTRIBUTION_BRANCH}",
            allow_404=True,
        )
        if isinstance(branch, dict) and isinstance(branch.get("object"), dict) and branch["object"].get("sha"):
            checks["branch"] = {
                "name": DISTRIBUTION_BRANCH,
                "exists": True,
                "sha": branch["object"]["sha"],
            }
        else:
            checks["branch"] = {"name": DISTRIBUTION_BRANCH, "exists": False, "sha": None}
            warnings.append(f"distribution branch {DISTRIBUTION_BRANCH!r} does not exist yet")

        pages = _gh_api_json(f"repos/{DISTRIBUTION_REPOSITORY}/pages", allow_404=True)
        if isinstance(pages, dict):
            source_cfg = pages.get("source") if isinstance(pages.get("source"), dict) else {}
            source_branch = source_cfg.get("branch")
            source_path = source_cfg.get("path")
            build_type = pages.get("build_type")
            html_url = pages.get("html_url")
            checks["pages"] = {
                "configured": True,
                "source_branch": source_branch,
                "source_path": source_path,
                "build_type": build_type,
                "html_url": html_url,
                "status": pages.get("status"),
            }
            if build_type != "workflow":
                blockers.append("pages_source_mismatch")
            if isinstance(html_url, str) and html_url and not html_url.rstrip("/").startswith(PAGES_URL.rstrip("/")):
                blockers.append("pages_url_mismatch")
        else:
            checks["pages"] = {"configured": False}
            warnings.append("GitHub Pages is not configured yet")

        for channel, package_name in PACKAGE_NAME_BY_CHANNEL.items():
            key = f"{channel}_package"
            package = _gh_api_json(f"user/packages/container/{package_name}", allow_404=True)
            if isinstance(package, dict):
                visibility = package.get("visibility")
                package_owner = package.get("owner", {}).get("login") if isinstance(package.get("owner"), dict) else None
                checks[key] = {
                    "name": package_name,
                    "exists": True,
                    "visibility": visibility,
                    "owner": package_owner,
                }
                if channel == PRIVATE_CHANNEL and visibility != "private":
                    blockers.append("staging_package_not_private")
            else:
                checks[key] = {"name": package_name, "exists": False, "visibility": None}
    except DistributionUnavailable as exc:
        return {
            "status": "unavailable",
            "ok": None,
            "reason": scrub_text(str(exc)),
            "blockers": [],
            "warnings": warnings,
            "checks": checks,
            "checked_at": _now_utc(),
        }
    except DistributionError as exc:
        return {
            "status": "error",
            "ok": False,
            "reason": scrub_text(str(exc)),
            "blockers": blockers + ["preflight_failed"],
            "warnings": warnings,
            "checks": checks,
            "checked_at": _now_utc(),
        }
    return {
        "status": "blocked" if blockers else "ok",
        "ok": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
        "checked_at": _now_utc(),
    }


def require_internal_publish_ready(preflight: Mapping[str, Any]) -> None:
    if preflight.get("ok") is not True:
        if preflight.get("ok") is None:
            raise DistributionUnavailable(preflight.get("reason") or "GitHub preflight is unavailable")
        blockers = ", ".join(str(item) for item in preflight.get("blockers") or [])
        raise DistributionBlocked(f"Distribution preflight blocked publish: {blockers}")
    checks = preflight.get("checks") or {}
    branch = checks.get("branch") or {}
    if not branch.get("exists"):
        raise DistributionBlocked(f"Distribution branch {DISTRIBUTION_BRANCH!r} does not exist")
    pages = checks.get("pages") or {}
    if not pages.get("configured"):
        raise DistributionBlocked("GitHub Pages is not configured for the distribution repository")
    if pages.get("build_type") != "workflow" or str(pages.get("html_url")).rstrip("/") != PAGES_URL.rstrip("/"):
        raise DistributionBlocked("Expected GitHub Actions Pages at the FactoriX project URL")


def validate_channel(channel: str) -> str:
    if channel not in PACKAGE_BY_CHANNEL:
        raise DistributionError("Unsupported distribution channel")
    return channel


def validate_version(version: str) -> str:
    if not isinstance(version, str) or not _VERSION_RE.fullmatch(version) or ".." in version:
        raise DistributionError("Invalid release version")
    return version


# --------------------------------------------------------------------------- OCI / GHCR
@contextmanager
def temporary_registry_login():
    """Use the authenticated owner's keyring only for this publish process."""
    gh, regctl = _require_tool("gh"), _require_tool("regctl")
    if _gh_api_json("user").get("login") != OWNER:
        raise DistributionBlocked("Sign in as the distribution owner before publishing")
    from . import windows_key_acl
    base = Path(os.environ["LOCALAPPDATA"]) / "FactoriXRelease"
    windows_key_acl._check_acl(base, "directory")
    old = os.environ.get("REGCTL_CONFIG")
    with tempfile.TemporaryDirectory(prefix="registry-", dir=base) as directory:
        os.environ["REGCTL_CONFIG"] = str(Path(directory) / "registry.json")
        try:
            # Pass directly over an anonymous pipe. No token in argv, logs or environment.
            with subprocess.Popen([gh, "auth", "token", "--hostname", "github.com", "--user", OWNER],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as source:
                login = subprocess.run([regctl, "registry", "login", "ghcr.io", "-u", OWNER, "--pass-stdin"],
                                       stdin=source.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
                source.stdout.close()
                if source.wait(timeout=10) or login.returncode:
                    raise DistributionUnavailable("GHCR login failed. Check the owner session and write:packages permission.")
            yield
        finally:
            if old is None:
                os.environ.pop("REGCTL_CONFIG", None)
            else:
                os.environ["REGCTL_CONFIG"] = old


def _regctl_run(args: Sequence[str], *, max_bytes: int = MAX_MANIFEST_BYTES, timeout: int = 120) -> subprocess.CompletedProcess[bytes]:
    regctl = _require_tool("regctl")
    proc = _run([regctl, *args], timeout=timeout)
    if len(proc.stdout) > max_bytes:
        raise DistributionError("regctl output exceeds its size bound")
    return proc


def _is_not_found(proc: subprocess.CompletedProcess[bytes]) -> bool:
    text = scrub_text(proc.stderr or b"").lower()
    return any(token in text for token in ("not found", "manifest unknown", "name unknown", "no such", "404"))


def _parse_manifest(raw: bytes, expected_digest: str | None = None) -> dict[str, Any]:
    if not raw or len(raw) > MAX_MANIFEST_BYTES:
        raise DistributionError("Registry manifest is empty or exceeds its size bound")
    if expected_digest is not None:
        if not _DIGEST_RE.fullmatch(expected_digest):
            raise DistributionError("Invalid registry manifest digest")
        if hashlib.sha256(raw).hexdigest() != expected_digest[7:]:
            raise DistributionError("Registry manifest bytes do not match their digest")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DistributionError("Registry manifest is not valid JSON") from None
    if not isinstance(manifest, dict) or manifest.get("schemaVersion") != 2:
        raise DistributionError("Unsupported registry manifest schema")
    if manifest.get("mediaType") not in _OCI_MANIFEST_TYPES:
        raise DistributionError("Unsupported registry manifest media type")
    config = manifest.get("config")
    if not isinstance(config, dict) or not isinstance(config.get("digest"), str) or not _DIGEST_RE.fullmatch(config["digest"]):
        raise DistributionError("Registry manifest config descriptor is invalid")
    layers = manifest.get("layers")
    if not isinstance(layers, list) or not layers or len(layers) > 1024:
        raise DistributionError("Registry manifest layers are invalid")
    for layer in layers:
        if not isinstance(layer, dict) or not isinstance(layer.get("digest"), str) or not _DIGEST_RE.fullmatch(layer["digest"]):
            raise DistributionError("Registry manifest layer descriptor is invalid")
    return manifest


def _as_platform_manifest(raw: bytes) -> tuple[bytes, str]:
    document = _parse_manifest(raw)
    if isinstance(document.get("config"), dict):
        return raw, "sha256:" + hashlib.sha256(raw).hexdigest()
    raise DistributionError("Registry manifest is not a single Linux image manifest")


def _resolve_platform_manifest(repository: str, raw: bytes, reference_digest: str) -> tuple[bytes, str]:
    """Return the single linux/amd64 manifest bytes/digest from a manifest or OCI index."""
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DistributionError("Registry manifest is not valid JSON") from None
    if not isinstance(document, dict):
        raise DistributionError("Registry manifest is malformed")
    if "config" in document:
        _parse_manifest(raw, expected_digest=reference_digest)
        return raw, reference_digest
    if document.get("schemaVersion") != 2 or not isinstance(document.get("manifests"), list):
        raise DistributionError("Unsupported multi-platform registry manifest")
    candidates = []
    for descriptor in document["manifests"]:
        if not isinstance(descriptor, dict):
            raise DistributionError("Registry index descriptor is invalid")
        platform = descriptor.get("platform")
        if isinstance(platform, dict) and platform.get("os") == "linux" and platform.get("architecture") == "amd64":
            digest = descriptor.get("digest")
            if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
                raise DistributionError("Registry index digest is invalid")
            candidates.append((descriptor.get("mediaType"), digest))
    if len(candidates) != 1 or candidates[0][0] not in _OCI_MANIFEST_TYPES:
        raise DistributionError("Registry image must contain exactly one linux/amd64 image manifest")
    proc = _regctl_run(["manifest", "get", f"{repository}@{candidates[0][1]}", "--format", "raw-body"])
    if proc.returncode != 0:
        raise _failure("Registry platform manifest read", proc)
    platform_raw = proc.stdout
    _parse_manifest(platform_raw, expected_digest=candidates[0][1])
    return platform_raw, candidates[0][1]


def _verify_image_config(
    repository: str,
    raw_manifest: bytes,
    *,
    expected_config_digest: str,
    version: str,
    source_commit: str,
) -> dict[str, Any]:
    manifest = _parse_manifest(raw_manifest)
    config_digest = manifest["config"]["digest"]
    if config_digest != expected_config_digest:
        raise DistributionBlocked("Remote image config digest differs from the qualified ZIP image identity")
    proc = _regctl_run(["blob", "get", repository, config_digest], max_bytes=MAX_CONFIG_BYTES)
    if proc.returncode != 0:
        raise _failure("Registry config read", proc)
    raw_config = proc.stdout
    if hashlib.sha256(raw_config).hexdigest() != config_digest[7:]:
        raise DistributionError("Registry config bytes do not match their digest")
    try:
        config = json.loads(raw_config.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DistributionError("Registry config is not valid JSON") from None
    if config.get("os") != "linux" or config.get("architecture") != "amd64":
        raise DistributionBlocked("Registry image is not linux/amd64")
    runtime = config.get("config") if isinstance(config.get("config"), dict) else {}
    labels = runtime.get("Labels", runtime.get("labels"))
    if not isinstance(labels, dict):
        raise DistributionBlocked("Registry image labels are missing")
    expected_labels = {
        "com.factorix.product": "FactoriX",
        "org.opencontainers.image.version": version,
        "org.opencontainers.image.revision": source_commit,
    }
    for key, expected in expected_labels.items():
        if labels.get(key) != expected:
            raise DistributionBlocked(f"Registry image label {key!r} does not match the qualified release")
    return {"config_digest": config_digest, "manifest_length": len(raw_manifest)}


def verify_remote_manifest_identity(
    repository: str,
    raw_manifest: bytes,
    *,
    expected_config_digest: str,
    version: str,
    source_commit: str,
) -> dict[str, Any]:
    if repository not in (PACKAGE_STAGING, PACKAGE_INTERNAL):
        raise DistributionError("Unsupported registry repository")
    if not _DIGEST_RE.fullmatch(expected_config_digest):
        raise DistributionError("Invalid expected image config digest")
    verified = _verify_image_config(
        repository,
        raw_manifest,
        expected_config_digest=expected_config_digest,
        version=version,
        source_commit=source_commit,
    )
    digest = "sha256:" + hashlib.sha256(raw_manifest).hexdigest()
    return {
        "repository": repository,
        "manifest_digest": digest,
        "config_digest": verified["config_digest"],
        "manifest_length": len(raw_manifest),
    }


def read_remote_image_identity(
    repository: str,
    reference: str,
    *,
    expected_config_digest: str,
    version: str,
    source_commit: str,
) -> tuple[dict[str, Any], bytes]:
    if repository not in (PACKAGE_STAGING, PACKAGE_INTERNAL):
        raise DistributionError("Unsupported registry repository")
    if not isinstance(reference, str) or not re.fullmatch(
        rf"{re.escape(repository)}(?::[A-Za-z0-9._-]{{1,128}}|@sha256:[0-9a-f]{{64}})", reference
    ):
        raise DistributionError("Invalid registry reference")
    if not _DIGEST_RE.fullmatch(expected_config_digest):
        raise DistributionError("Invalid expected image config digest")
    proc = _regctl_run(["manifest", "get", reference, "--format", "raw-body"])
    if proc.returncode != 0:
        raise _failure("Registry manifest read", proc)
    raw = proc.stdout
    reference_digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    platform_raw, platform_digest = _resolve_platform_manifest(repository, raw, reference_digest)
    verified = _verify_image_config(
        repository,
        platform_raw,
        expected_config_digest=expected_config_digest,
        version=version,
        source_commit=source_commit,
    )
    return {
        "repository": repository,
        "reference": f"{repository}@{reference_digest}",
        "manifest_digest": reference_digest,
        "platform_manifest_digest": platform_digest,
        "config_digest": verified["config_digest"],
    }, raw


def get_remote_manifest(repository: str, reference: str) -> tuple[bytes, str] | None:
    if repository not in (PACKAGE_STAGING, PACKAGE_INTERNAL):
        raise DistributionError("Unsupported registry repository")
    if not isinstance(reference, str) or not re.fullmatch(rf"{re.escape(repository)}(?::[A-Za-z0-9._-]{{1,128}}|@sha256:[0-9a-f]{{64}})", reference):
        raise DistributionError("Invalid registry reference")
    proc = _regctl_run(["manifest", "get", reference, "--format", "raw-body"])
    if proc.returncode != 0:
        if _is_not_found(proc):
            return None
        raise _failure("Registry manifest read", proc)
    raw = proc.stdout
    _parse_manifest(raw)
    return raw, "sha256:" + hashlib.sha256(raw).hexdigest()


def push_image_archive(
    channel: str,
    version: str,
    archive_path: Path,
    *,
    expected_config_digest: str,
    source_commit: str,
) -> dict[str, Any]:
    """Import the qualified docker archive into the channel's fixed GHCR package.

    The tag is immutable: an existing tag with a different image config is refused.
    """
    channel = validate_channel(channel)
    version = validate_version(version)
    repository = PACKAGE_BY_CHANNEL[channel]
    archive = Path(archive_path)
    if archive.is_symlink() or not archive.is_file() or archive.stat().st_size <= 0:
        raise DistributionError("Image archive is missing or unsafe")
    reference = f"{repository}:{version}"
    existing = get_remote_manifest(repository, reference)
    pushed = False
    if existing is not None:
        raw, _digest = existing
        try:
            platform_raw, _platform_digest = _resolve_platform_manifest(repository, raw, _digest)
        except DistributionError:
            raise
        manifest = _parse_manifest(platform_raw)
        if manifest["config"]["digest"] != expected_config_digest:
            raise DistributionBlocked(
                f"Remote tag {reference} already exists with a different image; refusing immutable overwrite"
            )
    else:
        regctl = _require_tool("regctl")
        proc = _run([regctl, "image", "import", reference, str(archive)], timeout=DEFAULT_REGCTL_TIMEOUT)
        if proc.returncode != 0:
            raise _failure("Registry image import", proc)
        pushed = True
    identity, _raw = read_remote_image_identity(
        repository,
        reference,
        expected_config_digest=expected_config_digest,
        version=version,
        source_commit=source_commit,
    )
    return {
        "status": "pushed" if pushed else "unchanged",
        "repository": repository,
        "tag": version,
        "reference": identity["reference"],
        **identity,
    }


def ensure_public_package() -> dict[str, Any]:
    """Never infer a public package from repo visibility or change it through an undocumented API."""
    package = _gh_api_json(f"user/packages/container/{PUBLIC_PACKAGE_NAME}", allow_404=True)
    if not isinstance(package, dict) or package.get("name") != PUBLIC_PACKAGE_NAME:
        raise DistributionBlocked("Publish the qualified image to the final package first")
    if package.get("visibility") != "public":
        raise DistributionBlocked(
            f"Review {PACKAGE_INTERNAL} in GitHub Package settings and make only that package public. "
            "This one-time action cannot be reversed. Retry publication after verification."
        )
    return {"name": PUBLIC_PACKAGE_NAME, "visibility": "public", "changed": False}


def _http_request(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    timeout: int = 30,
    max_bytes: int = 2 * 1024 * 1024,
) -> tuple[int, dict[str, str], bytes]:
    if not isinstance(url, str) or not url.startswith("https://"):
        raise DistributionError("Public HTTP requests require HTTPS")
    request = urllib.request.Request(url, method=method, headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 0))
            response_headers = {key.lower(): value for key, value in response.headers.items()}
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise DistributionError("HTTP response exceeds its size bound")
            return status, response_headers, body
    except urllib.error.HTTPError as exc:
        response_headers = {key.lower(): value for key, value in exc.headers.items()} if exc.headers else {}
        body = exc.read(min(max_bytes, 256 * 1024))
        return int(exc.code), response_headers, body
    except (urllib.error.URLError, OSError) as exc:
        raise DistributionUnavailable(f"Public HTTPS request failed: {scrub_text(str(exc), 300)}") from None


def _http_download_sha256(url: str, *, timeout: int = 180) -> tuple[int, int, str]:
    if not isinstance(url, str) or not url.startswith("https://"):
        raise DistributionError("Public download requires HTTPS")
    request = urllib.request.Request(url, method="GET")
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 0))
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > 32 * 1024**3:
                    raise DistributionError("Public download exceeds the bounded size")
                digest.update(chunk)
            return status, size, digest.hexdigest()
    except urllib.error.HTTPError as exc:
        return int(exc.code), 0, ""
    except (urllib.error.URLError, OSError) as exc:
        raise DistributionUnavailable(f"Public download failed: {scrub_text(str(exc), 300)}") from None


def _anonymous_ghcr_token(repository: str, timeout: int = 30) -> tuple[bool, str | None]:
    host, _, path = repository.partition("/")
    if host != "ghcr.io" or not path:
        raise DistributionError("Unsupported registry host")
    query = urllib.parse.urlencode({"service": "ghcr.io", "scope": f"repository:{path}:pull"})
    status, _headers, body = _http_request(f"https://ghcr.io/token?{query}", timeout=timeout)
    if status in (401, 403):
        return False, None
    if status != 200:
        raise DistributionError(f"Anonymous registry token request returned HTTP {status}")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DistributionError("Anonymous registry token response was invalid") from None
    token = payload.get("token") or payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise DistributionError("Anonymous registry token response lacked a token")
    return True, token


def verify_anonymous_ghcr_access(
    channel: str,
    digest: str,
    *,
    expected_config_digest: str,
    version: str,
    source_commit: str,
    expect_public: bool,
) -> dict[str, Any]:
    """Check manifest/config via anonymous GHCR API with no ambient credentials."""
    channel = validate_channel(channel)
    repository = PACKAGE_BY_CHANNEL[channel]
    if not _DIGEST_RE.fullmatch(digest):
        raise DistributionError("Invalid registry digest")
    host, _, path = repository.partition("/")
    granted, token = _anonymous_ghcr_token(repository)
    if not granted or not token:
        if expect_public:
            raise DistributionBlocked("Anonymous GHCR access was refused for the public package")
        return {"repository": repository, "anonymous_manifest_access": False, "private": True}
    headers = {
        "Accept": ", ".join(_OCI_MANIFEST_TYPES),
        "Authorization": f"Bearer {token}",
    }
    status, _h, manifest_raw = _http_request(
        f"https://{host}/v2/{path}/manifests/{digest}",
        headers=headers,
        max_bytes=MAX_MANIFEST_BYTES,
    )
    if status in (401, 403, 404):
        if expect_public:
            raise DistributionBlocked(f"Anonymous GHCR manifest pull failed with HTTP {status}")
        return {"repository": repository, "anonymous_manifest_access": False, "private": True}
    if status != 200:
        raise DistributionError(f"Anonymous GHCR manifest request returned HTTP {status}")
    if hashlib.sha256(manifest_raw).hexdigest() != digest[7:]:
        raise DistributionBlocked("Anonymous GHCR manifest digest did not match")
    platform_raw = manifest_raw
    try:
        document = json.loads(manifest_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DistributionBlocked("Anonymous GHCR manifest was not valid JSON") from None
    if isinstance(document, dict) and "config" not in document and isinstance(document.get("manifests"), list):
        platform_candidates = [
            item for item in document["manifests"]
            if isinstance(item, dict) and isinstance(item.get("platform"), dict)
            and item["platform"].get("os") == "linux" and item["platform"].get("architecture") == "amd64"
        ]
        if len(platform_candidates) != 1 or not _DIGEST_RE.fullmatch(str(platform_candidates[0].get("digest"))):
            raise DistributionBlocked("Anonymous GHCR image must contain exactly one linux/amd64 manifest")
        platform_digest = platform_candidates[0]["digest"]
        platform_status, _h, platform_raw = _http_request(
            f"https://{host}/v2/{path}/manifests/{platform_digest}",
            headers=headers,
            max_bytes=MAX_MANIFEST_BYTES,
        )
        if platform_status != 200 or hashlib.sha256(platform_raw).hexdigest() != platform_digest[7:]:
            raise DistributionBlocked("Anonymous GHCR platform manifest pull failed or digest did not match")
    manifest = _parse_manifest(platform_raw)
    config_digest = manifest["config"]["digest"]
    if config_digest != expected_config_digest:
        raise DistributionBlocked("Anonymous GHCR image config differs from the qualified image")
    config_status, _h, config_raw = _http_request(
        f"https://{host}/v2/{path}/blobs/{config_digest}",
        headers={"Authorization": f"Bearer {token}"},
        max_bytes=MAX_CONFIG_BYTES,
    )
    if config_status != 200:
        raise DistributionBlocked(f"Anonymous GHCR config pull failed with HTTP {config_status}")
    if hashlib.sha256(config_raw).hexdigest() != config_digest[7:]:
        raise DistributionBlocked("Anonymous GHCR config digest did not match")
    try:
        config = json.loads(config_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DistributionBlocked("Anonymous GHCR config was not valid JSON") from None
    runtime = config.get("config") if isinstance(config.get("config"), dict) else {}
    labels = runtime.get("Labels", runtime.get("labels"))
    if not isinstance(labels, dict):
        raise DistributionBlocked("Anonymous GHCR config labels were missing")
    expected_labels = {
        "com.factorix.product": "FactoriX",
        "org.opencontainers.image.version": version,
        "org.opencontainers.image.revision": source_commit,
    }
    for key, expected in expected_labels.items():
        if labels.get(key) != expected:
            raise DistributionBlocked(f"Anonymous GHCR label {key!r} did not match the qualified release")
    if not expect_public:
        raise DistributionBlocked("Staging package is anonymously accessible; it must remain private")
    return {
        "repository": repository,
        "anonymous_manifest_access": True,
        "private": False,
        "manifest_digest": digest,
        "config_digest": config_digest,
    }


# --------------------------------------------------------------------------- GitHub Release
def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _release_asset_map(release: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    assets = release.get("assets") if isinstance(release.get("assets"), list) else []
    result: dict[str, Mapping[str, Any]] = {}
    for asset in assets:
        if isinstance(asset, dict) and isinstance(asset.get("name"), str):
            result[asset["name"]] = asset
    return result


def _asset_download_url(tag: str, asset: Mapping[str, Any]) -> str:
    url = asset.get("browser_download_url")
    if isinstance(url, str) and url.startswith("https://"):
        return url
    name = asset.get("name")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise DistributionError("Release asset name is invalid")
    return f"https://github.com/{DISTRIBUTION_REPOSITORY}/releases/download/{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(name, safe='')}"


def _verify_release_asset_download(tag: str, asset: Mapping[str, Any], expected_sha256: str) -> dict[str, Any]:
    url = _asset_download_url(tag, asset)
    status, size, digest = _http_download_sha256(url)
    if status != 200:
        raise DistributionBlocked(f"Anonymous release asset download failed with HTTP {status}")
    if digest != expected_sha256:
        raise DistributionBlocked("Downloaded release asset SHA-256 differs from the approved local asset")
    return {"name": asset.get("name"), "url": url, "size": size, "sha256": digest}


def ensure_github_release(
    version: str,
    *,
    source_commit: str,
    notes_path: Path,
    asset_paths: Sequence[Path],
    notes_text: str | None = None,
) -> dict[str, Any]:
    """Create demo prereleases or verify an already promoted, exact public release.

    An ordinary publish never overwrites or fills gaps in a non-prerelease.
    Replacement of existing release media is a separate owner operation.
    """
    version = validate_version(version)
    if not isinstance(source_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise DistributionError("Invalid source commit for distribution release")
    tag = f"v{version}"
    notes_file = Path(notes_path)
    if notes_file.is_symlink() or not notes_file.is_file() or notes_file.stat().st_size <= 0:
        raise DistributionError("Release notes file is missing or unsafe")
    assets: dict[str, Path] = {}
    for raw in asset_paths:
        path = Path(raw)
        if path.is_symlink() or not path.is_file() or path.stat().st_size <= 0:
            raise DistributionError("Release asset is missing or unsafe")
        if not _NAME_RE.fullmatch(path.name):
            raise DistributionError("Release asset filename is invalid")
        if path.name in assets:
            raise DistributionError("Duplicate release asset filename")
        assets[path.name] = path
    expected_hashes = {name: _sha256_file(path) for name, path in assets.items()}
    title = f"{INTERNAL_RELEASE_TITLE_PREFIX} {version} ({INTERNAL_RELEASE_MARKER})"
    endpoint = f"repos/{DISTRIBUTION_REPOSITORY}/releases/tags/{urllib.parse.quote(tag, safe='')}"
    existing = _gh_api_json(endpoint, allow_404=True)
    status = "created"
    promoted = False
    if existing is not None:
        if not isinstance(existing, dict):
            raise DistributionError("Existing release metadata was invalid")
        if existing.get("draft") is True:
            raise DistributionBlocked("Existing distribution release is a draft; resolve it before retrying")
        if existing.get("prerelease") is not True:
            promoted = True
            if ("-" in version or existing.get("prerelease") is not False
                    or existing.get("tag_name") != tag or not notes_text
                    or str(existing.get("body", "")).strip() != notes_text.strip()):
                raise DistributionBlocked("Published release identity or notes differ from the approved candidate")
            published = _release_asset_map(existing)
            if set(published) != set(assets) or any(
                published[name].get("digest") != f"sha256:{digest}" for name, digest in expected_hashes.items()
            ):
                raise DistributionBlocked("Published release asset set differs. Replace it explicitly before signing.")
            ref = _gh_api_json(f"repos/{DISTRIBUTION_REPOSITORY}/commits/{tag}")
            if not isinstance(ref, dict) or ref.get("sha") != source_commit:
                raise DistributionBlocked("Published tag does not identify the approved source commit")
        if notes_text is not None and isinstance(existing.get("body"), str) and existing["body"].strip() != notes_text.strip():
            raise DistributionBlocked("Existing distribution release notes differ from this candidate")
        status = "unchanged"
        assets_existing = _release_asset_map(existing)
        missing = [name for name in assets if name not in assets_existing]
        if missing:
            gh = _require_tool("gh")
            proc = _run(
                [gh, "release", "upload", tag, *[str(assets[name]) for name in missing], "--repo", DISTRIBUTION_REPOSITORY],
                timeout=1800,
            )
            if proc.returncode != 0:
                raise _failure("GitHub release asset upload", proc)
            status = "completed"
            existing = _gh_api_json(endpoint, allow_404=True)
            if not isinstance(existing, dict):
                raise DistributionError("Release disappeared after asset upload")
    else:
        gh = _require_tool("gh")
        argv = [
            gh,
            "release",
            "create",
            tag,
            *[str(assets[name]) for name in sorted(assets)],
            "--repo",
            DISTRIBUTION_REPOSITORY,
            "--target",
            source_commit,
            "--title",
            title,
            "--notes-file",
            str(notes_file),
            "--prerelease",
        ]
        proc = _run(argv, timeout=1800)
        if proc.returncode != 0:
            raise _failure("GitHub release create", proc)
        existing = _gh_api_json(endpoint, allow_404=True)
        if not isinstance(existing, dict):
            raise DistributionError("Created release could not be read back")

    if not promoted and existing.get("prerelease") is not True:
        raise DistributionBlocked("Distribution release is not marked prerelease/Internal Demo")
    assets_existing = _release_asset_map(existing)
    verified: list[dict[str, Any]] = []
    for name in sorted(assets):
        asset = assets_existing.get(name)
        if asset is None:
            raise DistributionError(f"Release asset missing after creation: {name}")
        verified.append(_verify_release_asset_download(tag, asset, expected_hashes[name]))
    if notes_text is not None and isinstance(existing.get("body"), str) and existing["body"].strip() != notes_text.strip():
        raise DistributionBlocked("Release notes read-back differed from the approved text")
    html_url = existing.get("html_url")
    if not isinstance(html_url, str) or not html_url.startswith(f"https://github.com/{DISTRIBUTION_REPOSITORY}/releases/"):
        raise DistributionBlocked("Distribution release URL was not the expected repository release")
    return {
        "status": status,
        "repository": DISTRIBUTION_REPOSITORY,
        "tag": tag,
        "url": html_url,
        "prerelease": not promoted,
        "assets": verified,
    }


# --------------------------------------------------------------------------- GitHub Pages
def _validate_relpath(rel: str) -> str:
    if not isinstance(rel, str) or not rel or "\\" in rel or rel.startswith("/") or "\x00" in rel:
        raise DistributionBlocked("Unsafe Pages file path")
    parts = rel.split("/")
    if not (1 <= len(parts) <= 16):
        raise DistributionBlocked("Unsafe Pages file path")
    for part in parts:
        if part in (".", "..") or not _REL_PART_RE.fullmatch(part):
            raise DistributionBlocked("Unsafe Pages file path")
    return rel


def collect_safe_public_export(export_dir: Path, channel: str) -> dict[str, bytes]:
    """Read a metadata-only Pages export, rejecting links, keys and ZIPs."""
    channel = validate_channel(channel)
    if channel != PUBLIC_CHANNEL:
        raise DistributionBlocked("Only the internal channel may be published to public Pages")
    root = Path(export_dir)
    if root.is_symlink() or not root.is_dir():
        raise DistributionBlocked("Pages export must be a real directory")
    prefix = f"ota/{channel}/"
    files: dict[str, bytes] = {}
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        current_path = Path(current)
        for dirname in list(dirnames):
            directory = current_path / dirname
            if directory.is_symlink():
                raise DistributionBlocked("Pages export must not contain symlinked directories")
        for filename in filenames:
            path = current_path / filename
            if path.is_symlink() or not path.is_file():
                raise DistributionBlocked("Pages export must contain only regular files")
            rel = path.relative_to(root).as_posix()
            _validate_relpath(rel)
            if not rel.startswith(prefix) or path.suffix != ".json":
                raise DistributionBlocked("Pages export contains a path outside ota/<channel>/")
            parts = rel.split("/")
            if path.suffix.lower() in _SENSITIVE_SUFFIXES or filename in _SENSITIVE_NAMES:
                raise DistributionBlocked("Pages export contains a forbidden key or private file name")
            if any(part.lower() in {"keys", "secrets", "private", "staging-keys"} for part in parts):
                raise DistributionBlocked("Pages export contains a forbidden private path")
            if path.stat().st_size <= 0 or path.stat().st_size > MAX_EXPORT_FILE_BYTES:
                raise DistributionBlocked("Pages export file is empty or exceeds its size bound")
            data = path.read_bytes()
            for marker in (b"PRIVATE KEY", b"ghp_", b"github_pat_", b"FACTORIX_DATA_KEY="):
                if marker in data:
                    raise DistributionBlocked("Pages export contains forbidden secret material")
            files[rel] = data
            if len(files) > MAX_EXPORT_FILES:
                raise DistributionBlocked("Pages export contains too many files")
    timestamp_rel = f"ota/{channel}/metadata/timestamp.json"
    if timestamp_rel not in files:
        raise DistributionBlocked("Pages export is missing timestamp.json")
    if len(files) < 2:
        raise DistributionBlocked("Pages export is incomplete")
    return files


def scan_export_for_transfer(export_dir: Path, channel: str) -> dict[str, Any]:
    """Verify a private staging/local metadata export contains no keys or secrets."""
    channel = validate_channel(channel)
    root = Path(export_dir)
    if root.is_symlink() or not root.is_dir():
        raise DistributionBlocked("Metadata export must be a real directory")
    prefix = f"ota/{channel}/"
    names: list[str] = []
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        current_path = Path(current)
        for dirname in dirnames:
            if (current_path / dirname).is_symlink():
                raise DistributionBlocked("Metadata export must not contain symlinked directories")
        for filename in filenames:
            path = current_path / filename
            if path.is_symlink() or not path.is_file():
                raise DistributionBlocked("Metadata export must contain only regular files")
            rel = path.relative_to(root).as_posix()
            _validate_relpath(rel)
            if not rel.startswith(prefix):
                raise DistributionBlocked("Metadata export contains a path outside ota/<channel>/")
            if path.suffix.lower() in _SENSITIVE_SUFFIXES or filename in _SENSITIVE_NAMES:
                raise DistributionBlocked("Metadata export contains a forbidden key or private file name")
            if any(part.lower() in {"keys", "secrets", "private", "staging-keys"} for part in rel.split("/")):
                raise DistributionBlocked("Metadata export contains a forbidden private path")
            if path.stat().st_size <= 0 or path.stat().st_size > MAX_EXPORT_FILE_BYTES:
                raise DistributionBlocked("Metadata export file is empty or exceeds its size bound")
            data = path.read_bytes()
            for marker in (b"PRIVATE KEY", b"ghp_", b"github_pat_", b"FACTORIX_DATA_KEY="):
                if marker in data:
                    raise DistributionBlocked("Metadata export contains forbidden secret material")
            names.append(rel)
            if len(names) > MAX_EXPORT_FILES:
                raise DistributionBlocked("Metadata export contains too many files")
    if not names:
        raise DistributionBlocked("Metadata export is empty")
    return {"file_count": len(names), "files": sorted(names)}


def _git_checked(argv: Sequence[str], *, label: str, cwd: Path | None = None, timeout: int = DEFAULT_GIT_TIMEOUT) -> subprocess.CompletedProcess[bytes]:
    proc = _run(argv, cwd=cwd, timeout=timeout)
    if proc.returncode != 0:
        raise _failure(label, proc)
    return proc


def _write_public_file(clone: Path, rel: str, data: bytes) -> str:
    _validate_relpath(rel)
    destination = clone / Path(*rel.split("/"))
    if destination.exists():
        if destination.is_symlink() or not destination.is_file():
            raise DistributionBlocked("Existing Pages path is unsafe")
        current = destination.read_bytes()
        if current == data:
            return "unchanged"
        raise DistributionBlocked(f"Refusing to overwrite immutable published Pages file: {rel}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return "changed"


def _wait_public_file(pages_url: str, rel: str, expected_sha256: str, *, attempts: int, delay: float) -> str:
    url = pages_url.rstrip("/") + "/" + rel
    last_status = None
    for attempt in range(max(1, attempts)):
        try:
            status, _headers, body = _http_request(url)
            last_status = status
            if status == 200 and hashlib.sha256(body).hexdigest() == expected_sha256:
                return url
        except DistributionError:
            last_status = "error"
        if attempt + 1 < attempts and delay > 0:
            time.sleep(delay)
    raise DistributionBlocked(f"Public Pages file was not verifiably accessible before advancing timestamp: {rel} (last status {last_status})")


def _pages_checkout(tmp: Path, remote: str, version: int) -> None:
    """Resume the newest immutable Pages upload, never a source branch."""
    refs = _git_checked(
        ["git", "-C", str(tmp), "ls-remote", "--tags", "--refs", remote, "refs/tags/ota-pages-*"],
        label="list Pages snapshots",
    )
    snapshots = []
    for line in refs.stdout.decode("ascii").splitlines():
        match = re.fullmatch(r"([a-f0-9]{40})\s+refs/tags/ota-pages-([1-9][0-9]*)-(files|timestamp)", line)
        if not match:
            raise DistributionBlocked("Unexpected Pages snapshot reference")
        snapshots.append((int(match[2]), match[3], match[1]))
    if snapshots:
        current, phase, sha = max(snapshots)
        if version < current or (phase == "files" and version != current):
            raise DistributionBlocked("Refusing stale or incomplete Pages history")
        ref = f"refs/tags/ota-pages-{current}-{phase}"
        _git_checked(["git", "-C", str(tmp), "fetch", "--depth", "1", "origin", ref], label="fetch Pages snapshot")
        tree = _git_checked(["git", "-C", str(tmp), "ls-tree", "-rz", sha], label="inspect Pages snapshot")
        for item in tree.stdout.rstrip(b"\x00").split(b"\x00"):
            mode, _, raw_name = item.partition(b"\t")
            name = raw_name.decode("ascii")
            if not mode.startswith(b"100644 blob ") or not (
                name == _PAGES_WORKFLOW or (_validate_relpath(name).startswith("ota/internal/") and name.endswith(".json"))
            ):
                raise DistributionBlocked("Unexpected content in Pages snapshot")
        _git_checked(["git", "-C", str(tmp), "checkout", "-q", "--detach", sha], label="checkout Pages snapshot")
    else:
        _git_checked(["git", "-C", str(tmp), "checkout", "-q", "--orphan", "metadata"], label="init Pages snapshot")


_PAGES_WORKFLOW = ".github/workflows/ota-pages.yml"


def _push_pages_snapshot(tmp: Path, version: int, phase: str) -> None:
    """Git rejects any conflicting write to an existing tag. Never force a tag."""
    ref = f"refs/tags/ota-pages-{version}-{phase}"
    _git_checked(["git", "-C", str(tmp), "push", "-q", "origin", f"HEAD:{ref}"], label=f"publish Pages {phase}")


def publish_pages_directory(
    channel: str,
    export_dir: Path,
    *,
    work_dir: Path,
    version: str | None = None,
    pages_url: str = PAGES_URL,
    remote_url: str = DISTRIBUTION_GIT_URL,
    retry_attempts: int = 12,
    retry_delay: float = 10.0,
) -> dict[str, Any]:
    """Commit immutable metadata files first, verify public access, then advance timestamp."""
    channel = validate_channel(channel)
    if channel != PUBLIC_CHANNEL:
        raise DistributionBlocked("Staging metadata is not published to public GitHub Pages")
    files = collect_safe_public_export(export_dir, channel)
    timestamp_rel = f"ota/{channel}/metadata/timestamp.json"
    timestamp_bytes = files[timestamp_rel]
    try:
        timestamp_version = int(json.loads(timestamp_bytes.decode("utf-8"))["signed"]["version"])
    except Exception:
        raise DistributionBlocked("Exported timestamp.json is malformed") from None
    if not isinstance(pages_url, str) or not pages_url.startswith("https://"):
        raise DistributionBlocked("Pages URL must be HTTPS")
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="factorix-pages-", dir=str(work)))
    pushed_files: list[str] = []
    try:
        _git_checked(["git", "init", "-q", str(tmp)], label="git init")
        _git_checked(["git", "-C", str(tmp), "remote", "add", "origin", remote_url], label="git remote add")
        _git_checked(["git", "-C", str(tmp), "config", "user.name", "FactoriX Release"], label="git config user.name")
        _git_checked(
            ["git", "-C", str(tmp), "config", "user.email", "factoriX-release@users.noreply.github.com"],
            label="git config user.email",
        )
        # Signed metadata must stay byte-identical even on Windows checkouts.
        _git_checked(["git", "-C", str(tmp), "config", "core.autocrlf", "false"], label="disable text conversion")
        _pages_checkout(tmp, remote_url, timestamp_version)
        workflow = Path(__file__).with_name("ota-pages.yml").read_bytes()
        destination = tmp / _PAGES_WORKFLOW
        changed: list[str] = []
        if not destination.exists() or destination.read_bytes() != workflow:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(workflow)
            changed.append(_PAGES_WORKFLOW)
        for rel in sorted(files):
            if rel == timestamp_rel:
                continue
            outcome = _write_public_file(tmp, rel, files[rel])
            if outcome == "changed":
                changed.append(rel)
        if changed:
            _git_checked(["git", "-C", str(tmp), "add", "--", *changed], label="git add metadata")
            staged = _run(["git", "-C", str(tmp), "diff", "--cached", "--quiet"])
            if staged.returncode == 1:
                label_version = f" {validate_version(version)}" if version else ""
                _git_checked(
                    ["git", "-C", str(tmp), "commit", "-q", "-m", f"Publish FactoriX OTA metadata{label_version}"],
                    label="git commit metadata",
                )
                _push_pages_snapshot(tmp, timestamp_version, "files")
                pushed_files.extend(changed)
            elif staged.returncode != 0:
                raise _failure("git diff cached", staged)

        # Only after every immutable file is publicly accessible may timestamp advance.
        immutable_urls: dict[str, str] = {}
        for rel in sorted(files):
            if rel == timestamp_rel:
                continue
            immutable_urls[rel] = _wait_public_file(
                pages_url,
                rel,
                hashlib.sha256(files[rel]).hexdigest(),
                attempts=retry_attempts,
                delay=retry_delay,
            )

        timestamp_destination = tmp / Path(*timestamp_rel.split("/"))
        timestamp_changed = False
        if timestamp_destination.exists():
            if timestamp_destination.is_symlink() or not timestamp_destination.is_file():
                raise DistributionBlocked("Existing Pages timestamp path is unsafe")
            if timestamp_destination.read_bytes() != timestamp_bytes:
                timestamp_destination.write_bytes(timestamp_bytes)
                timestamp_changed = True
        else:
            timestamp_destination.parent.mkdir(parents=True, exist_ok=True)
            timestamp_destination.write_bytes(timestamp_bytes)
            timestamp_changed = True
        if timestamp_changed:
            _git_checked(["git", "-C", str(tmp), "add", "--", timestamp_rel], label="git add timestamp")
            label_version = f" {validate_version(version)}" if version else ""
            _git_checked(
                ["git", "-C", str(tmp), "commit", "-q", "-m", f"Refresh FactoriX OTA timestamp{label_version}"],
                label="git commit timestamp",
            )
            _push_pages_snapshot(tmp, timestamp_version, "timestamp")
            pushed_files.append(timestamp_rel)

        timestamp_url = _wait_public_file(
            pages_url,
            timestamp_rel,
            hashlib.sha256(timestamp_bytes).hexdigest(),
            attempts=retry_attempts,
            delay=retry_delay,
        )
        head = _git_checked(["git", "-C", str(tmp), "rev-parse", "HEAD"], label="git rev-parse HEAD")
        commit = head.stdout.decode("ascii", errors="replace").strip()
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise DistributionError("Pages branch commit identity was invalid")
        return {
            "status": "published" if pushed_files else "unchanged",
            "channel": channel,
            "snapshot": f"ota-pages-{timestamp_version}-timestamp",
            "commit": commit,
            "timestamp_version": timestamp_version,
            "timestamp_url": timestamp_url,
            "files": sorted(files),
            "pushed_files": sorted(set(pushed_files)),
            "urls": immutable_urls,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
