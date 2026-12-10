"""Shared catalog evidence checks and deterministic repository summary."""
import fnmatch
import hashlib
import json
import re

from . import graph, repo

REQUIRED_DOCS={'README.md','apps/README.md','docs/README.md','infrastructure/README.md','tests/README.md','wiki/README.md'}


def claim_check(root, check_bootstrap=False):
    ledger=repo.safe_file(root,'harness/catalog/doc-claims.jsonl')
    if ledger is None:
        return ['doc-claims ledger missing']
    names=set(repo.tracked(root))
    seen, docs, errors=set(),set(),[]
    blob_cache, headings = {}, {}
    for n,line in enumerate(ledger.read_text(encoding='utf-8').splitlines(),1):
        try:
            row=json.loads(line)
            if not isinstance(row,dict) or any(k not in row for k in ('id','doc','anchor','baseline','status','code_evidence','statement')):
                raise ValueError('missing claim fields')
            if row['id'] in seen:
                raise ValueError(f'duplicate id {row["id"]}')
            seen.add(row['id']); docs.add(row['doc'])
            if row['doc'] not in names or not row['statement'] or not row['anchor']:
                raise ValueError('missing canonical document, anchor or statement')
            if row['doc'] not in headings:
                path=repo.safe_file(root,row['doc'])
                if path is None:
                    raise ValueError('canonical document not readable')
                headings[row['doc']]=[line.casefold() for line in path.read_text(encoding='utf-8').splitlines() if line.startswith('#')]
            if not any(row['anchor'].casefold() in heading for heading in headings[row['doc']]):
                raise ValueError('claim anchor heading no longer present: '+row['anchor'])
            if row['status'] not in ('supported','historical','roadmap','unverified','conflicting_implementation'):
                raise ValueError('unknown claim status')
            if check_bootstrap and row['baseline']!=repo.BASE:
                raise ValueError('unexpected source baseline')
            if not row['code_evidence']:
                raise ValueError('missing source evidence')
            for item in row['code_evidence']:
                name=item['path']
                path=repo.safe_file(root,name)
                if name not in names or path is None or not repo.candidate(name):
                    raise ValueError('unavailable source evidence path: '+name)
                if name not in blob_cache:
                    raw=path.read_bytes()
                    if b'eol\0crlf\0' in repo.git(root,'check-attr','-z','eol','--',name):
                        raw=raw.replace(b'\r\n',b'\n')
                    digest=hashlib.sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest()
                    blob_cache[name]=(digest,len(raw.splitlines()))
                digest,total=blob_cache[name]
                if not re.fullmatch(r'[0-9a-f]{40}',item.get('blob','')) or item['blob'] != digest:
                    raise ValueError('source changed; review claim and refresh blob: '+name)
                if 'line' in item and (not isinstance(item['line'],int) or not 1<=item['line']<=total):
                    raise ValueError('source line is not within the evidence file')
        except (ValueError,TypeError,KeyError) as exc:
            errors.append(f'doc-claims.jsonl:{n}: {exc}')
    if missing:=REQUIRED_DOCS-docs:
        errors.append('no claim review for: '+', '.join(sorted(missing)))
    return errors


def summary(root,con):
    categories=dict(con.execute('SELECT category,count(*) FROM file GROUP BY category ORDER BY category').fetchall())
    status=dict(con.execute('SELECT status,count(*) FROM file GROUP BY status ORDER BY status').fetchall())
    meta=dict(con.execute('SELECT key,value FROM meta').fetchall())
    domains=graph.catalog(root,'domains')
    return {'inputs':meta['inputs'],'categories':categories,'file_status':status,
            'tracked':con.execute('SELECT count(*) FROM file WHERE tracked=1').fetchone()[0],
            'unresolved':con.execute('SELECT count(*) FROM unresolved').fetchone()[0],
            'nodes':con.execute('SELECT count(*) FROM node').fetchone()[0],
            'edges':con.execute('SELECT count(*) FROM edge').fetchone()[0],
            'migration_heads':meta['migration_heads'].split(',') if meta['migration_heads'] else [],
            'domains':[{k:d[k] for k in ('id','title','entrypoints','tests')} for d in domains],
            'flows':[f['id'] for f in graph.catalog(root,'flows')],
            'caveat':'Inventory and parses are not code review or runtime testing.'}


def boundary_check(root, con):
    constraints=graph.catalog(root,'boundaries')
    if not constraints:
        return ['boundary rules missing']
    findings=[]
    rows=con.execute("SELECT src,dst,path,line FROM edge WHERE relation='IMPORTS' ORDER BY src,dst,line")
    for src,dst,path,line in rows:
        if not src.startswith('file:') or not dst.startswith('file:'):
            continue
        for rule in constraints:
            if fnmatch.fnmatchcase(src[5:],rule['from']) and fnmatch.fnmatchcase(dst[5:],rule['to']):
                findings.append(f'{path}:{line}: {rule["id"]}: {rule["why"]} ({dst[5:]})')
    return findings
