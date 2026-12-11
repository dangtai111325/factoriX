"""Delivery evidence ledger: synthetic repositories, no network, CI, git or deploy."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from harness import delivery, tasks

HEAD = 'a' * 40
MERGED = 'c' * 40
OTHER = 'b' * 40


class DeliveryFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'repo'
        self.root.mkdir()
        self.state = Path(self.tmp.name) / 'state'
        self.git('init', '-q', '-b', 'test/delivery')
        self.write('demo.py', 'def ping():\n    return 1\n')
        self.git('add', 'demo.py')
        self.git('-c', 'user.email=fixture@example.invalid', '-c', 'user.name=Fixture', 'commit', '-qm', 'base')
        tasks.start(self.root, self.state, 'd', 'Delivery fixture', 'standard')

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), *args], check=True, capture_output=True).stdout

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')

    def approve(self, files=('demo.py',), worktree='existing', target='deploy', backup='none',
                acceptance='stage checks pass and the merged SHA is on the VPS'):
        return delivery.plan(self.root, self.state, 'd', 'delivery evidence command; VPS sync of the merged SHA',
                             'owner', 'owner message 2026-12-11', worktree, target, backup,
                             list(files), acceptance)

    def record(self, stage, result='PASS', **fields):
        pairs = [f'{name}={value}' for name, value in fields.items()]
        return delivery.record(self.root, self.state, 'd', stage, result, 'fixture source', pairs)

    def all_stages(self, target='deploy', head=HEAD, merged=MERGED):
        self.record('ci', commit=head, provider='github-actions', run='42', conclusion='success')
        self.record('merge', commit=merged, source_head=head, branch='feature/x', pr='7')
        self.record('sync', revision=merged, target='vps worktree', method='git rev-parse HEAD')
        if target == 'deploy':
            self.record('deploy', revision=merged, environment='production', service='center')
        self.record('postdeploy', check='health endpoint', observed='200 OK')
        self.record('cleanup', scope='temporary worktree', residual='none')
        return delivery.status(self.root, self.state, 'd')

    def test_plan_is_owner_attestation_never_verified(self):
        base = (self.root, self.state, 'd')
        with self.assertRaisesRegex(ValueError, '1–500 single-line'):
            delivery.plan(*base, '', 'owner', 'ref', 'existing', 'deploy', 'none', [])
        with self.assertRaisesRegex(ValueError, '1–200 single-line'):
            delivery.plan(*base, 'scoped plan', '', 'ref', 'existing', 'deploy', 'none', [])
        out = self.approve()
        self.assertFalse(out['plan']['approval']['verified'])
        self.assertIn('cannot authenticate', out['plan']['approval']['note'])
        self.assertEqual(out['plan']['stages'], list(delivery.REQUIRED))
        self.assertFalse(out['evidence_complete'])
        self.assertEqual(out['missing'], list(delivery.REQUIRED))
        with self.assertRaisesRegex(ValueError, 'no credentials'):
            delivery.plan(*base, 'scoped plan', 'owner token abc', 'ref', 'existing', 'deploy', 'none', [])

    def test_plan_records_owner_choices_once(self):
        out = self.approve(worktree='new', target='checkout', backup='scoped:pg dump of dashboards',
                           acceptance='merged SHA on the VPS matches local and docs render')
        plan = out['plan']
        self.assertEqual(plan['worktree_mode'], 'new')
        self.assertEqual(plan['target'], 'checkout')
        self.assertEqual(plan['backup'], 'scoped:pg dump of dashboards')
        self.assertIn('docs render', plan['acceptance'])
        self.assertEqual(plan['stages'], list(delivery.TARGETS['checkout']))
        self.assertEqual(out['target'], 'checkout')

    def test_plan_rejects_bad_choices(self):
        base = (self.root, self.state, 'd', 'scoped plan', 'owner', 'ref')
        with self.assertRaisesRegex(ValueError, 'worktree must be'):
            delivery.plan(*base, 'branch', 'deploy', 'none', [])
        with self.assertRaisesRegex(ValueError, 'target must be'):
            delivery.plan(*base, 'existing', 'docker', 'none', [])
        with self.assertRaisesRegex(ValueError, 'backup must be'):
            delivery.plan(*base, 'existing', 'deploy', 'everything', [])
        with self.assertRaisesRegex(ValueError, 'backup scope'):
            delivery.plan(*base, 'existing', 'deploy', 'scoped:', [])

    def test_main_accepts_local_task_and_ledger_but_not_remote_delivery(self):
        self.git('branch', '-m', 'main')
        task = tasks.start(self.root, self.state, 'local-main', 'Local fix', 'standard')
        self.assertEqual(task['branch'], 'main')
        self.assertEqual(tasks.resume(self.root, self.state, 'local-main')['worktree'], str(self.root))
        result = self.approve(target='local')
        self.assertEqual(result['plan']['stages'], ['local', 'cleanup'])
        with self.assertRaisesRegex(ValueError, 'not on main'):
            self.approve()

    def test_detached_head_is_not_a_local_task_branch(self):
        self.git('checkout', '-q', '--detach', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'detached HEAD'):
            tasks.start(self.root, self.state, 'detached', 'Local fix', 'standard')
        with self.assertRaisesRegex(ValueError, 'named branch'):
            self.approve(target='local')

    def test_plan_files_are_optional_and_checked(self):
        self.assertTrue(self.approve(files=())['plan'])
        with self.assertRaisesRegex(ValueError, 'repository-relative'):
            self.approve(files=('../outside.py',))
        with self.assertRaisesRegex(ValueError, 'not a readable'):
            self.approve(files=('missing.py',))
        self.write('.env', 'SECRET=fake')
        with self.assertRaisesRegex(ValueError, 'excluded'):
            self.approve(files=('.env',))

    def test_plan_can_be_corrected_before_evidence(self):
        self.approve()
        self.write('other.py', 'VALUE = 1\n')
        out = self.approve(files=('demo.py', 'other.py'), backup='both')
        self.assertEqual(out['plan']['files'], ['demo.py', 'other.py'])
        self.assertEqual(out['plan']['backup'], 'both')
        self.assertEqual(out['records'], [])
        self.assertFalse(out['plan']['approval']['verified'])

    def test_plan_cannot_change_after_evidence(self):
        self.approve()
        self.record('ci', commit=HEAD, provider='gh', run='1', conclusion='success')
        with self.assertRaisesRegex(ValueError, 'evidence already recorded'):
            self.approve()

    def test_record_needs_plan(self):
        with self.assertRaisesRegex(ValueError, 'no approved plan'):
            self.record('ci', commit=HEAD, provider='gh', run='1', conclusion='success')

    def test_fields_are_validated_per_stage(self):
        self.approve()
        with self.assertRaisesRegex(ValueError, 'unknown field'):
            self.record('ci', commit=HEAD, provider='gh', run='1', conclusion='success', log='dump')
        with self.assertRaisesRegex(ValueError, 'PASS needs fields'):
            self.record('ci', commit=HEAD, provider='gh')
        with self.assertRaisesRegex(ValueError, '40-character'):
            self.record('ci', commit='abc123', provider='gh', run='1', conclusion='success')
        with self.assertRaisesRegex(ValueError, 'must be one of'):
            self.record('ci', commit=HEAD, provider='gh', run='1', conclusion='maybe')
        with self.assertRaisesRegex(ValueError, 'residual=none'):
            self.record('cleanup', scope='worktree', residual='open PR')
        with self.assertRaisesRegex(ValueError, 'single-line'):
            delivery.record(self.root, self.state, 'd', 'ci', 'PASS', 'line one\nline two', ['commit=' + HEAD])
        with self.assertRaisesRegex(ValueError, 'status must be one of'):
            delivery.record(self.root, self.state, 'd', 'ci', 'OK', 'fixture', ['commit=' + HEAD])
        with self.assertRaisesRegex(ValueError, 'KEY=VALUE'):
            delivery.record(self.root, self.state, 'd', 'ci', 'PASS', 'fixture', ['commit'])

    def test_stage_order_is_enforced(self):
        self.approve()
        with self.assertRaisesRegex(ValueError, 'earlier stage evidence first: ci'):
            self.record('merge', commit=MERGED, source_head=HEAD, branch='b', pr='1')

    def test_deploy_target_requires_deploy(self):
        self.approve(target='deploy')
        self.record('ci', commit=HEAD, provider='gh', run='1', conclusion='success')
        self.record('merge', commit=MERGED, source_head=HEAD, branch='feature/x', pr='7')
        self.record('sync', revision=MERGED, target='vps worktree', method='git rev-parse HEAD')
        self.assertEqual(delivery.status(self.root, self.state, 'd')['missing'],
                         ['deploy', 'postdeploy', 'cleanup'])
        with self.assertRaisesRegex(ValueError, 'earlier stage evidence first: deploy'):
            self.record('postdeploy', check='health', observed='200 OK')
        self.assertTrue(self.all_stages(target='deploy')['evidence_complete'])

    def test_checkout_target_completes_without_deploy(self):
        self.approve(target='checkout', backup='pg')
        out = self.all_stages(target='checkout')
        self.assertTrue(out['evidence_complete'])
        self.assertEqual([record['stage'] for record in out['records']],
                         ['ci', 'merge', 'sync', 'postdeploy', 'cleanup'])
        self.assertEqual(out['missing'], [])
        with self.assertRaisesRegex(ValueError, 'target is checkout'):
            self.record('deploy', revision=MERGED, environment='production', service='center')

    def test_local_target_fast_track(self):
        out = self.approve(worktree='existing', target='local', backup='none')
        self.assertEqual(out['plan']['stages'], ['local', 'cleanup'])
        self.assertEqual(out['target'], 'local')
        out = self.record('local', revision=HEAD, check='python3 -B -m unittest harness.tests.test_delivery',
                          observed='25 tests OK')
        self.assertFalse(out['evidence_complete'])
        self.assertEqual(out['missing'], ['cleanup'])
        self.assertIn('no push, merge, remote CI', out['note'])
        out = self.record('cleanup', scope='temporary files', residual='none')
        self.assertTrue(out['evidence_complete'])
        self.assertEqual([record['stage'] for record in out['records']], ['local', 'cleanup'])

    def test_local_target_refuses_new_worktree_and_remote_stages(self):
        with self.assertRaisesRegex(ValueError, 'existing task worktree'):
            self.approve(target='local', worktree='new')
        self.approve(target='local')
        with self.assertRaisesRegex(ValueError, 'no Docker deployment'):
            self.record('deploy', revision=HEAD, environment='production', service='center')
        with self.assertRaisesRegex(ValueError, 'no post-merge CI'):
            self.record('ci-postmerge', commit=HEAD, provider='gh', run='1', conclusion='success')
        for stage, fields in (('ci', {'commit': HEAD, 'provider': 'gh', 'run': '1', 'conclusion': 'success'}),
                              ('merge', {'commit': HEAD, 'source_head': HEAD, 'branch': 'b', 'pr': '1'}),
                              ('sync', {'revision': HEAD, 'target': 'vps', 'method': 'git rev-parse HEAD'})):
            with self.assertRaisesRegex(ValueError, 'local verification only'):
                self.record(stage, **fields)

    def test_local_target_requires_exact_revision(self):
        self.approve(target='local')
        with self.assertRaisesRegex(ValueError, '40-character'):
            self.record('local', revision='HEAD', check='tests', observed='ok')

    def test_complete_evidence_is_not_closure(self):
        self.approve()
        out = self.all_stages()
        self.assertTrue(out['evidence_complete'])
        self.assertEqual(out['missing'], [])
        self.assertEqual(out['not_passed'], [])
        self.assertEqual(out['conflicts'], [])
        self.assertEqual(out['administrative_close']['permission'], 'human-only')
        self.assertFalse(out['administrative_close']['performed'])
        self.assertEqual(tasks.resume(self.root, self.state, 'd')['phase'], 'active')
        with self.assertRaises(ValueError):
            tasks.close(self.root, self.state, 'd')

    def test_ci_head_may_differ_from_merged_commit(self):
        self.approve()
        out = self.all_stages(head=HEAD, merged=MERGED)
        self.assertNotEqual(HEAD, MERGED)
        self.assertTrue(out['evidence_complete'])
        self.assertEqual(out['conflicts'], [])

    def test_merge_source_head_must_match_ci(self):
        self.approve()
        self.all_stages()
        self.record('merge', commit=MERGED, source_head=OTHER, branch='feature/x', pr='7')
        out = delivery.status(self.root, self.state, 'd')
        self.assertFalse(out['evidence_complete'])
        self.assertTrue(any('merge.source_head' in item for item in out['conflicts']))

    def test_sync_and_deploy_must_match_merged_commit(self):
        self.approve()
        self.all_stages()
        self.record('sync', revision=HEAD, target='vps worktree', method='git rev-parse HEAD')
        out = delivery.status(self.root, self.state, 'd')
        self.assertFalse(out['evidence_complete'])
        self.assertTrue(any('sync.revision must equal merge.commit' in item for item in out['conflicts']))

    def test_postmerge_ci_is_separate(self):
        self.approve()
        self.all_stages()
        out = self.record('ci-postmerge', commit=MERGED, provider='github-actions', run='43', conclusion='success')
        self.assertTrue(out['evidence_complete'])
        self.assertEqual([record['stage'] for record in out['records']],
                         ['ci', 'merge', 'ci-postmerge', 'sync', 'deploy', 'postdeploy', 'cleanup'])
        self.record('ci-postmerge', commit=OTHER, provider='github-actions', run='43', conclusion='success')
        out = delivery.status(self.root, self.state, 'd')
        self.assertFalse(out['evidence_complete'])
        self.assertTrue(any('ci-postmerge.commit' in item for item in out['conflicts']))

    def test_non_pass_required_stage_is_never_complete(self):
        self.approve()
        for result, conclusion in (('FAIL', 'failure'), ('BLOCKED', 'cancelled'), ('SKIP', 'cancelled')):
            self.record('ci', result, commit=HEAD, provider='gh', run='1', conclusion=conclusion)
            out = delivery.status(self.root, self.state, 'd')
            self.assertFalse(out['evidence_complete'], result)
            self.assertIn(f'ci={result}', out['not_passed'])

    def test_missing_stage_keeps_evidence_incomplete(self):
        self.approve()
        self.record('ci', commit=HEAD, provider='gh', run='1', conclusion='success')
        self.record('merge', commit=MERGED, source_head=HEAD, branch='feature/x', pr='7')
        out = delivery.status(self.root, self.state, 'd')
        self.assertFalse(out['evidence_complete'])
        self.assertEqual(out['missing'], ['sync', 'deploy', 'postdeploy', 'cleanup'])

    def test_worktree_change_makes_evidence_stale(self):
        self.approve()
        self.assertTrue(self.all_stages()['evidence_complete'])
        self.write('demo.py', 'def ping():\n    return 2\n')
        out = delivery.status(self.root, self.state, 'd')
        self.assertFalse(out['evidence_complete'])
        self.assertEqual(len(out['stale']), 6)
        self.assertEqual(out['missing'], list(delivery.REQUIRED))

    def test_unapproved_paths_are_reported_not_blocked(self):
        self.approve(files=['demo.py'], target='checkout')
        self.write('other.py', 'VALUE = 1\n')
        self.record('ci', commit=HEAD, provider='gh', run='1', conclusion='success')
        out = self.all_stages(target='checkout')
        self.assertEqual(out['unapproved_paths'], ['other.py'])
        self.assertTrue(out['evidence_complete'])

    def test_status_does_not_mutate_the_task_record(self):
        self.approve()
        path = self.state / 'tasks' / 'd.json'
        before = path.read_bytes()
        delivery.status(self.root, self.state, 'd')
        self.assertEqual(before, path.read_bytes())

    def test_record_after_task_record_and_worktree_loss(self):
        self.approve(target='checkout')
        self.all_stages(target='checkout')
        (self.state / 'tasks' / 'd.json').unlink()
        other = Path(self.tmp.name) / 'other'
        other.mkdir()
        subprocess.run(['git', '-C', str(other), 'init', '-q', '-b', 'test/other'], check=True, capture_output=True)
        (other / 'demo.py').write_text('def ping():\n    return 1\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(other), 'add', 'demo.py'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(other), '-c', 'user.email=fixture@example.invalid',
                        '-c', 'user.name=Fixture', 'commit', '-qm', 'other base'], check=True, capture_output=True)
        out = delivery.record(other, self.state, 'd', 'cleanup', 'PASS', 'main checkout cleanup',
                              ['scope=temporary worktree', 'residual=none'])
        self.assertEqual(out['source'], 'delivery ledger')
        self.assertFalse(out['worktree_match'])
        self.assertIsNone(out['revision'])
        self.assertTrue(out['evidence_complete'])
        self.assertFalse(out['administrative_close']['performed'])

    def test_schema_definitions_and_refs_resolve(self):
        schema = json.loads((Path(__file__).resolve().parents[2] / 'harness/schemas/task.schema.json')
                            .read_text(encoding='utf-8'))
        self.assertEqual(sorted(schema['$defs']), ['delivery', 'deliveryPlan', 'deliveryRecord', 'revision'])
        refs, stack = [], [schema]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                for key, value in node.items():
                    if key == '$ref' and isinstance(value, str):
                        refs.append(value)
                    else:
                        stack.append(value)
            elif isinstance(node, list):
                stack.extend(node)
        for ref in ('#/$defs/delivery', '#/$defs/deliveryPlan', '#/$defs/deliveryRecord'):
            self.assertIn(ref, refs)
        for ref in refs:
            self.assertTrue(ref.startswith('#/'), ref)
            target = schema
            for part in ref[2:].split('/'):
                self.assertIn(part, target, ref)
                target = target[part]
        plan = schema['$defs']['deliveryPlan']
        self.assertEqual(plan['properties']['approval']['properties']['verified'], {'const': False})
        for field in ('scope', 'worktree_mode', 'target', 'backup'):
            self.assertIn(field, plan['required'])
        self.assertEqual(sorted(plan['properties']['target']['enum']), ['checkout', 'deploy', 'local'])
        self.assertIn('ci-postmerge', schema['$defs']['deliveryRecord']['properties']['stage']['enum'])

    def test_cli_wiring(self):
        env = dict(os.environ, HARNESS_STATE_DIR=str(Path(self.tmp.name) / 'cli-state'),
                   PYTHONPATH=str(Path(__file__).resolve().parents[2]))

        def run(*args):
            base = [sys.executable, '-B', '-m', 'harness']
            return subprocess.run(base + list(args), cwd=self.root, env=env, text=True, capture_output=True)
        started = run('task', 'start', 'd', '--title', 'CLI delivery', '--risk', 'standard')
        self.assertEqual(started.returncode, 0, started.stderr)
        added = run('delivery', 'plan', 'd', '--scope', 'delivery evidence command',
                    '--worktree', 'existing', '--target', 'checkout', '--backup', 'none',
                    '--approved-by', 'owner', '--approval-ref', 'owner message', '--file', 'demo.py')
        self.assertEqual(added.returncode, 0, added.stderr)
        out = json.loads(added.stdout)
        self.assertFalse(out['plan']['approval']['verified'])
        self.assertEqual(out['target'], 'checkout')
        recorded = run('delivery', 'record', 'd', 'ci', '--status', 'PASS', '--source', 'ci run log',
                       '--set', 'commit=' + HEAD, '--set', 'provider=github-actions',
                       '--set', 'run=42', '--set', 'conclusion=success')
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        status = run('delivery', 'status', 'd')
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn('evidence_complete', json.loads(status.stdout))
