"""Deterministic repository checks for the FactoriX harness.

Public interface (standard library only, Python 3.10+):

``docs_check(root, paths)``
    Validate every internal link and image of the given Markdown files.
    Relative files are resolved against the repository root and the
    repository root itself; GitHub anchors are generated from headings
    (ATX and setext, Unicode preserved, duplicate headings get ``-1``,
    ``-2`` ...), percent-encoded fragments and paths are decoded, explicit
    ``<a name=...>``/``id=...`` anchors are honoured, and fenced code
    blocks, inline code spans and HTML comments are ignored.  Symlinks are
    followed only while they stay inside ``root``.  Every broken link is
    reported, including breakage that already exists in the baseline; there
    is deliberately no suppression list.

``scope_check(root, base)``
    Compare the working tree (tracked and untracked files) with ``base``
    and report every change outside the allowlist: new ``harness/**``
    files, a new root ``AGENTS.md`` and content modifications of the six
    existing top-level README files.  Deletions, renames, copies, type or
    mode changes, image/binary writes and secret-like artifact names are
    always rejected.

Both functions return a list of human readable problem strings; an empty
list means the check passed.  Problem strings start with the repository
relative path and are stable enough to assert on.
"""

from __future__ import annotations

import os
import re
import subprocess
import unicodedata
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

__all__ = [
    "ALLOWED_MODIFIED_DOCS",
    "ALLOWED_NEW_FILES",
    "ALLOWED_NEW_PREFIXES",
    "docs_check",
    "scope_check",
]

#: The only existing files whose *content* may change.
ALLOWED_MODIFIED_DOCS = frozenset(
    {
        "README.md",
        "apps/README.md",
        "docs/README.md",
        "infrastructure/README.md",
        "tests/README.md",
        "wiki/README.md",
    }
)

#: New root-level files that are allowed in addition to ``harness/**``.
ALLOWED_NEW_FILES = frozenset({"AGENTS.md"})

#: New files below these prefixes are allowed.
ALLOWED_NEW_PREFIXES = ("harness/",)

_MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})

_IMAGE_SUFFIXES = frozenset(
    {
        ".avif",
        ".bmp",
        ".gif",
        ".heic",
        ".ico",
        ".jpeg",
        ".jpg",
        ".png",
        ".svg",
        ".tif",
        ".tiff",
        ".webp",
    }
)

_BINARY_SUFFIXES = _IMAGE_SUFFIXES | frozenset(
    {
        ".7z",
        ".a",
        ".avi",
        ".bin",
        ".bz2",
        ".class",
        ".db",
        ".dll",
        ".doc",
        ".docx",
        ".dylib",
        ".eot",
        ".exe",
        ".gz",
        ".jar",
        ".jks",
        ".keystore",
        ".kdbx",
        ".mov",
        ".mp3",
        ".mp4",
        ".o",
        ".otf",
        ".ovpn",
        ".pdf",
        ".p12",
        ".pfx",
        ".pptx",
        ".pyc",
        ".pyo",
        ".rar",
        ".so",
        ".sqlite",
        ".sqlite3",
        ".tar",
        ".tgz",
        ".ttf",
        ".war",
        ".wav",
        ".whl",
        ".woff",
        ".woff2",
        ".xls",
        ".xlsx",
        ".xz",
        ".zip",
    }
)

#: ``token`` is deliberately matched as a whole path segment/word so that
#: ordinary prose or code identifiers such as ``tokenizer`` are not flagged.
_SECRET_NAME = re.compile(
    r"(^|[._-])(secret|secrets|credential|credentials|passwd|password|"
    r"private[-_]?key|api[-_]?key|token)(\.|$)",
    re.IGNORECASE,
)
_SECRET_FILE = re.compile(
    r"(^\.env(\..*)?$|^\.npmrc$|^\.netrc$|^\.pgpass$|^\.htpasswd$|"
    r"^id_(rsa|dsa|ecdsa|ed25519).*$|.*\.(pem|key|p12|pfx|jks|keystore|kdbx|ovpn)$)",
    re.IGNORECASE,
)
_SECRET_DIRS = frozenset({"secrets", "private", "fixtures-private", ".ssh", ".gnupg"})

