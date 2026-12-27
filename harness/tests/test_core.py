"""Isolated synthetic repositories: no sockets, databases or product imports."""
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from harness import graph, query, repo, tasks
from harness.extract.persistence import heads, revision
from harness.extract.python_ast import extract


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'repo'
        self.root.mkdir()
        self.state = Path(self.tmp.name) / 'state'
        self.db = self.state / 'index.sqlite3'
        self.git('init','-q','-b','test/harness')
        self.write('demo.py','def ping():\n    return 1\n')
        self.git('add','demo.py')
        self.git('-c','user.email=fixture@example.invalid','-c','user.name=Harness Fixture','commit','-qm','base')

    def git(self,*args):
        subprocess.run(['git','-C',str(self.root),*args],check=True,capture_output=True)

    def write(self,name,content):
        path=self.root/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(content,encoding='utf-8')

    def put_catalog(self,key,value):
        self.write(f'harness/catalog/{key}.json',json.dumps(value))

    def test_application_must_not_import_http_even_inside_a_dependency(self):
        from harness import evidence

        rules = graph.catalog(Path(__file__).resolve().parents[2], 'boundaries')
        self.put_catalog('boundaries', [r for r in rules if r['id'] == 'APPLICATION-NO-TRANSPORT'])
        base = 'apps/center/src/factorix/'
        self.write(base+'transport/http/deps.py', 'db_session = None\n')
        self.write(base+'application/fleet/service.py',
                   'def example():\n    from factorix.transport.http.deps import db_session\n')
        self.git('add', '.')
        graph.build(self.root, self.db)
        with graph.connect_read(self.db) as con:
            found = evidence.boundary_check(self.root, con)
        self.assertEqual(len(found), 1)
        self.assertIn('APPLICATION-NO-TRANSPORT', found[0])
        self.assertIn('service.py:2:', found[0])

    def test_full_rebuild_stale_and_recovery(self):
        first=graph.build(self.root,self.db)
        self.assertEqual(first,graph.build(self.root,self.db))
        self.assertEqual(graph.freshness(self.root,self.db),'fresh')
        with graph.connect_read(self.db) as con:
            self.assertEqual(query.search(con,'ping',10)[0]['name'],'ping')
        self.write('demo.py','def pong():\n    return 2\n')
        self.assertEqual(graph.freshness(self.root,self.db),'stale')
        graph.build(self.root,self.db)
        with graph.connect_read(self.db) as con:
            self.assertEqual(query.search(con,'ping',10),[])
            self.assertEqual(query.search(con,'pong',10)[0]['name'],'pong')
        self.db.write_text('not a sqlite index')
        self.assertEqual(graph.freshness(self.root,self.db),'damaged')
        graph.build(self.root,self.db)
        self.assertEqual(graph.freshness(self.root,self.db),'fresh')

    def test_parse_failure_preserves_prior_db(self):
        graph.build(self.root,self.db)
        old=self.db.read_bytes()
        self.write('demo.py','def missing(')
        with self.assertRaisesRegex(ValueError,'1 parse errors'):
            graph.build(self.root,self.db)
        self.assertEqual(old,self.db.read_bytes())
        graph.build(self.root,self.db,allow_partial=True)
        self.assertEqual(graph.freshness(self.root,self.db),'partial')

    def test_excluded_files_are_opaque(self):
        self.write('.env','SECRET=fake')
        self.write('harness/catalog/private_key.md','sensitive fake')
        self.write('harness/bench/answers.json','[]')
        (self.root/'external.md').symlink_to(Path(self.tmp.name)/'outside')
        self.git('add','.env','external.md')
        items={path:raw for path,_,_,raw in repo.inventory(self.root)}
        self.assertIsNone(items['external.md'])
        self.assertIsNone(items['.env'])
        self.assertNotIn('harness/catalog/private_key.md',items)
        self.assertNotIn('harness/bench/answers.json',items)

    def test_context_natural_language_and_budget(self):
        self.put_catalog('domains',[{'id':'dash','title':'Dashboard','summary':'Read model','paths':[],
                                    'entrypoints':['demo.py'],'tests':[]}])
        self.put_catalog('flows',[{'id':'refresh','title':'Refresh live widgets','domains':['dash'],
            'keywords':['cập nhật chậm','đổi khoảng thời gian'],'steps':[{'path':'demo.py','symbol':'ping','note':'Read entrypoint'}],
            'tests':[],'failure':'Do not assume this is a network fault.'}])
        self.put_catalog('invariants',[{'id':'i1','domains':['dash'],'rule':'Read actual receipt and source.'}])
        out=query.context(self.root,'Widget cập nhật chậm khi đổi khoảng thời gian',None,6000)
        self.assertIn('demo.py',out)
        self.assertIn(':: ping',out)
        self.assertIn('i1:',out)
        with self.assertRaisesRegex(ValueError,'budget_insufficient'):
            query.context(self.root,'Widget cập nhật chậm',None,50)

    def test_graph_cycle_terminates(self):
        self.state.mkdir()
        db=sqlite3.connect(self.db)
        db.row_factory=sqlite3.Row
        with db:
            db.executescript((graph.HERE/'sql/schema.sql').read_text())
            for n in 'ABC':
                db.execute('INSERT INTO node VALUES(?,?,?,?,?,?)',(n,'fixture',n,None,None,None))
            for s,d in ('AB','BC','CA'):
                db.execute('INSERT INTO edge VALUES(?,?,?,?,?,?,?)',(s,'IMPORTS',d,None,None,'fixture',''))
            self.assertEqual(len(query.neighborhood(db,'A',200,6)),2)
        db.close()

    def test_checkpoint_reconcile_and_no_false_pass(self):
        tasks.start(self.root,self.state,'x','Fixture','low')
        tasks.start(self.root,self.state,'y','Parallel fixture','standard')
        self.write('demo.py','def pong():\n    pass\n')
        self.assertTrue(tasks.resume(self.root,self.state,'x')['reconcile_required'])
        tasks.checkpoint(self.root,self.state,'x','verifying','Scoped diff','Execute needed checks')
        for kind in tasks.REVIEWS:
            tasks.review(self.root,self.state,'x',kind,'no_impact','Fixture only')
        tasks.receipt(self.root,self.state,'x','harness-only',tasks.revision(self.root),[
            {'id':'harness-unit','status':'PASS'}, {'id':'product-tests','status':'NOT_RUN','required':False}])
        tasks.checkpoint(self.root,self.state,'x','reviewed','Reviewed fixture','Need product evidence')
        with self.assertRaisesRegex(ValueError,'product tests have not'):
            tasks.close(self.root,self.state,'x')
        self.assertEqual(tasks.resume(self.root,self.state,'y')['phase'],'active')

    def test_revision_change_drops_receipt(self):
        tasks.start(self.root,self.state,'x','Fixture','low')
        original=tasks.revision(self.root)
        self.write('demo.py','pass\n')
        with self.assertRaisesRegex(ValueError,'revision changed'):
            tasks.receipt(self.root,self.state,'x','harness-only',original,[])

    def test_python_route_location_and_dynamic_call(self):
        raw=b'@router.post("/collect")\ndef handle():\n    resolve()()\n'
        symbols, refs, routes=extract(raw,'app.py')
        self.assertIn(('handle','function',2,3),symbols)
        self.assertIn(('POST','/collect',1,'handle'),routes)
        self.assertIn(('call','<dynamic>',3),refs)

    def test_literal_migrations_one_head_and_cycle_rejected(self):
        code=b'revision: str = "second"\ndown_revision = "first"\n'
        self.assertEqual(revision('apps/center/migrations/versions/0002_example.py',code),('second',('first',),1))
        self.assertEqual(heads({'first':(), 'second':('first',)}),['second'])
        with self.assertRaisesRegex(ValueError,'cycle'):
            heads({'first':('second',), 'second':('first',)})
        with self.assertRaisesRegex(ValueError,'missing'):
            heads({'first':('missing',)})

    def test_call_candidates_are_not_runtime_proof(self):
        self.write('demo.py','def ping():\n    return pong()\ndef pong():\n    return 1\n')
        graph.build(self.root,self.db)
        with graph.connect_read(self.db) as con:
            start='symbol:demo.py:ping:1'
            end='symbol:demo.py:pong:3'
            trail=query.trace(con,start,end,2,20)
            self.assertEqual(trail[0]['relation'],'MAY_CALL')
            self.assertEqual(trail[0]['direction'],'forward')
            self.assertEqual(len(query.neighborhood(con,end,20,2,relations=('MAY_CALL',))),1)

    def test_worktree_state_never_inside_checkout(self):
        with patch.dict('os.environ',{'HARNESS_STATE_DIR':str(self.root/'state')}):
            with self.assertRaisesRegex(ValueError,'outside the checkout'):
                repo.state_dir(self.root)

    def test_typescript_unavailable_is_not_fresh(self):
        self.write('demo.ts','export function setup() {}')
        self.git('add','demo.ts')
        with patch.object(graph,'read_ts',return_value=({},'missing tool')):
            graph.build(self.root,self.db,allow_partial=True)
        self.assertEqual(graph.freshness(self.root,self.db),'partial')
