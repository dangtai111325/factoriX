"""Worktree-specific, atomic task records. No stage, commit, push or release."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile

from . import repo

TASK_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z')
REVIEWS = ('wiki', 'knowledge', 'graph')
PHASES = {'active': {'active','paused','blocked','verifying'}, 'paused': {'active','blocked'},
          'blocked': {'active','paused','verifying'}, 'verifying': {'active','blocked','verifying','reviewed'},
          'reviewed': {'active','verifying'}, 'closed': set()}


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def revision(root):
    return {'head':repo.git(root,'rev-parse','HEAD').decode().strip(), 'diff':repo.diff_digest(root)}


def task_file(state, key):
    if not TASK_ID.fullmatch(key):
        raise ValueError('invalid task ID')
    return state / 'tasks' / f'{key}.json'


@contextmanager
def locked(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def save(path, data):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(data,out,ensure_ascii=False,indent=2,sort_keys=True)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
            os.replace(tmp,path)
        finally:
            tmp.unlink(missing_ok=True)


def load(path):
    if not path.is_file():
        raise ValueError('task missing; start it in this worktree or use the owner-approved handoff')
    return json.loads(path.read_text(encoding='utf-8'))


def text(value, field):
    if not value or not value.strip() or len(value) > 1000:
        raise ValueError(f'{field} must be 1–1000 characters; do not include logs or secrets')
    return value.strip()


def start(root, state, key, title, risk):
    path = task_file(state,key)
    head = revision(root)
    branch = repo.git(root,'rev-parse','--abbrev-ref','HEAD').decode().strip()
    if branch in {'HEAD','main','master'}:
        raise ValueError('work in a dedicated task worktree and named branch, not the main/detached checkout')
    with locked(path):
        if path.exists():
            raise ValueError('task already exists; use resume')
        data = {'schema':1,'id':key,'title':text(title,'title'),'risk':risk,'branch':branch,'worktree':str(root),
                'baseline':head,'revision':head,'phase':'active','updated':now(),
                'next_action':'Read context and relevant source; record acceptance, impact and verification requirements.',
                'history':[],'reviews':{},'receipts':[],
                'delivery':{'schema':1,'plan':None,'records':[],'history':[]}}
        save(path,data)
    return data


def resume(root,state,key):
    data = load(task_file(state,key))
    return {**data, 'reconcile_required':data['revision']!=revision(root)}


def checkpoint(root,state,key,phase,summary,next_action):
    path=task_file(state,key)
    with locked(path):
        data=load(path)
        if phase not in PHASES[data['phase']]:
            raise ValueError(f'cannot transition {data["phase"]} → {phase}')
        current=revision(root)
        if current != data['revision'] and phase == 'reviewed':
            raise ValueError('revision changed; checkpoint verifying first, then re-run checks')
        data['revision']=current
        data['updated']=now()
        data['phase']=phase
        data['next_action']=text(next_action,'next action')
        data['history'].append({'at':data['updated'],'phase':phase,'summary':text(summary,'summary'),'revision':current})
        save(path,data)
    return data


def review(root,state,key,kind,decision,note):
    path=task_file(state,key)
    with locked(path):
        data=load(path)
        if data['phase'] == 'closed':
            raise ValueError('closed task')
        current=revision(root)
        if current!=data['revision']:
            raise ValueError('worktree changed; checkpoint before recording review')
        data['reviews'][kind]={'decision':decision,'note':text(note,'review note'),'at':now(),'revision':current}
        save(path,data)
    return data


def receipt(root,state,key,profile,start_revision,results):
    if key is None:
        return
    path=task_file(state,key)
    with locked(path):
        data=load(path)
        if data['phase'] == 'closed' or start_revision!=revision(root) or data['revision']!=start_revision:
            raise ValueError('task closed or revision changed; no receipt saved')
        data['receipts'].append({'profile':profile,'revision':start_revision,'results':results,'at':now()})
        save(path,data)


def close(root,state,key):
    path=task_file(state,key)
    with locked(path):
        data=load(path)
        current=revision(root)
        if data['phase']!='reviewed' or data['revision']!=current:
            raise ValueError('requires reviewed phase at the current revision')
        if data['risk'] != 'low':
            raise ValueError('human-reviewed close required for standard/high risk; handoff without claiming closure')
        if any(data['reviews'].get(k,{}).get('revision')!=current for k in REVIEWS):
            raise ValueError('missing current wiki/knowledge/graph review')
        if any(data['reviews'][k]['decision']=='blocked' for k in REVIEWS):
            raise ValueError('a review is blocked')
        receipts=[x for x in data['receipts'] if x['revision']==current and x['profile']=='harness-only']
        if not receipts or any(r['status']!='PASS' for r in receipts[-1]['results'] if r.get('required',True)):
            raise ValueError('requires current passing harness-only receipt')
        if not any(r['status']=='SKIP' for r in receipts[-1]['results'] if r.get('id')=='product-tests'):
            raise ValueError('product tests have not been verified by this profile; automatic close requires proved documentation/harness-only scope')
        data['phase']='closed'
        data['next_action']='None — task closed.'
        data['updated']=now()
        save(path,data)
    return data
