"""Build a deterministic disposable index, without executing application code."""
from collections import Counter
from contextlib import closing
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import subprocess
import tempfile

from . import repo
from .extract.python_ast import extract
from .extract.persistence import revision, heads

HERE = Path(__file__).parent
SCHEMA = '1'
CATALOGS = ('domains', 'flows', 'invariants', 'contracts', 'features')


def catalog(root, name):
    path = repo.safe_file(root, f'harness/catalog/{name}.json')
    if path is None:
        return []
    data = json.loads(path.read_text())
    if not isinstance(data, list) or any(not isinstance(x, dict) or not isinstance(x.get('id'), str) for x in data):
        raise ValueError(f'{name}: expected array of objects with id')
    if len({x['id'] for x in data}) != len(data):
        raise ValueError(f'{name}: duplicate id')
    return data


def owners(path, category, domains):
    if category in {'harness', 'documentation', 'test', 'asset', 'configuration', 'infrastructure'}:
        matches = [d['id'] for d in domains if path in d.get('tests', []) or path in d.get('entrypoints', [])]
        return matches or [{'test':'quality', 'configuration':'tooling', 'asset':'presentation',
                            'documentation':'documentation', 'harness':'engineering',
                            'infrastructure':'operations'}[category]]
    matches = [d['id'] for d in domains if any(fnmatch.fnmatchcase(path, p) for p in d['paths'])]
    return matches or ['unmapped']


def py_module(path):
    p = PurePosixPath(path)
    if '/src/' not in path or p.suffix != '.py' or not path.startswith('apps/'):
        return None
    return str(PurePosixPath(path.split('/src/', 1)[1]).with_suffix('')).replace('/', '.').removesuffix('.__init__')


def resolve_import(current, name, modules):
    if name.startswith('.'):
        mod = py_module(current)
        if not mod:
            return None
        pkg = mod if current.endswith('/__init__.py') else mod.rpartition('.')[0]
        dots = len(name) - len(name.lstrip('.'))
        parts = pkg.split('.')
        if dots > len(parts) or not pkg:
            return None
        name = '.'.join(parts[:len(parts)-dots+1] + ([name[dots:]] if name[dots:] else []))
    targets = modules.get(name, [])
    return targets[0] if len(targets) == 1 else None


def read_ts(root, paths):
    if not paths:
        return {}, ''
    node = shutil.which('node')
    env = {k: os.environ[k] for k in ('PATH', 'HARNESS_TYPESCRIPT', 'HARNESS_TOOLCHAIN_DIR', 'HARNESS_STATE_DIR', 'LANG') if k in os.environ}
    where=str(root)
    if node and env.get('HARNESS_TYPESCRIPT'):
        command=[node,str(HERE/'extract/ts_index.mjs')]
    elif (HERE/'toolchain/run.sh').is_file() and shutil.which('docker') and root==HERE.parent.resolve():
        pins_file=repo.safe_file(root,'harness/toolchain/pins.env')
        lock_file=repo.safe_file(root,'apps/web/package-lock.json')
        if not pins_file or not lock_file:
            return {}, 'TypeScript pins or web lockfile missing'
        pins=dict(re.findall(r"^(PIN_TS_[A-Z_]+)='([^']+)'$",pins_file.read_text(),re.M))
        locked=json.loads(lock_file.read_text())['packages']['node_modules/typescript']
        if pins.get('PIN_TS_VERSION')!=locked['version'] or pins.get('PIN_TS_INTEGRITY')!=locked['integrity']:
            return {}, 'TypeScript pin differs from web lockfile; approve and prepare a matching pin'
        command=['sh',str(HERE/'toolchain/run.sh'),'node','/repo/harness/extract/ts_index.mjs']
        where='/repo'
    else:
        return {}, 'Node/compiler not available; prepare the approved VPS toolchain'
    proc = subprocess.run(command, cwd=root, env=env, input=json.dumps({'root':where, 'paths':paths}),
                          text=True, capture_output=True, timeout=120)
    if proc.returncode:
        return {}, 'TypeScript extractor could not start or finish (check toolchain)'
    return {r['path']:r for r in json.loads(proc.stdout)['files']}, ''


def connect_read(path):
    con = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    return con


def freshness(root, path):
    if not path.is_file():
        return 'missing'
    try:
        with closing(connect_read(path)) as con:
            meta = dict(con.execute('SELECT key,value FROM meta').fetchall())
        if meta.get('schema') != SCHEMA or meta.get('inputs') != repo.snapshot(root)[0]:
            return 'stale'
        return 'partial' if int(meta.get('errors','0')) else 'fresh'
    except (sqlite3.Error, ValueError):
        return 'damaged'


