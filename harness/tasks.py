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

EVIDENCE_STATUSES = ('PASS', 'FAIL', 'PARTIAL', 'NOT_RUN', 'BLOCKED', 'NOT_APPLICABLE', 'SKIP')
ORIGINS = ('firsthand', 'independently_reviewed', 'reported', 'unknown')
TECH_DISPOSITIONS = ('NOT_REVIEWED', 'READY_FOR_REVIEW', 'CORRECTION_REQUIRED', 'ACCEPTED', 'BOUNDED_ACCEPTANCE', 'HOLD')
BIZ_DISPOSITIONS = ('NOT_RECORDED', 'READY_FOR_OWNER', 'ACCEPTED', 'REJECTED', 'HOLD', 'NOT_APPLICABLE')
REVIEW_MODES = ('self_review', 'independent_review')
FORBIDDEN = re.compile(r'(secret|passwd|password|token|api[-_]?key|credential|private[-_]?key)', re.I)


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
    if branch == 'HEAD':
        raise ValueError('start the task on a named branch, not detached HEAD')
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
    current = revision(root)
    dispositions = {'technical': {'status': 'NOT_REVIEWED'}, 'business': {'status': 'NOT_RECORDED'}}
    dispositions.update(data.get('dispositions', {}))
    stale = {kind: row for kind, row in dispositions.items()
             if 'candidate' in row and row['candidate'] != current}
    return {**data, 'reconcile_required': data['revision'] != current,
            'dispositions': dispositions, 'stale_dispositions': stale}


def evidence_text(value, field, limit=200):
    if (not isinstance(value, str) or not value.strip() or len(value.strip()) > limit
            or any(c in value for c in '\r\n\t') or FORBIDDEN.search(value)):
        raise ValueError(f'{field} must be 1–{limit} single-line characters with no credentials')
    return value.strip()


def disposition(root, state, key, kind, status, by='', reference='', scope='', note='',
                review_mode='self_review', evidence_refs=None, residuals=None):
    kinds = {'technical': TECH_DISPOSITIONS, 'business': BIZ_DISPOSITIONS}
    if kind not in kinds or status not in kinds[kind]:
        raise ValueError('invalid disposition kind or status')
    if kind == 'technical' and review_mode not in REVIEW_MODES:
        raise ValueError('invalid review mode')
    fields = {'reviewer': by, 'authority_ref': reference, 'scope': scope}
    if status not in ('NOT_REVIEWED', 'NOT_RECORDED'):
        fields = {k: evidence_text(v, k) for k, v in fields.items()}
    else:
        fields = {k: evidence_text(v, k) for k, v in fields.items() if v}
    refs = [evidence_text(v, 'evidence_ref') for v in evidence_refs or ()]
    gaps = [evidence_text(v, 'residual') for v in residuals or ()]
    if kind == 'technical' and status in ('ACCEPTED', 'BOUNDED_ACCEPTANCE') and not refs:
        raise ValueError('technical acceptance requires evidence references')
    if status == 'BOUNDED_ACCEPTANCE' and not gaps:
        raise ValueError('bounded acceptance requires residuals')
    if note or status == 'NOT_APPLICABLE':
        fields['note'] = evidence_text(note, 'note')
    if kind == 'technical':
        fields['review_mode'] = review_mode
    path = task_file(state, key)
    with locked(path):
        data = load(path)
        current = revision(root)
        if data['phase'] == 'closed' or data['revision'] != current:
            raise ValueError('task closed or revision changed; reconcile before recording disposition')
        rows = data.setdefault('dispositions', {})
        if kind in rows:
            data.setdefault('disposition_history', []).append({'kind': kind, 'record': rows[kind]})
        rows[kind] = dict(fields, status=status, candidate=current, authority_verified=False,
                          recorded_at=now(), evidence_refs=refs, residuals=gaps)
        save(path, data)
    return resume(root, state, key)


def validate_evidence(status, fields, reason='reason'):
    if status not in EVIDENCE_STATUSES:
        raise ValueError('unknown evidence status')
    if 'origin' in fields and fields['origin'] not in ORIGINS:
        raise ValueError('unknown evidence origin')
    if status == 'PARTIAL':
        for key in ('verified_scope', 'remaining_scope'):
            evidence_text(fields.get(key), key)
    if status == 'NOT_APPLICABLE':
        evidence_text(fields.get(reason), reason)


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
        for result in results:
            validate_evidence(result.get('status'), result)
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
