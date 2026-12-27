"""Policy and evidence tests; only disposable Git fixtures, never the appliance."""
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from harness import cli, delivery, query, tasks

ROOT = Path(__file__).resolve().parents[2]


class GovernancePolicy(unittest.TestCase):
    def test_entrypoints_and_policy(self):
        entries = ('AGENTS.md', 'harness/START_HERE.md', 'harness/rules/workflow.md',
                   'harness/runbooks/plan-and-improve.md', 'harness/rules/governance.md')
        docs = [(ROOT / name).read_text() for name in entries]
        for doc, marker in zip(docs, ('ask **once**', 'hỏi một lần', 'ask-once', 'hỏi một lần', 'Ask once')):
            self.assertIn(marker, doc)
        for marker in ('`iiot-platform`', 'each selected test installation using its verified endpoint', 'commit locally', 'không deploy hoặc dùng lab',
                       'backup', 'push/PR/CI/merge GitHub', 'If the owner already stated the route'):
            self.assertIn(marker, docs[0])
        for marker in ('Project Owner (PO)', 'Architecture Owner (SA)', 'Execution Agent',
                       'Independent Reviewer / QA', 'Infrastructure / Data Custodian',
                       'Authority resolution', 'reuse → configure → extend', 'Verification',
                       'Technical readiness/acceptance', 'Owner business acceptance',
                       'self_review', 'BLOCKED', 'do not stage, overwrite, reset'):
            self.assertIn(marker, docs[-1])
        self.assertNotIn('legacy', (ROOT / 'harness/work/README.md').read_text())

    def test_adr_lifecycle_and_history(self):
        doc = (ROOT / 'docs/README.md').read_text()
        self.assertIn('**Mốc rà soát tổng thể lịch sử:** `5bb8200`', doc)
        lifecycle = doc.split('### Quy tắc vòng đời quyết định và baseline (ADR Lifecycle)', 1)[1].split('### ADR-001', 1)[0]
        for state in ('PROPOSED', 'APPROVED', 'IMPLEMENTED', 'ACCEPTED', 'ACTIVE',
                      'DEFERRED', 'HOLD', 'SUPERSEDED', 'REJECTED'):
            self.assertIn(f'| `{state}` |', lifecycle)
        for axis in ('Kiến trúc/hợp đồng', 'Thiết kế', 'Source', 'Build', 'Deploy', 'Dữ liệu/cấu hình'):
            self.assertIn(f'| {axis} |', lifecycle)
        for i in range(1, 20):
            self.assertIn(f'\n### ADR-{i:03}:', doc)

    def test_schema_parity(self):
        e = json.loads((ROOT / 'harness/schemas/evidence.schema.json').read_text())['properties']
        s = json.loads((ROOT / 'harness/schemas/task.schema.json').read_text())
        defs = s['$defs']
        d = defs['deliveryRecord']['properties']
        p = defs['deliveryPlan']['properties']
        for schema, values in ((e['status'], tasks.EVIDENCE_STATUSES), (e['origin'], tasks.ORIGINS),
                               (d['status'], delivery.STATUSES), (d['origin'], delivery.ORIGINS),
                               (d['stage'], delivery.ORDER), (p['target'], delivery.TARGETS),
                               (p['stages']['items'], {x for stages in delivery.TARGETS.values() for x in stages}),
                               (defs['disposition']['properties']['review_mode'], tasks.REVIEW_MODES)):
            self.assertEqual(set(schema['enum']), set(values))
        for kind, values in (('technical', tasks.TECH_DISPOSITIONS), ('business', tasks.BIZ_DISPOSITIONS)):
            self.assertEqual(tuple(s['properties']['dispositions']['properties'][kind]['allOf'][1]
                                   ['properties']['status']['enum']), values)
        self.assertEqual(defs['disposition']['properties']['authority_verified'], {'const': False})

    def test_small_catalog_only_context(self):
        out = query.context(ROOT, 'triển khai Edge và Center và quyền quyết định governance', None, 2048)
        self.assertIn('harness/rules/governance.md', out)
        self.assertIn('feature-delivery', out)
        self.assertLessEqual(len(out.encode()), 2048)


class GovernanceFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'repo'
        self.root.mkdir()
        self.state = Path(tmp.name) / 'state'
        self.git('init', '-q', '-b', 'main')
        self.commit()

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.root), *args], check=True, capture_output=True)

    def commit(self):
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 'commit', '--allow-empty', '-qm', 'fixture')

    def record(self, kind, status, **overrides):
        args = dict(by='Reviewer', reference='Owner message', scope='fixture')
        args.update(overrides)
        return tasks.disposition(self.root, self.state, 'd', kind, status, **args)

    def test_disposition_history_compatibility_and_staleness(self):
        tasks.start(self.root, self.state, 'd', 'fixture', 'standard')
        old = tasks.resume(self.root, self.state, 'd')
        self.assertEqual(old['dispositions'], {'technical': {'status': 'NOT_REVIEWED'},
                                              'business': {'status': 'NOT_RECORDED'}})
        self.assertNotIn('dispositions', tasks.load(tasks.task_file(self.state, 'd')))
        first = self.record('technical', 'READY_FOR_REVIEW')['dispositions']['technical']
        self.assertEqual(first['review_mode'], 'self_review')
        out = self.record('technical', 'ACCEPTED', evidence_refs=['local result'], review_mode='independent_review')
        self.assertEqual(out['disposition_history'], [{'kind': 'technical', 'record': first}])
        self.assertEqual(out['dispositions']['technical']['review_mode'], 'independent_review')
        self.assertFalse(out['dispositions']['technical']['authority_verified'])
        self.assertEqual(out['dispositions']['business']['status'], 'NOT_RECORDED')
        self.assertFalse(self.record('business', 'ACCEPTED')['dispositions']['business']['authority_verified'])
        self.commit()
        self.assertEqual(set(tasks.resume(self.root, self.state, 'd')['stale_dispositions']), {'technical', 'business'})
        with self.assertRaisesRegex(ValueError, 'reconcile'):
            self.record('technical', 'READY_FOR_REVIEW')

    def test_invalid_dispositions(self):
        tasks.start(self.root, self.state, 'd', 'fixture', 'standard')
        for kind, status, kwargs in (
            ('technical', 'ACCEPTED', {}), ('technical', 'ACCEPTED', {'reference': '', 'evidence_refs': ['result']}),
            ('technical', 'BOUNDED_ACCEPTANCE', {'evidence_refs': ['result']}),
            ('business', 'NOT_APPLICABLE', {}), ('business', 'ACCEPTED', {'reference': 'password=fixture'}),
            ('business', 'ACCEPTED', {'reference': ''}), ('technical', 'READY_FOR_REVIEW', {'review_mode': 'other'}),
            ('other', 'ACCEPTED', {}), ('business', 'BOUNDED_ACCEPTANCE', {}),
        ):
            with self.subTest(kind=kind, status=status, kwargs=kwargs), self.assertRaises(ValueError):
                self.record(kind, status, **kwargs)

    def test_receipt_validation(self):
        tasks.start(self.root, self.state, 'd', 'fixture', 'standard')
        rev = tasks.revision(self.root)
        for row in ({'status': 'PARTIAL', 'verified_scope': 'yes'}, {'status': 'NOT_APPLICABLE'},
                    {'status': 'PASS', 'origin': 'invented'}, {'status': 'invented'}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                tasks.receipt(self.root, self.state, 'd', 'harness-only', rev,
                              [dict(id='fixture', findings=[], **row)])
        rows = [dict(id='partial', status='PARTIAL', findings=[], verified_scope='one',
                     remaining_scope='two', origin='reported'),
                dict(id='na', status='NOT_APPLICABLE', findings=[], reason='outside scope'),
                dict(id='old', status='SKIP', findings=[])]
        tasks.receipt(self.root, self.state, 'd', 'harness-only', rev, rows)
        self.assertEqual(tasks.resume(self.root, self.state, 'd')['receipts'][-1]['results'], rows)
        self.commit()
        with self.assertRaisesRegex(ValueError, 'revision changed'):
            tasks.receipt(self.root, self.state, 'd', 'harness-only', rev, [])

    def test_conservative_close_and_required_results(self):
        for key, risk, status, product, allowed in (
            ('d', 'low', 'PASS', 'SKIP', True), ('s', 'standard', 'PASS', 'SKIP', False),
            ('h', 'high', 'PASS', 'SKIP', False), ('p', 'low', 'PASS', 'NOT_RUN', False),
            *((f'f{i}', 'low', status, 'SKIP', False) for i, status in enumerate(tasks.EVIDENCE_STATUSES) if status != 'PASS'),
        ):
            with self.subTest(key=key, status=status):
                tasks.start(self.root, self.state, key, 'fixture', risk)
                tasks.checkpoint(self.root, self.state, key, 'verifying', 'verify', 'review')
                for kind in tasks.REVIEWS:
                    tasks.review(self.root, self.state, key, kind, 'no_impact', 'fixture')
                tasks.receipt(self.root, self.state, key, 'harness-only', tasks.revision(self.root), [
                    dict(id='required', status=status, findings=[], reason='fixture',
                         verified_scope='one', remaining_scope='two'),
                    dict(id='product-tests', status=product, findings=[], required=False),
                ])
                tasks.checkpoint(self.root, self.state, key, 'reviewed', 'review', 'close')
                if allowed:
                    self.assertEqual(tasks.close(self.root, self.state, key)['phase'], 'closed')
                    with self.assertRaisesRegex(ValueError, 'closed'):
                        self.record('technical', 'READY_FOR_REVIEW')
                else:
                    with self.assertRaises(ValueError):
                        tasks.close(self.root, self.state, key)

    def test_verify_required_exit_and_optional_product(self):
        # Inject a future evidence status to exercise the actual CLI exit gate.
        for status in ('PASS', 'FAIL', 'BLOCKED', 'PARTIAL', 'NOT_RUN'):
            out = io.StringIO()
            def inject(results):
                results[0]['status'] = status
                print(json.dumps(results))

            with self.subTest(status=status), patch.object(cli.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stderr='OK')), patch.object(cli.tasks, 'revision', return_value={'head': 'a'*40}), patch.object(cli.repo, 'git', return_value=b''), patch.object(cli, 'docs', return_value=[]), patch.object(cli.evidence, 'claim_check', return_value=[]), patch.object(cli.graph, 'freshness', return_value='fresh'), patch.object(cli.graph, 'connect_read') as db, patch.object(cli.evidence, 'boundary_check', return_value=[]), patch.object(cli, 'show', side_effect=inject), redirect_stdout(out):
                db.return_value.execute.return_value = []
                rc = cli.verify(self.root, self.state, None, SimpleNamespace(task=None, baseline=None, profile='harness-only'))
            self.assertEqual(rc, int(status != 'PASS'))
            self.assertEqual(json.loads(out.getvalue())[-1]['status'], 'SKIP')

    def test_cli_wiring(self):
        env = dict(os.environ, HARNESS_STATE_DIR=str(self.state), PYTHONPATH=str(ROOT))

        def run(*args):
            p = subprocess.run([sys.executable, '-B', '-m', 'harness', *args], cwd=self.root,
                               env=env, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)

        task = run('task', 'start', 'd', '--title', 'fixture')
        run('delivery', 'plan', 'd', '--target', 'local-deploy', '--worktree', 'existing',
            '--scope', 'fixture', '--backup', 'none', '--approved-by', 'owner', '--approval-ref', 'message')
        run('delivery', 'record', 'd', 'local', '--status', 'PASS', '--source', 'fixture',
            '--set', 'revision=' + task['revision']['head'], '--set', 'check=local', '--set', 'observed=ok')
        build = ('delivery', 'record', 'd', 'build', '--source', 'fixture')
        fail = run(*build, '--status', 'FAIL', '--note', 'not built', '--origin', 'firsthand')
        self.assertEqual(fail['records'][-1]['origin'], 'firsthand')
        partial = run(*build, '--status', 'PARTIAL', '--verified-scope', 'one', '--remaining-scope', 'two')
        self.assertFalse(partial['evidence_complete'])
        run('task', 'disposition', 'd', 'technical', '--status', 'READY_FOR_REVIEW',
            '--by', 'reviewer', '--reference', 'message', '--scope', 'fixture')
        handoff = run('handoff', '--task', 'd')
        self.assertEqual(handoff['dispositions']['technical']['status'], 'READY_FOR_REVIEW')
        self.assertFalse(handoff['stale_dispositions'])