#: An allowed source file larger than this is treated as a suspicious artifact.
_MAX_FILE_BYTES = 2_000_000

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+[ \t]*)?$")
_SETEXT_RE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_REF_DEF_RE = re.compile(r"^ {0,3}\[([^\]\n]+)\]:[ \t]*(<[^>\n]*>|\S+)", re.MULTILINE)
_HTML_ANCHOR_RE = re.compile(
    r"""<a\s[^>]*\bname\s*=\s*["']([^"']+)["']|<[^>]*\bid\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")


class _GitError(RuntimeError):
    """Raised when a required git invocation fails."""


# ---------------------------------------------------------------------------
# Markdown helpers
# ---------------------------------------------------------------------------


def _blank(text: str) -> str:
    """Replace every character except line breaks with a space."""
    return "".join(ch if ch in "\r\n" else " " for ch in text)


def _mask_non_content(text: str, *, inline_code: bool = True) -> str:
    """Blank fenced code (and optionally inline code/comments), keeping offsets."""
    masked_lines = []
    fence: str | None = None
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        match = _FENCE_RE.match(body)
        if fence is None:
            if match:
                fence = match.group(1)
                masked_lines.append(_blank(line))
            else:
                masked_lines.append(line)
            continue
        if (
            match
            and match.group(1)[0] == fence[0]
            and len(match.group(1)) >= len(fence)
            and not match.group(2).strip()
        ):
            fence = None
        masked_lines.append(_blank(line))
    masked = "".join(masked_lines)
    masked = re.sub(r"<!--.*?-->", lambda m: _blank(m.group(0)), masked, flags=re.DOTALL)
    if inline_code:
        masked = re.sub(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)", lambda m: _blank(m.group(0)), masked)
    return masked


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _matching_bracket(text: str, start: int) -> int | None:
    depth = 0
    i = start
    size = len(text)
    while i < size:
        char = text[i]
        if char == "\\":
            i += 2
            continue
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return i
        elif char == "\n" and i + 1 < size and text[i + 1] == "\n":
            return None
        i += 1
    return None


def _parse_destination(text: str, open_paren: int) -> tuple[str | None, int]:
    """Parse ``(destination "optional title")``; return (dest, next offset)."""
    size = len(text)
    i = open_paren + 1
    while i < size and text[i] in " \t\r\n":
        i += 1
    if i < size and text[i] == "<":
        end = text.find(">", i + 1)
        if end == -1:
            return None, i
        destination = text[i + 1 : end]
        i = end + 1
    else:
        start = i
        depth = 0
        while i < size:
            char = text[i]
            if char == "\\" and i + 1 < size:
                i += 2
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    break
                depth -= 1
            elif char in " \t\r\n" and depth == 0:
                break
            i += 1
        destination = text[start:i]
    while i < size and text[i] in " \t\r\n":
        i += 1
    if i < size and text[i] in "\"'(":
        closing = ")" if text[i] == "(" else text[i]
        end = text.find(closing, i + 1)
        if end == -1:
            return None, i
        i = end + 1
        while i < size and text[i] in " \t\r\n":
            i += 1
    if i < size and text[i] == ")":
        return destination, i + 1
    return None, i


def _iter_links(masked: str):
    """Yield ``(line, destination, is_image)`` for inline links and images."""
    i = 0
    size = len(masked)
    while i < size:
        char = masked[i]
        if char == "\\":
            i += 2
            continue
        if char != "[":
            i += 1
            continue
        close = _matching_bracket(masked, i)
        if close is None:
            i += 1
            continue
        after = close + 1
        if after < size and masked[after] == "(":
            destination, end = _parse_destination(masked, after)
            if destination is not None:
                is_image = i > 0 and masked[i - 1] == "!"
                yield _line_of(masked, i), destination, is_image
                i = end
                continue
        i += 1
    for match in _REF_DEF_RE.finditer(masked):
        label = match.group(1)
        if label.startswith("^"):  # GitHub footnote, not a link target
            continue
        destination = match.group(2)
        if destination.startswith("<") and destination.endswith(">"):
            destination = destination[1:-1]
        yield _line_of(masked, match.start()), destination, False


def _heading_text(text: str) -> str:
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\\([\\`*_{}\[\]()#+\-.!])", r"\1", text)
    text = text.replace("**", "").replace("~~", "").replace("*", "")
    text = re.sub(r"(?<![\w])_([^_\n]+)_(?![\w])", r"\1", text)
    return text.strip()


def _slugify(text: str) -> str:
    lowered = _heading_text(text).strip().casefold()
    kept = []
    for char in lowered:
        if char.isalnum() or char in "-_ ":
            kept.append(char)
        elif unicodedata.category(char) == "So":  # GitHub keeps emoji
            kept.append(char)
    return "".join(kept).replace(" ", "-")


def _headings(masked: str) -> list[str]:
    lines = masked.splitlines()
    headings: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        match = _HEADING_RE.match(line)
        if match:
            headings.append(match.group(2))
            index += 1
            continue
        if (
            line.strip()
            and index + 1 < len(lines)
            and _SETEXT_RE.match(lines[index + 1])
            and not _HEADING_RE.match(line)
        ):
            headings.append(line.strip())
            index += 2
            continue
        index += 1
    return headings


def _anchor_set(path: Path) -> frozenset[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    masked = _mask_non_content(text, inline_code=False)
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    for heading in _headings(masked):
        slug = _slugify(heading)
        if not slug:
            continue
        occurrence = counts.get(slug, 0)
        anchors.add(slug if occurrence == 0 else f"{slug}-{occurrence}")
        counts[slug] = occurrence + 1
    for name, identifier in _HTML_ANCHOR_RE.findall(text):
        value = name or identifier
        if value:
            anchors.add(value)
            anchors.add(f"user-content-{value}")
    return frozenset(anchor.casefold() for anchor in anchors)


def _within(root: Path, path: Path) -> bool:
    return path == root or root in path.parents


def _relative(root: Path, value: str) -> str | None:
    """Normalise a caller supplied path to a repository relative POSIX path."""
    pure = PurePosixPath(value.replace("\\", "/"))
    if pure.is_absolute():
        try:
            return Path(pure).resolve().relative_to(root).as_posix()
        except ValueError:
            return None
    if any(part in (".", "") for part in pure.parts) or ".." in pure.parts:
        resolved = (root / Path(*pure.parts)).resolve()
        if not _within(root, resolved):
            return None
        return resolved.relative_to(root).as_posix()
    return pure.as_posix()


def _check_target(
    root: Path,
    source: Path,
    source_rel: str,
    line: int,
    destination: str,
    is_image: bool,
    anchors: dict[Path, frozenset[str]],
) -> str | None:
    destination = destination.strip()
    if not destination or destination == "#":
        return None
    if destination.startswith("<") and destination.endswith(">"):
        destination = destination[1:-1].strip()
    if _SCHEME_RE.match(destination) or destination.startswith("//"):
        return None

    path_part, _, fragment = destination.partition("#")
    path_part = path_part.split("?", 1)[0]
    fragment = unquote(fragment, errors="replace")

    if path_part:
        decoded = unquote(path_part, errors="replace")
        if decoded.startswith("/"):
            target = root / decoded.lstrip("/")
        else:
            target = source.parent / decoded
        resolved = target.resolve()
        if not _within(root, resolved):
            return f"{source_rel}:{line}: link '{destination}' escapes the repository root"
        if not target.exists():
            return f"{source_rel}:{line}: broken link '{destination}' (file not found)"
        target = resolved
    else:
        target = source.resolve()

    if target.is_dir():
        target = target / "README.md"
        if not target.is_file():
            return None
    if not target.is_file():
        return f"{source_rel}:{line}: broken link '{destination}' (not a file)"

    if not fragment or is_image:
        return None
    if target.suffix.casefold() not in _MARKDOWN_SUFFIXES:
        return None
    known = anchors.get(target)
    if known is None:
        try:
            known = _anchor_set(target)
        except OSError:
            return f"{source_rel}:{line}: cannot read link target '{destination}'"
        anchors[target] = known
    wanted = fragment.casefold()
    if wanted.startswith("user-content-"):
        wanted = wanted[len("user-content-") :]
    if wanted not in known:
        return f"{source_rel}:{line}: missing anchor '#{fragment}' in '{destination}'"
    return None


def docs_check(root: Path, paths: list[str]) -> list[str]:
    """Return every broken internal link or anchor in ``paths``.

    ``paths`` may be repository relative or absolute; every file is read
    through symlinks only while the resolved target stays inside ``root``.
    Duplicate problems are never collapsed: a file reached twice is checked
    once, but all of its broken links are reported.
    """
    repo = Path(root).resolve()
    problems: list[str] = []
    seen: set[str] = set()
    anchors: dict[Path, frozenset[str]] = {}

    for supplied in paths:
        rel = _relative(repo, str(supplied))
        if rel is None:
            problems.append(f"{supplied}: path is outside the repository root")
            continue
        if rel in seen:
            continue
        seen.add(rel)

        path = repo / rel
        resolved = path.resolve()
        if not _within(repo, resolved):
            problems.append(f"{rel}: symlink escapes the repository root")
            continue
        if not resolved.is_file():
            problems.append(f"{rel}: file not found")
            continue
        if resolved.suffix.casefold() not in _MARKDOWN_SUFFIXES:
            problems.append(f"{rel}: not a Markdown file")
            continue
        try:
            text = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            problems.append(f"{rel}: cannot read file ({exc.strerror or exc})")
            continue

        masked = _mask_non_content(text)
        for line, destination, is_image in _iter_links(masked):
            problem = _check_target(
                repo, resolved, rel, line, destination, is_image, anchors
            )
            if problem is not None:
                problems.append(problem)
    return problems


# ---------------------------------------------------------------------------
# Git scope helpers
# ---------------------------------------------------------------------------


def _git(root: Path, *args: str) -> bytes:
    process = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(root), *args],
        capture_output=True,
    )
    if process.returncode != 0:
        detail = process.stderr.decode("utf-8", "replace").strip()
        first = detail.splitlines()[0] if detail else ""
        raise _GitError(first or f"git exited with status {process.returncode}")
    return process.stdout


class _Entry:
    __slots__ = ("status", "old_mode", "new_mode", "old_path", "path")

    def __init__(
        self, status: str, old_mode: str, new_mode: str, old_path: str, path: str
    ) -> None:
        self.status = status
        self.old_mode = old_mode
        self.new_mode = new_mode
        self.old_path = old_path
        self.path = path


def _parse_raw(raw: bytes) -> list[_Entry]:
    fields = raw.split(b"\0")
    entries: list[_Entry] = []
    index = 0
    while index < len(fields):
        header = fields[index]
        if not header.startswith(b":"):
            index += 1
            continue
        meta = header[1:].decode("ascii", "replace").split(" ")
        if len(meta) < 5:
            index += 1
            continue
        old_mode, new_mode, _old_sha, _new_sha, status = meta[:5]
        letter = status[:1]
        if letter in ("R", "C"):
            if index + 2 >= len(fields):
                break
            old_path = os.fsdecode(fields[index + 1])
            path = os.fsdecode(fields[index + 2])
            index += 3
        else:
            if index + 1 >= len(fields):
                break
            path = os.fsdecode(fields[index + 1])
            old_path = path
            index += 2
        entries.append(_Entry(letter, old_mode, new_mode, old_path, path))
    return entries


def _secret_like(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    if any(part.casefold() in _SECRET_DIRS or part.startswith(".env") for part in parts):
        return True
    name = parts[-1] if parts else rel
    return bool(_SECRET_NAME.search(name) or _SECRET_FILE.match(name))


def _artifact_problems(root: Path, rel: str) -> list[str]:
    """Safety problems for an otherwise allowed file, without reading secrets."""
    if _secret_like(rel):
        return ["suspicious secret-like path is not allowed"]

    reasons: list[str] = []
    suffix = PurePosixPath(rel).suffix.casefold()
    if suffix in _IMAGE_SUFFIXES:
        reasons.append("image changes are not allowed")
    elif suffix in _BINARY_SUFFIXES:
        reasons.append("binary files are not allowed")

    path = root / rel
    resolved = path.resolve()
    if not _within(root, resolved):
        reasons.append("path escapes the repository root")
        return reasons
    if path.is_symlink():
        reasons.append("symlinks are not allowed")
        return reasons
    if not resolved.is_file():
        reasons.append("not a regular file")
        return reasons
    try:
        size = resolved.stat().st_size
    except OSError:
        reasons.append("cannot stat file")
        return reasons
    if size > _MAX_FILE_BYTES:
        reasons.append("file is suspiciously large")
        return reasons
    try:
        with resolved.open("rb") as handle:
            chunk = handle.read(8192)
    except OSError:
        reasons.append("cannot read file")
        return reasons
    if b"\0" in chunk:
        reasons.append("binary content is not allowed")
    return reasons


def _is_allowed_new(rel: str) -> bool:
    if rel in ALLOWED_NEW_FILES:
        return True
    return any(
        rel.startswith(prefix) and len(rel) > len(prefix) for prefix in ALLOWED_NEW_PREFIXES
    )


def _judge(entry: _Entry, root: Path) -> list[str]:
    rel = entry.path
    reasons: list[str] = []

    if entry.status != "A" and entry.old_mode != entry.new_mode:
        reasons.append(f"mode change {entry.old_mode} -> {entry.new_mode} is not allowed")

    if entry.status == "A":
        if entry.new_mode not in {"100644", "100755"}:
            reasons.append("new file must be a regular file, not a symlink or submodule")
        if not _is_allowed_new(rel):
            reasons.append("new file is outside harness/** and root AGENTS.md")
    elif entry.status == "M":
        if rel not in ALLOWED_MODIFIED_DOCS:
            reasons.append("modification is not allowlisted")
    elif entry.status == "D":
        reasons.append("deletion is not allowed")
    elif entry.status in ("R", "C"):
        kind = "rename" if entry.status == "R" else "copy"
        reasons.append(f"{kind} from '{entry.old_path}' is not allowed")
    elif entry.status == "T":
        reasons.append("file type change is not allowed")
    else:
        reasons.append(f"change type '{entry.status}' is not allowed")

    if entry.status in ("A", "M"):
        reasons.extend(_artifact_problems(root, rel))
    if not reasons:
        return []
    return [f"{rel}: {'; '.join(reasons)}"]


def scope_check(root: Path, base: str) -> list[str]:
    """Report every working tree change outside the strict allowlist.

    ``base`` is any git revision.  Tracked changes are read with
    ``git diff --raw`` (modes included) and untracked, non-ignored files are
    added from ``git ls-files --others``.  Nothing outside the worktree is
    read; secret-like paths are rejected by name and never opened.
    """
    repo = Path(root).resolve()
    try:
        top = Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").strip())).resolve()
        if top != repo:
            return [f"{repo}: not the root of a Git worktree"]
        _git(repo, "rev-parse", "--verify", f"{base}^{{commit}}")
        raw = _git(repo, "diff", "--raw", "-z", "--find-renames", "--no-ext-diff", base, "--")
        untracked = _git(repo, "ls-files", "--others", "--exclude-standard", "-z")
    except _GitError as exc:
        return [f"git: {exc}"]

    problems: list[str] = []
    for entry in _parse_raw(raw):
        problems.extend(_judge(entry, repo))

    for name in sorted({os.fsdecode(item) for item in untracked.split(b"\0") if item}):
        problems.extend(_judge(_Entry("A", "100644", "100644", name, name), repo))
    return problems
