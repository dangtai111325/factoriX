"""Tests for :mod:`harness.checks`.

Run on the VPS from the worktree root::

    python3 harness/tests/test_checks.py
    python3 -m unittest discover -s harness/tests -p 'test_checks.py'

The suite is pure standard library and builds its fixtures in temporary
directories; it never touches the product tree, the real repository or CI.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import checks  # noqa: E402  (path bootstrap must run first)

DOCS = (
    "README.md",
    "apps/README.md",
    "docs/README.md",
    "infrastructure/README.md",
    "tests/README.md",
    "wiki/README.md",
)
IMAGE_COUNT = 33


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_bytes(root: Path, rel: str, payload: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


class TempRepoCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def git(self, *args: str) -> str:
        process = subprocess.run(
            ["git", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            process.returncode, 0, f"git {' '.join(args)} failed: {process.stderr}"
        )
        return process.stdout.strip()


class DocsCheckTests(TempRepoCase):
    def check(self, *paths: str) -> list[str]:
        return checks.docs_check(self.root, list(paths))

    def test_accepts_valid_internal_links_and_unicode_anchors(self) -> None:
        write(
            self.root,
            "README.md",
            "\n".join(
                [
                    "# Home",
                    "",
                    "[guide](docs/guide.md#cài-đặt)",
                    "[encoded](docs/guide.md#c%C3%A0i-%C4%91%E1%BA%B7t)",
                    '[title](docs/guide.md?plain=1#CÀI-ĐẶT "Guide")',
                    "[dir](apps/)",
                    "[self](#home)",
                    "[reference][g]",
                    "![logo](assets/logo.png)",
                    "",
                    '[g]: docs/guide.md#cài-đặt "ref title"',
                    "",
                ]
            ),
        )
        write(self.root, "docs/guide.md", "# Guide\n\n## Cài đặt\n\nBody.\n")
        write(self.root, "apps/README.md", "# Apps\n")
        write_bytes(self.root, "assets/logo.png", b"\x89PNG\r\n\x1a\n")

        self.assertEqual(self.check("README.md"), [])

    def test_reports_broken_file_missing_anchor_and_missing_image(self) -> None:
        write(
            self.root,
            "README.md",
            "\n".join(
                [
                    "[gone](missing.md)",
                    "[anchor](docs/guide.md#nope)",
                    "![image](assets/none.png)",
                ]
            ),
        )
        write(self.root, "docs/guide.md", "# Guide\n")

        problems = self.check("README.md")
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("broken link 'missing.md'", problems[0])
        self.assertIn("missing anchor '#nope'", problems[1])
        self.assertIn("broken link 'assets/none.png'", problems[2])

    def test_ignores_fenced_code_inline_code_and_html_comments(self) -> None:
        write(
            self.root,
            "README.md",
            "\n".join(
                [
                    "# Home",
                    "",
                    "```text",
                    "[fenced](missing-one.md)",
                    "```",
                    "~~~~",
                    "[tilde](missing-two.md)",
                    "~~~~",
                    "",
                    "Inline `[code](missing-three.md)` is not a link.",
                    "<!-- [comment](missing-four.md) -->",
                    "",
                ]
            ),
        )
        self.assertEqual(self.check("README.md"), [])

    def test_duplicate_headings_and_explicit_anchors(self) -> None:
        write(
            self.root,
            "README.md",
            "\n".join(
                [
                    "[first](docs/target.md#same)",
                    "[second](docs/target.md#same-1)",
                    "[third](docs/target.md#same-2)",
                    "[custom](docs/target.md#custom-anchor)",
                ]
            ),
        )
        write(
            self.root,
            "docs/target.md",
            "\n".join(
                [
                    "## Same",
                    "",
                    "## Same",
                    "",
                    '<a name="custom-anchor"></a>',
                    "",
                    "## Other",
                    "",
                ]
            ),
        )

        problems = self.check("README.md")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("missing anchor '#same-2'", problems[0])

    def test_links_through_symlinks_cannot_escape_the_root(self) -> None:
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        write_bytes(Path(outside.name), "outside.md", b"# Outside\n")
        link = self.root / "escape.md"
        try:
            os.symlink(Path(outside.name) / "outside.md", link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")

        write(self.root, "README.md", "[out](escape.md)\n")

        problems = self.check("README.md")
        self.assertTrue(problems, "escaping symlink must be reported")
        self.assertIn("escapes the repository root", problems[0])

    def test_reports_existing_baseline_breakage_without_suppression(self) -> None:
        write(self.root, "README.md", "[legacy](legacy/missing.md)\n")
        write(self.root, "wiki/README.md", "# Wiki\n\n[stale](../old/page.md)\n")

        problems = self.check("README.md", "wiki/README.md")
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(any("README.md:1" in item for item in problems))
        self.assertTrue(any("wiki/README.md:3" in item for item in problems))

    def test_accepts_absolute_paths_and_rejects_missing_or_non_markdown(self) -> None:
        write(self.root, "README.md", "# Home\n")
        write(self.root, "notes.txt", "plain\n")

        self.assertEqual(checks.docs_check(self.root, [str(self.root / "README.md")]), [])
        problems = checks.docs_check(self.root, ["missing.md", "notes.txt"])
        self.assertIn("missing.md: file not found", problems)
        self.assertIn("notes.txt: not a Markdown file", problems)

    def test_directory_link_with_anchor_uses_readme(self) -> None:
        write(self.root, "README.md", "[apps](apps/#apps)\n")
        write(self.root, "apps/README.md", "# Apps\n")
        self.assertEqual(self.check("README.md"), [])

    def test_anchor_from_heading_with_inline_code(self) -> None:
        write(
            self.root,
            "README.md",
            "[api](docs/target.md#contract-apiv1users) "
            "[wrong](docs/target.md#contract-apiv1-users) "
            "[emphasis](docs/target.md#emphasis-title)\n",
        )
        write(
            self.root,
            "docs/target.md",
            "## Contract `api/v1/users`\n\n## _Emphasis_ Title\n",
        )

        problems = self.check("README.md")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("missing anchor '#contract-apiv1-users'", problems[0])


class ScopeCheckTests(TempRepoCase):
    def setUp(self) -> None:
        super().setUp()
        for rel in DOCS:
            write(self.root, rel, f"# {rel}\n\nBaseline.\n")
        write(self.root, "apps/app.py", "VALUE = 1\n")
        for number in range(1, IMAGE_COUNT + 1):
            write_bytes(
                self.root,
                f"wiki/images/{number:02d}.png",
                b"\x89PNG\r\n\x1a\n" + bytes([number]),
            )
        self.git("init", "-b", "main", "-q")
        self.git("config", "user.email", "harness@example.invalid")
        self.git("config", "user.name", "Harness Tests")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.autocrlf", "false")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "baseline")
        self.base = self.git("rev-parse", "HEAD")

    def test_allows_harness_tree_agents_md_and_six_docs(self) -> None:
        write(self.root, "harness/checks.py", '"""check module."""\n')
        write(self.root, "harness/tests/test_checks.py", "def test_ok():\n    assert True\n")
        write(self.root, "harness/tests/fixtures/notes.txt", "fixture\n")
        write(self.root, "harness/token_bucket.py", "CAPACITY = 1\n")
        write(self.root, "AGENTS.md", "# Instructions\n")
        for rel in DOCS:
            with (self.root / rel).open("a", encoding="utf-8") as handle:
                handle.write("\nUpdated.\n")

        self.assertEqual(checks.scope_check(self.root, self.base), [])

    def test_rejects_modification_outside_allowlist(self) -> None:
        write(self.root, "apps/app.py", "VALUE = 2\n")
        problems = checks.scope_check(self.root, self.base)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("apps/app.py", problems[0])
        self.assertIn("modification is not allowlisted", problems[0])

    def test_rejects_new_file_outside_harness(self) -> None:
        write(self.root, "notes.md", "# Notes\n")
        problems = checks.scope_check(self.root, self.base)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("notes.md", problems[0])
        self.assertIn("outside harness", problems[0])

    def test_allows_untracked_harness_file(self) -> None:
        write(self.root, "harness/new_module.py", "X = 1\n")
        self.assertEqual(checks.scope_check(self.root, self.base), [])

    def test_rejects_deletion_and_rename(self) -> None:
        (self.root / "apps/app.py").unlink()
        problems = checks.scope_check(self.root, self.base)
        self.assertTrue(any("deletion is not allowed" in item for item in problems), problems)

        self.git("checkout", "--", "apps/app.py")
        self.git("mv", "apps/app.py", "apps/moved.py")
        problems = checks.scope_check(self.root, self.base)
        self.assertTrue(any("rename from 'apps/app.py'" in item for item in problems), problems)

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are required")
    def test_rejects_mode_change(self) -> None:
        target = self.root / "README.md"
        target.chmod(0o755)

        problems = checks.scope_check(self.root, self.base)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("mode change 100644 -> 100755", problems[0])

    def test_rejects_all_thirty_three_image_changes(self) -> None:
        for number in range(1, IMAGE_COUNT + 1):
            write_bytes(
                self.root,
                f"wiki/images/{number:02d}.png",
                b"\x89PNG\r\n\x1a\nchanged" + bytes([number]),
            )

        problems = checks.scope_check(self.root, self.base)
        self.assertEqual(len(problems), IMAGE_COUNT, problems)
        self.assertTrue(all("image changes are not allowed" in item for item in problems))

    def test_rejects_binary_and_secret_named_artifacts(self) -> None:
        write_bytes(self.root, "harness/blob.py", b"HEADER\0binary")
        write(self.root, "harness/id_rsa", "not-read\n")
        write(self.root, "harness/.env", "TOKEN=value\n")

        problems = checks.scope_check(self.root, self.base)
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(any("binary content is not allowed" in item for item in problems))
        self.assertTrue(any("id_rsa" in item and "secret-like" in item for item in problems))
        self.assertTrue(any(".env" in item and "secret-like" in item for item in problems))

    def test_rejects_symlink_added_under_harness(self) -> None:
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        write_bytes(Path(outside.name), "payload.py", b"SECRET = 1\n")
        (self.root / "harness").mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(Path(outside.name) / "payload.py", self.root / "harness/link.py")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")

        problems = checks.scope_check(self.root, self.base)
        self.assertEqual(len(problems), 1, problems)
        self.assertTrue(
            "escape" in problems[0] or "symlink" in problems[0], problems[0]
        )

    def test_staged_changes_are_still_checked(self) -> None:
        write(self.root, "apps/app.py", "VALUE = 3\n")
        self.git("add", "apps/app.py")
        problems = checks.scope_check(self.root, self.base)
        self.assertTrue(any("modification is not allowlisted" in item for item in problems))

    def test_allows_staged_regular_additions(self) -> None:
        write(self.root, "AGENTS.md", "# Task rules\n")
        write(self.root, "harness/new.py", "VALUE = 1\n")
        self.git("add", "AGENTS.md", "harness/new.py")
        self.assertEqual(checks.scope_check(self.root, self.base), [])

    def test_reports_unresolvable_base(self) -> None:
        problems = checks.scope_check(self.root, "does-not-exist")
        self.assertEqual(len(problems), 1, problems)
        self.assertTrue(problems[0].startswith("git:"), problems)


if __name__ == "__main__":
    unittest.main(verbosity=2)
