"""CLI. Runtime/integration/deploy commands are deliberately not part of it.

``delivery`` records caller-supplied CI/merge/deploy evidence for a task revision;
it never runs or authorizes those actions and never closes a task.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

from . import delivery, evidence, graph, query, repo, tasks


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def parser():
    p=argparse.ArgumentParser(prog='python3 -B -m harness')
    s=p.add_subparsers(dest='command',required=True)
    for command in ('doctor','bootstrap','status','map','graph-check','docs-check','coverage','gardening','export','summary','architecture-check'):
        s.add_parser(command)
    for command in ('index','refresh'):
        c=s.add_parser(command)
        c.add_argument('--full',action='store_true',help='full rebuild (current refresh implementation)')
        c.add_argument('--allow-partial', action='store_true')
    for command in ('context','test-plan'):
        c=s.add_parser(command)
        c.add_argument('request',nargs='?',default='')
        c.add_argument('--domain')
        c.add_argument('--topic',default='')
        c.add_argument('--budget',type=int,default=repo.CONFIG['context']['default_budget_bytes'])
    c=s.add_parser('search')
    c.add_argument('term')
    c.add_argument('--limit',type=int,default=30,choices=range(1,101),metavar='1..100')
    for command in ('inspect','trace','impact','callers','callees'):
        c=s.add_parser(command)
        c.add_argument('node',nargs='?')
        c.add_argument('--path')
        c.add_argument('--to')
        c.add_argument('--depth',type=int,default=2,choices=range(1,7),metavar='1..6')
        c.add_argument('--limit',type=int,default=40,choices=range(1,201),metavar='1..200')
    c=s.add_parser('audit', help='Optional bootstrap scope audit, not semantic review')
    c.add_argument('--baseline',default=repo.BASE)
    c=s.add_parser('handoff-check',help='Verify a scoped delivery against local Git and external evidence')
    c.add_argument('--scope',required=True,type=Path)
    c.add_argument('--results',required=True,type=Path)
    c.add_argument('--phase',required=True,choices=('candidate','final'))
    c=s.add_parser('verify')
    c.add_argument('--profile', choices=('harness-only',),default='harness-only')
    c.add_argument('--task')
    c.add_argument('--baseline',help='also enforce the harness implementation scope against this baseline')
    c=s.add_parser('handoff'); c.add_argument('--task',required=True)
    c=s.add_parser('task'); sub=c.add_subparsers(dest='action',required=True)
    for action in ('start','resume','checkpoint','review','close','disposition'):
        t=sub.add_parser(action); t.add_argument('id')
        if action=='disposition':
            t.add_argument('kind', choices=('technical','business'))
            t.add_argument('--status', required=True)
            for field in ('by','reference','scope','note'):
                t.add_argument('--'+field, default='')
            t.add_argument('--review-mode', default='self_review', choices=tasks.REVIEW_MODES)
            t.add_argument('--evidence-ref', action='append')
            t.add_argument('--residual', action='append')
        if action=='start':
            t.add_argument('--title',required=True)
            t.add_argument('--risk',choices=('low','standard','high'),default='standard')
        if action=='checkpoint':
            t.add_argument('--phase',choices=('active','paused','blocked','verifying','reviewed'),required=True)
            t.add_argument('--summary',required=True)
            t.add_argument('--next',required=True)
        if action=='review':
            t.add_argument('kind',choices=tasks.REVIEWS)
            t.add_argument('--decision',choices=('updated','no_impact','blocked'),required=True)
            t.add_argument('--note',required=True)
    c=s.add_parser('delivery'); sub=c.add_subparsers(dest='action',required=True)
    t=sub.add_parser('plan'); t.add_argument('id')
    t.add_argument('--scope',required=True,help='approved behavior and delivery target, one line')
    t.add_argument('--worktree',required=True,choices=delivery.WORKTREES,help='new or existing task worktree')
    t.add_argument('--target',required=True,choices=tuple(delivery.TARGETS),help='optional evidence only: local, local-deploy (approved VPS targets), checkout or deploy')
    t.add_argument('--backup',required=True,help='none, pg, td, both or scoped:<what>')
    t.add_argument('--acceptance',default='',help='how completion is judged; optional')
    t.add_argument('--approved-by',required=True,help='owner who approved the plan; recorded as an unverified attestation')
    t.add_argument('--approval-ref',required=True,help='where that owner approval was given')
    t.add_argument('--file',action='append',default=[],help='expected changed path; reported for review, never blocking')
    t=sub.add_parser('record'); t.add_argument('id'); t.add_argument('stage',choices=delivery.ORDER)
    t.add_argument('--status',required=True,choices=delivery.STATUSES)
    t.add_argument('--source',required=True,help='command, run URL or observation the values come from')
    t.add_argument('--set',action='append',default=[],metavar='KEY=VALUE')
    for field in ('note','origin','verified-scope','remaining-scope'):
        t.add_argument('--'+field, default='')
    t=sub.add_parser('status'); t.add_argument('id')
    return p


def docs(root):
    from .checks import docs_check
    names,_=repo.files(root)
    if (root/'AGENTS.md').is_file() and 'AGENTS.md' not in names:
        names.append('AGENTS.md')
    return docs_check(root,[name for name in names if name.endswith('.md')])


def audit(root,baseline):
    from .checks import scope_check
    return scope_check(root,baseline)


def verify(root,state,index,args):
    start=tasks.revision(root)
    results=[]

    def add(check, errors):
        results.append({'id':check,'status':'FAIL' if errors else 'PASS','findings':errors})
    suite=subprocess.run([sys.executable,'-B','-m','unittest','discover','-s','harness/tests','-p','test_*.py'],
                         cwd=root,text=True,capture_output=True,timeout=120)
    passed = suite.returncode==0 and 'Ran 0 tests' not in suite.stderr
    add('harness-unit', [] if passed else ['unittest failed or discovered no tests'])
    results[-1].update(exit_code=suite.returncode, command=f'{sys.executable} -B -m unittest discover -s harness/tests -p test_*.py',
                       summary=[line for line in suite.stderr.splitlines() if line.startswith(('Ran ', 'OK', 'FAILED'))])
    if not passed:
        print(suite.stderr,file=sys.stderr)
    add('docs',docs(root))
    add('claim-ledger',evidence.claim_check(root,check_bootstrap=bool(args.baseline)))
    fresh = graph.freshness(root,index)
    add('graph',[] if fresh=='fresh' else [fresh])
    if fresh=='fresh':
        with closing(graph.connect_read(index)) as con:
            add('ownership', [r[0] for r in con.execute("SELECT path FROM file WHERE owner='unmapped' ORDER BY path")])
            add('architecture',evidence.boundary_check(root,con))
    if args.baseline:
        add('scope',audit(root,args.baseline))
    task_baseline=tasks.load(tasks.task_file(state,args.task))['baseline']['head'] if args.task else start['head']
    # Product verification is unnecessary only when a real tracked/untracked scope check proves this.
    changes=repo.git(root,'diff','--name-only','--no-renames','-z',task_baseline,'--').split(b'\0')
    changes+=repo.git(root,'ls-files','--others','--exclude-standard','-z').split(b'\0')
    docs_only=all((name:=os.fsdecode(raw)) in evidence.REQUIRED_DOCS or name=='AGENTS.md' or name.startswith('harness/')
                  for raw in changes if raw)
    results.append({'id':'product-tests','status':'SKIP' if docs_only else 'NOT_RUN','required':False,
                    'findings':['No product files changed from task baseline; harness-only verification.' if docs_only else
                                'Use approved verification plan and product CI; harness-only never runs product tests.']})
    tasks.receipt(root,state,args.task,args.profile,start,results)
    show(results)
    return int(any(r.get('required', True) and r['status'] != 'PASS' for r in results))


def operate(root,state,index,a):
    cmd=a.command
    if cmd in ('doctor','bootstrap'):
        with closing(sqlite3.connect(':memory:')) as con:
            con.execute('CREATE VIRTUAL TABLE smoke USING fts5(word)')
        show({'git':shutil.which('git'),'node':shutil.which('node'),'python':sys.version.split()[0],
              'sqlite':sqlite3.sqlite_version,'fts5':True,'root':str(root),'state':str(state),
              'note':'No packages installed. Full TS build needs the isolated toolchain; see harness/runbooks/environment.md.'})
        return 0
    if cmd=='status':
        show({'branch':repo.git(root,'rev-parse','--abbrev-ref','HEAD').decode().strip(),
              'head':repo.git(root,'rev-parse','HEAD').decode().strip(),'worktree':str(root),
              'dirty':repo.git(root,'status','--short').decode().splitlines(),
              'active_records':sorted(p.stem for p in (state/'tasks').glob('*.json')),
              'graph':graph.freshness(root,index),
              'index_scope':'Tracked source + additive Harness bootstrap files. Stage intentional new product paths before a final refresh.'})
        return 0
    if cmd in ('index','refresh'):
        with tasks.locked(index):
            show(graph.build(root,index,allow_partial=a.allow_partial))
        return 0
    if cmd in ('context','test-plan'):
        low=repo.CONFIG['context']['min_budget_bytes']; high=repo.CONFIG['context']['max_budget_bytes']
        if not low<=a.budget<=high:
            raise ValueError(f'--budget must be in {low}..{high} UTF-8 bytes')
        request=' '.join([a.request,a.topic])
        if cmd=='context':
            if graph.freshness(root,index)=='fresh':
                with closing(graph.connect_read(index)) as con:
                    print(query.context(root,request,a.domain,a.budget,con))
            else:
                print(query.context(root,request,a.domain,a.budget))
        else:
            flows=query.match_flows(root,request,a.domain)[:1] if request.strip() else []
            chosen={t for f in flows for t in f['tests']}
            if not chosen and a.domain:
                matched=[d for d in graph.catalog(root,'domains') if d['id']==a.domain]
                if not matched:
                    raise ValueError('unknown domain: '+a.domain)
                chosen.update(matched[0]['tests'])
            show({'status':'NOT_RUN','tests':sorted(chosen),
                  'method':'Curated suggestions, not an exhaustive regression selection. Open the files; use approved CI/test targets.'})
        return 0
    if cmd=='map':
        show({'domains':graph.catalog(root,'domains'),'flows':[f['id'] for f in graph.catalog(root,'flows')]})
        return 0
    if cmd in ('docs-check','audit'):
        errors=docs(root) if cmd=='docs-check' else audit(root,a.baseline)
        show(errors)
        return int(bool(errors))
    if cmd=='gardening':
        show({'docs':docs(root),'claim_drift':evidence.claim_check(root),'graph':graph.freshness(root,index),
              'action':'Report only; no automatic document/contract edits.'})
        return 0
    if cmd=='verify':
        return verify(root,state,index,a)
    if cmd=='handoff-check':
        from .handoff_check import check
        report=check(root,a.scope,a.results,a.phase)
        show(report)
        return int(report['status']!='PASS')
    if cmd=='handoff':
        show(tasks.resume(root,state,a.task)); return 0
    if cmd=='delivery':
        if a.action=='plan':
            result=delivery.plan(root,state,a.id,a.scope,a.approved_by,a.approval_ref,
                                 a.worktree,a.target,a.backup,a.file,a.acceptance)
        elif a.action=='record':
            result=delivery.record(root,state,a.id,a.stage,a.status,a.source,a.set,
                                   a.note,a.origin,a.verified_scope,a.remaining_scope)
        else:
            result=delivery.status(root,state,a.id)
        show(result); return 0
    if cmd=='task':
        base=(root,state,a.id)
        if a.action=='start': result=tasks.start(*base,a.title,a.risk)
        elif a.action=='resume': result=tasks.resume(*base)
        elif a.action=='checkpoint': result=tasks.checkpoint(*base,a.phase,a.summary,a.next)
        elif a.action=='review': result=tasks.review(*base,a.kind,a.decision,a.note)
        elif a.action=='disposition':
            result=tasks.disposition(*base,a.kind,a.status,a.by,a.reference,a.scope,a.note,
                                     a.review_mode,a.evidence_ref,a.residual)
        else: result=tasks.close(*base)
        show(result); return 0
    status=graph.freshness(root,index)
    if cmd=='graph-check':
        output={'status':status}
        if status in ('fresh','partial'):
            with closing(graph.connect_read(index)) as con:
                output.update(errors=[dict(r) for r in con.execute("SELECT path,detail FROM file WHERE status='error' ORDER BY path")],
                              unmapped=[r[0] for r in con.execute("SELECT path FROM file WHERE owner='unmapped' ORDER BY path")],
                              unresolved=con.execute('SELECT count(*) FROM unresolved').fetchone()[0])
        show(output)
        return int(status!='fresh' or bool(output.get('unmapped')))
    if status not in ('partial','fresh') or (status=='partial' and cmd!='coverage'):
        raise ValueError(f'graph {status}; rebuild before querying, or use catalog-only context')
    with closing(graph.connect_read(index)) as con:
        if cmd=='architecture-check':
            errors=evidence.boundary_check(root,con)
            show(errors); return int(bool(errors))
        if cmd=='summary':
            show(evidence.summary(root,con)); return 0
        if cmd=='coverage':
            show([dict(x) for x in con.execute('SELECT path,category,owner,tracked,digest,status,detail FROM file ORDER BY path')]); return 0
        if cmd=='export':
            show({table:[dict(x) for x in con.execute(f'SELECT * FROM {table} ORDER BY 1,2')]
                  for table in ('meta','file','node','edge','unresolved')}); return 0
        if cmd=='search':
            show(query.search(con,a.term,a.limit)); return 0
        node='file:'+a.path if a.path else a.node
        if not node:
            raise ValueError('provide a node ID or --path')
        row=con.execute('SELECT * FROM node WHERE id=?',(node,)).fetchone()
        if not row:
            raise ValueError('unknown ID; use search')
        details=[dict(x) for x in con.execute('SELECT line,kind,name,reason FROM unresolved WHERE path=? ORDER BY line LIMIT 8',(row['path'],))]
        if cmd=='trace' and a.to:
            if not con.execute('SELECT 1 FROM node WHERE id=?',(a.to,)).fetchone():
                raise ValueError('unknown --to ID; use search')
            edges=query.trace(con,node,a.to,a.depth,a.limit)
            if edges is None:
                show({'from':node,'to':a.to,'status':'not_found_within_limits'}); return 1
        else:
            edges=query.neighborhood(con,node,a.limit,1 if cmd=='inspect' else a.depth,
                                     incoming=cmd!='callees',outgoing=cmd!='callers',
                                     relations=('MAY_CALL',) if cmd in ('callers','callees') else ())
        show({'node':dict(row),'edges':edges,'unresolved_examples':details,
              'note':'Neighbors are bounded. Incoming/outgoing show candidate associations, not runtime calls; missing edge does not prove absence.'})
    return 0


def main(argv=None):
    args=parser().parse_args(argv)
    try:
        root=repo.root_at(Path.cwd())
        state=repo.state_dir(root)
        return operate(root,state,state/'graph.sqlite3',args)
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error,subprocess.SubprocessError) as exc:
        print(f'harness: {exc}',file=sys.stderr)
        return 2
