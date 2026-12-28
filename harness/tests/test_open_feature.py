"""Exercise worktree creation using only disposable local Git repositories."""
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'ops' / 'open-feature.sh'


class OpenFeature(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / 'repo'
        self.root.mkdir()
        self.git('init', '-q', '-b', 'iiot-platform')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base', '--allow-empty')
        self.git('init', '-q', '--bare', str(self.base / 'remote'))
        self.git('remote', 'add', 'origin', str(self.base / 'remote'))
        self.git('push', '-qu', 'origin', 'iiot-platform')

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.root, capture_output=True, check=True)

    def open(self, task):
        return subprocess.run(['sh', str(SCRIPT), task], cwd=self.root, capture_output=True, text=True)

    def test_create_and_resume_without_switching_main(self):
        path = self.base / 'worktrees' / 'sample'
        for _ in range(2):
            result = self.open('sample')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), str(path))
        self.assertEqual(self.git('branch', '--show-current').stdout.strip(), b'iiot-platform')
        self.assertEqual(self.git('-C', str(path), 'branch', '--show-current').stdout.strip(), b'feature/sample')

    def test_delivery_context_in_small_budget(self):
        from harness.query import context
        root = SCRIPT.parents[2]
        result = context(root, 'đã merge chưa deploy, quy trình bàn giao', None, 2200)
        self.assertIn('## Flow: feature-delivery', result)
        self.assertIn('harness/runbooks/feature-delivery.md', result)
        self.assertLessEqual(len(result.encode()), 2200)

    def test_stale_main_does_not_branch(self):
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'local-only', '--allow-empty')
        result = self.open('stale')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Sync the clean iiot-platform checkout', result.stderr)
        self.assertFalse((self.base / 'worktrees' / 'stale').exists())

    def test_dirty_unrelated_path_remote_collision_and_invalid_id(self):
        self.assertNotEqual(self.open('../bad').returncode, 0)
        p = self.root / 'user-file'; p.write_text('keep')
        self.assertNotEqual(self.open('busy').returncode, 0)
        self.assertEqual(p.read_text(), 'keep'); p.unlink()
        path = self.base / 'worktrees' / 'busy'; path.mkdir(parents=True)
        self.assertNotEqual(self.open('busy').returncode, 0)
        self.git('push', 'origin', 'HEAD:refs/heads/feature/existing')
        self.assertNotEqual(self.open('existing').returncode, 0)
        self.assertFalse((path.parent / 'existing').exists())
