"""Archive a committed revision and reject secrets and data in release inputs."""
from pathlib import Path
import re
import stat
import subprocess
import tarfile

SECRET = re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|SQLite format 3\x00|(?m:^[ \t]*(?:FACTORIX_DATA_KEY|FACTORIX_BOOTSTRAP_TOKEN|POSTGRES_PASSWORD|TAOS_ROOT_PASSWORD)=[A-Za-z0-9_+/=-]{20,}[ \t]*$)|FACTORIX_RELEASE_SECRET_CANARY_[A-Z0-9_]+")

IMAGE_SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----\r?\n"
    rb"(?:[A-Za-z0-9-]+:[^\r\n]*\r?\n)*"
    rb"(?:\r?\n)?[A-Za-z0-9+/]{40,}"
    rb"|(?m:^[ \t]*(?:FACTORIX_DATA_KEY|FACTORIX_BOOTSTRAP_TOKEN|POSTGRES_PASSWORD|TAOS_ROOT_PASSWORD)=[A-Za-z0-9_+/=-]{20,}[ \t]*$)"
    rb"|FACTORIX_RELEASE_SECRET_CANARY_[A-Z0-9_]+"
)
IMAGE_ENV_OR_CANARY = re.compile(
    rb"(?m:^[ \t]*(?:FACTORIX_DATA_KEY|FACTORIX_BOOTSTRAP_TOKEN|POSTGRES_PASSWORD|TAOS_ROOT_PASSWORD)=[A-Za-z0-9_+/=-]{20,}[ \t]*$)"
    rb"|FACTORIX_RELEASE_SECRET_CANARY_[A-Z0-9_]+"
)


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def sensitive_name(name: str) -> bool:
    p = Path(name)
    return (
        (p.name.startswith(".env") and p.name not in {".env.example", ".env.test.example"})
        or p.suffix.lower() in {".pem", ".key", ".pfx", ".p12", ".dump", ".sqlite", ".sqlite3"}
        or p.name in {"id_rsa", "id_ed25519", "installation.env", "server.key"}
    )


def scan_stream(stream, name: str, *, image: bool = False) -> None:
    # Carry signatures across read blocks. Public .pem CA certificates are
    # expected in base images; their contents are still scanned for keys.
    normalized = name.removeprefix("./").lstrip("/")
    if (sensitive_name(normalized) and not (image and normalized.endswith(".pem"))) or (image and normalized.startswith("data/")):
        raise ValueError(f"Sensitive file name in release input: {name}")
    pattern = IMAGE_SECRET if image else SECRET
    tail = b""
    first = True
    while block := stream.read(1024 * 1024):
        data = tail + block
        if first and image and block.startswith(b"SQLite format 3\x00"):
            raise ValueError(f"Sensitive SQLite data in release input: {name}")
        if first and image and block.startswith(b"\x7fELF") and ".so" in Path(normalized).name and normalized.startswith(("usr/lib/", "usr/lib64/", "lib/", "lib64/")):
            pattern = IMAGE_ENV_OR_CANARY  # OS libraries may contain vendor cryptographic self-test vectors.
        first = False
        for match in pattern.finditer(data):
            value = match.group().strip()
            examples = {
                ".env.example": {b"FACTORIX_DATA_KEY=example-32-byte-base64-encryption-key=", b"FACTORIX_BOOTSTRAP_TOKEN=example-secure-bootstrap-token", b"POSTGRES_PASSWORD=change-me-to-a-secure-password"},
                ".env.test.example": {b"FACTORIX_DATA_KEY=MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=", b"FACTORIX_BOOTSTRAP_TOKEN=test-bootstrap-token-do-not-use-in-prod", b"POSTGRES_PASSWORD=factorix-test-ephemeral-pw"},
            }
            if value not in examples.get(name, ()):
                raise ValueError(f"Sensitive content in release input: {name}")
        tail = data[-4096:]


def scan_source(root: Path) -> None:
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise ValueError(f"Release source is not a regular file: {rel}")
        with path.open("rb") as inp:
            scan_stream(inp, rel)


def committed_source(repo: Path, ref: str, dest: Path) -> str:
    if git(repo, "status", "--porcelain"):
        raise ValueError("Release build requires a clean Git worktree")
    sha = git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Release reference did not resolve to a full commit SHA")
    dest.mkdir(mode=0o700)
    archive = dest.parent / "source.tar"
    try:
        with archive.open("xb") as out:
            subprocess.run(["git", "archive", "--format=tar", sha], cwd=repo, stdout=out, check=True)
        with tarfile.open(archive) as tar:
            for member in tar:
                parts = Path(member.name)
                if parts.is_absolute() or ".." in parts.parts or not (member.isdir() or member.isfile()):
                    raise ValueError(f"Unsafe input in Git archive: {member.name}")
                options = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
                tar.extract(member, dest, set_attrs=False, **options)
                # Build inputs must stay readable by the unprivileged runtime under a private umask.
                (dest / parts).chmod(0o755 if member.isdir() or member.mode & 0o111 else 0o644)
        scan_source(dest)
    finally:
        archive.unlink(missing_ok=True)
    return sha