def build(root, destination, *, allow_partial=False):
    digest, rows = repo.snapshot(root)
    data = {key:catalog(root,key) for key in CATALOGS}
    domain_ids={d['id'] for d in data['domains']}
    for key,entries in data.items():
        for entry in entries:
            if missing:=set(entry.get('domains',[]))-domain_ids:
                raise ValueError(f'{key}:{entry["id"]}: unknown domains {sorted(missing)}')
    available = {r[0] for r in rows}
    modules = {}
    for name in available:
        mod = py_module(name)
        if mod:
            modules.setdefault(mod, []).append(name)
    ts_paths = [name for name, _, _, raw in rows if raw is not None and name.endswith(('.ts','.tsx'))]
    ts, ts_error = read_ts(root, ts_paths)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=destination.parent, prefix='.index-')
    os.close(fd)
    counts = Counter()
    try:
        with closing(sqlite3.connect(tmp)) as con:
            con.executescript((HERE/'sql/schema.sql').read_text())

            def node(key, kind, name, path=None, line=None, end=None):
                if con.execute('INSERT OR IGNORE INTO node VALUES(?,?,?,?,?,?)', (key,kind,name,path,line,end)).rowcount:
                    con.execute('INSERT INTO search VALUES(?,?,?,?)',(key,name,path,kind))

            def edge(src, relation, dst, path, line, method, detail=''):
                con.execute('INSERT OR IGNORE INTO edge VALUES(?,?,?,?,?,?,?)', (src,relation,dst,path,line,method,detail))

            def unresolved(path,line,kind,name,reason):
                con.execute('INSERT INTO unresolved VALUES(?,?,?,?,?)',(path,line,kind,name,reason))

            for name, category, tracked, raw in rows:
                owner = owners(name,category,data['domains'])
                if owner == ['unmapped']:
                    counts['unmapped'] += 1
                con.execute('INSERT INTO file VALUES(?,?,?,?,?,?,?)', (name,category,','.join(owner),int(tracked),
                    hashlib.sha256(raw).hexdigest() if raw is not None else None,
                    'inventory_only' if raw is None else 'text', 'excluded, absent or non-indexable' if raw is None else ''))
                node('file:'+name,'file',name,name)
                if category == 'runtime':
                    for domain in owner:
                        node('domain:'+domain,'domain',domain)
                        edge('domain:'+domain,'OWNS','file:'+name,name,None,'catalog')
            migrations = {}
            for name, category, _, raw in rows:
                if raw is None:
                    counts['inventory_only'] += 1
                    continue
                suffix = Path(name).suffix
                symbols, refs, routes = [], [], []
                try:
                    if suffix == '.py':
                        symbols, refs, routes = extract(raw, name)
                        rev = revision(name, raw)
                        if rev:
                            key, parents, line = rev
                            if key in migrations:
                                raise ValueError(f'duplicate Alembic revision: {key}')
                            migrations[key]=(name,parents,line)
                    elif suffix in ('.ts','.tsx'):
                        parsed = ts.get(name)
                        if parsed is None:
                            raise ValueError(ts_error or 'missing TypeScript result')
                        if parsed.get('errors'):
                            raise ValueError('TypeScript parse diagnostics: ' + '; '.join(parsed['errors'])[:500])
                        symbols = [(x['name'],x['kind'],x['line'],x['end']) for x in parsed['symbols']]
                        refs = [(x['kind'],x['name'],x['line'],x.get('target_path')) for x in parsed['refs']]
                        routes = [(x['method'],x['path'],x['line'],x['name']) for x in parsed.get('routes', [])]
                    elif suffix in ('.md','.sql'):
                        text = raw.decode('utf-8-sig')
                        pattern = r'^#{1,6}\s+(.+)$' if suffix == '.md' else r'^\s*CREATE\s+TABLE\s+(?:IF NOT EXISTS\s+)?([\w.]+)'
                        symbols = [(m[1], 'heading' if suffix == '.md' else 'table_declaration', i, i)
                                   for i,line in enumerate(text.splitlines(),1) if (m:=re.match(pattern,line,re.I))]
                    if suffix in ('.py','.ts','.tsx','.md','.sql'):
                        con.execute("UPDATE file SET status='parsed' WHERE path=?",(name,))
                        counts['parsed'] += 1
                except (SyntaxError, ValueError) as exc:
                    con.execute("UPDATE file SET status='error',detail=? WHERE path=?", (str(exc)[:300],name))
                    counts['errors'] += 1
                    continue
                defs = {}
                for symbol, form, start, end in symbols:
                    key = f'symbol:{name}:{symbol}:{start}'
                    node(key,'test_case' if category=='test' and symbol.rsplit('.',1)[-1].startswith('test_') else form,symbol,name,start,end)
                    edge('file:'+name,'CONTAINS',key,name,start,'parser')
                    defs.setdefault(symbol,[]).append(key)
                for kind, ref, line, *extra in refs:
                    if kind == 'import':
                        target = extra[0] if extra else resolve_import(name,ref,modules)
                        if target in available:
                            edge('file:'+name,'IMPORTS','file:'+target,name,line,'static-import')
                        else:
                            unresolved(name,line,kind,ref,'module not unambiguously resolved in indexed paths')
                    elif kind in ('call','direct_call'):
                        if extra and extra[0] in available:
                            edge('file:'+name,'MAY_CALL','file:'+extra[0],name,line,'imported-binding-candidate',
                                 'Import target file only; exact callee and shadowing unresolved')
                        if kind=='direct_call' and len(defs.get(ref,[]))==1:
                            caller=[x for x in symbols if x[1]=='function' and x[2]<=line<=x[3]]
                            if caller:
                                caller_name,_,start,_=max(caller,key=lambda x:(x[2],-x[3]))
                                edge(f'symbol:{name}:{caller_name}:{start}','MAY_CALL',defs[ref][0],name,line,'same-file-name-candidate',
                                     'Matching direct name; lexical shadowing/rebinding may invalidate this edge')
                                continue
                        unresolved(name,line,kind,ref,'call site only; receiver/dispatch not verified')
                for verb, route, line, fn in routes:
                    key = f"route:{name}:{verb or 'UI'}:{route}:{line}"
                    node(key,'route_declaration' if verb else 'ui_route',(verb+' ' if verb else '')+route,name,line,line)
                    edge('file:'+name,'DECLARES',key,name,line,'parser','declared path; router prefix/role can differ')
                    if len(defs.get(fn,[])) == 1:
                        edge(key,'HANDLER_DECLARATION',defs[fn][0],name,line,'parser')
            migration_heads=heads({key:data[1] for key,data in migrations.items()})
            if migrations and len(migration_heads)!=1:
                raise ValueError(f'expected a single Alembic head: {migration_heads}')
            for key,(path,parents,line) in migrations.items():
                node('revision:'+key,'migration',key,path,line,line)
                edge('file:'+path,'DECLARES','revision:'+key,path,line,'alembic-literal')
            for key,(path,parents,line) in migrations.items():
                for parent in parents:
                    edge('revision:'+key,'DOWN_REVISION','revision:'+parent,path,line,'alembic-literal')
            for key, items in data.items():
                for item in items:
                    pk = key.rstrip('s') + ':' + item['id']
                    node(pk,key.rstrip('s'),item.get('title',item['id']))
                    for domain in item.get('domains', []):
                        node('domain:'+domain,'domain',domain)
                        edge(pk,'IN_DOMAIN','domain:'+domain,f'harness/catalog/{key}.json',None,'curated')
                    for rel, names in [('REFERENCES',item.get('entrypoints',[])+item.get('paths',[]) if key!='domains' else item.get('entrypoints',[])), ('TEST_REFERENCE',item.get('tests',[]))]:
                        for name in names:
                            if name not in available:
                                raise ValueError(f'{key}:{item["id"]}: missing curated path {name}')
                            edge(pk,rel,'file:'+name,f'harness/catalog/{key}.json',None,'curated')
                    for step in item.get('steps',[]):
                        name = step['path']
                        if name not in available:
                            raise ValueError(f'{key}:{item["id"]}: missing curated step {name}')
                        note=step.get('note','')
                        oid='file:'+name
                        source_line=None
                        if symbol:=step.get('symbol'):
                            matches=con.execute('SELECT id,line FROM node WHERE path=? AND (name=? OR name LIKE ?) ORDER BY line',
                                                (name,symbol,'%.'+symbol)).fetchall()
                            if len(matches)==1:
                                oid,source_line=matches[0]
                            note=symbol+' — '+note
                        edge(pk,'FLOW_STEP','file:'+name,name,source_line,'curated',note)
                        if oid!='file:'+name:
                            edge(pk,'FLOW_SOURCE',oid,name,source_line,'curated-symbol',note)
            ledger='harness/catalog/doc-claims.jsonl'
            if ledger in available and (path:=repo.safe_file(root,ledger)) is not None:
                for n,line in enumerate(path.read_text(encoding='utf-8').splitlines(),1):
                    claim=json.loads(line)
                    pk='claim:'+claim['id']
                    node(pk,'doc_claim',claim['statement'],ledger,n,n)
                    doc=claim['doc']
                    if doc in available:
                        edge('file:'+doc,'DOCUMENTS_CLAIM',pk,ledger,n,'curated-doc-ledger',claim['status'])
                    for source in claim['code_evidence']:
                        if source['path'] in available:
                            edge(pk,'SOURCE_EVIDENCE','file:'+source['path'],source['path'],source.get('line'),
                                 'curated-doc-ledger',source.get('blob',''))
            meta = {'schema':SCHEMA,'inputs':digest,'errors':str(counts['errors']),'unmapped':str(counts['unmapped']),
                    'migration_heads':','.join(migration_heads), 'python':os.sys.version.split()[0], 'typescript': 'parser' if ts else 'unavailable'}
            con.executemany('INSERT INTO meta VALUES(?,?)', sorted(meta.items()))
            con.commit()
        if repo.snapshot(root)[0] != digest:
            raise ValueError('inputs changed during index; retry')
        if counts['errors'] and not allow_partial:
            raise ValueError(f'{counts["errors"]} parse errors; use --allow-partial to inspect diagnostics without accepting the graph')
        os.replace(tmp,destination)
        return {**dict(counts), 'inputs':digest, 'files':len(rows)}
    finally:
        Path(tmp).unlink(missing_ok=True)
