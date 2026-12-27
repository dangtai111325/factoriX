"""Delivery evidence ledger for one task revision.

One owner-approved plan records the up-front choices — new or existing task
worktree, backup strategy, delivery target and acceptance — so nothing asks for a
second approval per field. It then collects the facts a release has to show: CI
result on the branch head, merged commit (which may differ from that head), VPS
checkout revision, deployed revision only when the target is a deployment,
post-deployment check and cleanup, plus an optional post-merge CI run.

A ``checkout`` target is the docs/harness-only case: the delivery is complete
with the checkout at the merged SHA and its checks, and ``deploy`` cannot be
recorded, so nothing pretends a container was replaced. A ``local`` target is the
fast track for a tiny change: the existing task worktree stays as it is and only
local verification at an exact revision plus cleanup are recorded, with no push,
merge, remote CI or deployment claimed.

It never pushes, merges, deploys, restarts, runs product tests or deletes, never
changes the task phase and never closes a task: closure stays the human-only
``tasks.close`` decision. Evidence is mirrored to
``<state>/../delivery/<task>.json``, so a stage (typically cleanup) can still be
recorded and the final status read after the task worktree is gone.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

from . import repo, tasks

SCHEMA = 1
REQUIRED = ('ci', 'merge', 'sync', 'deploy', 'postdeploy', 'cleanup')
TARGETS = {'checkout': ('ci', 'merge', 'sync', 'postdeploy', 'cleanup'),
           'local': ('local', 'cleanup'),
           'local-deploy': ('local', 'build', 'deploy', 'postdeploy', 'cleanup'),
           'deploy': ('ci', 'merge', 'sync', 'deploy', 'postdeploy', 'cleanup')}
ORDER = ('local', 'build', 'ci', 'merge', 'ci-postmerge', 'sync', 'deploy', 'postdeploy', 'cleanup')
WORKTREES = ('new', 'existing')
BACKUPS = ('none', 'pg', 'td', 'both')
STATUSES = tasks.EVIDENCE_STATUSES
ORIGINS = tasks.ORIGINS
IMAGE_ID = re.compile(r'sha256:[0-9a-f]{64}\Z')
HEX64 = re.compile(r'[0-9a-f]{64}\Z')
SHA = re.compile(r'[0-9a-f]{40}\Z')
FORBIDDEN = re.compile(r'(secret|passwd|password|token|api[-_]?key|credential|private[-_]?key)', re.I)
MAX_FILES = 500
_RANK = {stage: index for index, stage in enumerate(ORDER)}

#: Required values per stage; ``sha`` fields are full commit IDs and ``choices``
#: are closed vocabularies.
STAGES = {
    'build': {'requires': ('revision', 'image_id', 'image_revision'),
              'sha': ('revision', 'image_revision'), 'image_id': ('image_id',),
              'optional': ('package_sha256', 'observed_at'), 'hex64': ('package_sha256',)},
    'local': {'requires': ('revision', 'check', 'observed'), 'sha': ('revision',)},
    'ci': {'requires': ('commit', 'provider', 'run', 'conclusion'),
           'sha': ('commit',), 'choices': {'conclusion': ('success', 'failure', 'cancelled')}},
    'merge': {'requires': ('commit', 'source_head', 'branch', 'pr'), 'sha': ('commit', 'source_head')},
    'ci-postmerge': {'requires': ('commit', 'provider', 'run', 'conclusion'),
                     'sha': ('commit',), 'choices': {'conclusion': ('success', 'failure', 'cancelled')}},
    'sync': {'requires': ('revision', 'target', 'method'), 'sha': ('revision',)},
    'deploy': {'requires': ('revision', 'environment', 'service'), 'sha': ('revision',)},
    'postdeploy': {'requires': ('check', 'observed')},
    'cleanup': {'requires': ('scope', 'residual')},
}

LOCAL_SPECS = {
    'local': {**STAGES['local'], 'optional': ('test_receipt_ref', 'observed_at')},
    'build': STAGES['build'],
    'deploy': {
        'requires': ('revision', 'environment', 'service', 'image_id', 'image_revision',
                     'running_image_id', 'running_revision', 'previous_accepted_ref', 'release_override_ref'),
        'optional': ('migration_head', 'config_revision', 'served_revision', 'rollback_ref',
                     'rollback_status', 'observed_at'),
        'sha': ('revision', 'image_revision', 'running_revision', 'served_revision'),
        'image_id': ('image_id', 'running_image_id'),
    },
    'postdeploy': {
        'requires': ('revision', 'image_id', 'environment', 'check', 'observed', 'health', 'browser'),
        'optional': ('test_receipt_ref', 'served_revision', 'observed_at'),
        'sha': ('revision', 'served_revision'), 'image_id': ('image_id',),
        'choices': {'health': ('PASS', 'FAIL', 'BLOCKED', 'NOT_RUN'),
                    'browser': ('PASS', 'FAIL', 'PARTIAL', 'BLOCKED', 'NOT_RUN', 'NOT_APPLICABLE')},
    },
    'cleanup': {**STAGES['cleanup'], 'optional': ('retained_ref', 'observed_at')},
}


def _spec(target, stage):
    if target == 'local-deploy':
        return LOCAL_SPECS[stage]
    return {**STAGES[stage], 'optional': ('retained_ref', 'rollback_ref', 'rollback_status', 'observed_at')}


LIMITS = {
    'verification': 'Records what the caller states about CI, VCS, the VPS and the deployment. '
                    'It checks shape, order and revision consistency, not the truth of a claim.',
    'approval': 'Owner approval is an attestation only. The harness cannot authenticate the signer, '
                'so it is never reported as verified and is not a delegated grant of rights.',
    'acceptance': 'Evidence completeness is neither technical nor business acceptance.',
    'actions': 'No push, merge, deploy, restart, product test or deletion is performed here.',
    'closure': 'Administrative closure is human-only. Delivery evidence never changes the task phase.',
}


def _text(value, field, limit=200):
    if not isinstance(value, str):
        raise ValueError(f'{field} must be text')
    value = value.strip()
    if not value or len(value) > limit or any(char in value for char in '\r\n\t') or FORBIDDEN.search(value):
        raise ValueError(f'{field} must be 1–{limit} single-line characters with no credentials')
    return value


def _backup(value):
    value = str(value).strip()
    if value in BACKUPS:
        return value
    if value.startswith('scoped:'):
        return 'scoped:' + _text(value[len('scoped:'):], 'backup scope', 100)
    raise ValueError('backup must be none, pg, td, both or scoped:<what>')


def _room(data):
    room = data.setdefault('delivery', {'schema': SCHEMA, 'plan': None, 'records': []})
    room.setdefault('records', [])
    room.setdefault('plan', None)
    room.setdefault('history', [])
    return room


def _ledger(state, key):
    """Stable location independent of the worktree hash inside ``state``."""
    if not tasks.TASK_ID.fullmatch(key):
        raise ValueError('invalid task ID')
    return state.parent / 'delivery' / f'{key}.json'


def _read(root, state, key):
    """Ledger is the delivery source of truth; the task record supplies phase and bindings."""
    task_path = tasks.task_file(state, key)
    task = tasks.load(task_path) if task_path.is_file() else None
    ledger = _ledger(state, key)
    if ledger.is_file():
        data = json.loads(ledger.read_text(encoding='utf-8'))
        data['delivery'] = _room(data)
        return data, task, task_path
    if task is None:
        raise ValueError('no task record or delivery ledger for ' + key + '; start the task in its worktree')
    data = {'schema': SCHEMA, 'id': task['id'], 'worktree': str(root), 'phase': task['phase'],
            'baseline': task['baseline'], 'delivery': _room(task)}
    return data, task, task_path


def _write(state, key, data, task_path):
    """Persist the ledger; mirror the delivery section into the reachable task record."""
    path = _ledger(state, key)
    tasks.save(path, {'schema': SCHEMA, 'id': data['id'], 'worktree': data['worktree'],
                      'phase': data['phase'], 'baseline': data['baseline'],
                      'delivery': data['delivery']})
    if task_path is not None and task_path.is_file():
        with tasks.locked(task_path):
            task = tasks.load(task_path)
            task['delivery'] = data['delivery']
            tasks.save(task_path, task)


def _plan_id(scope, files):
    return hashlib.sha256((scope + '\n' + '\n'.join(files)).encode()).hexdigest()[:12]


def _planned_file(root, name):
    rel = str(name).strip().replace('\\', '/')
    if not rel or rel.startswith('/') or '..' in rel.split('/'):
        raise ValueError('plan file must be a repository-relative path: ' + rel)
    if repo.safe_file(root, rel) is None:
        raise ValueError('plan file is not a readable tracked source file: ' + rel)
    if repo.DENIED.search(rel) or any(part.startswith('.env') or part in repo.EXCLUDED
                                      for part in rel.split('/')):
        raise ValueError('plan file is excluded from delivery scope: ' + rel)
    return rel


def _changed(root, baseline_head):
    raw = repo.git(root, 'diff', '--name-only', '--no-renames', '-z', baseline_head, '--').split(b'\0')
    raw += repo.git(root, 'ls-files', '--others', '--exclude-standard', '-z').split(b'\0')
    return sorted({os.fsdecode(name) for name in raw if name})


def _values(stage, spec, pairs):
    allowed = spec['requires'] + spec.get('optional', ())
    values = {}
    for raw in pairs or ():
        name, separator, value = str(raw).partition('=')
        if not separator:
            raise ValueError('--set expects KEY=VALUE: ' + str(raw))
        name = name.strip()
        if name not in allowed:
            raise ValueError(f'unknown field {name!r} for {stage}; allowed: ' + ', '.join(allowed))
        if name in values:
            raise ValueError('duplicate field: ' + name)
        values[name] = _text(value, name)
    return values


def _validated(stage, spec, status, values):
    missing = [field for field in spec['requires'] if field not in values]
    if status == 'PASS' and missing:
        raise ValueError(f'{stage} PASS needs fields: ' + ', '.join(missing))
    for field in spec.get('sha', ()):
        if field in values and not SHA.fullmatch(values[field]):
            raise ValueError(f'{field} must be a full 40-character lowercase commit SHA')
    for kind, pattern in (('image_id', IMAGE_ID), ('hex64', HEX64)):
        for field in spec.get(kind, ()):
            if field in values and not pattern.fullmatch(values[field]):
                raise ValueError(f'invalid {field}')
    for field, choices in spec.get('choices', {}).items():
        if field in values and values[field] not in choices:
            raise ValueError(f'{field} must be one of: ' + ', '.join(choices))
    if stage == 'cleanup' and status == 'PASS' and values.get('residual', '').lower() != 'none':
        raise ValueError('cleanup PASS requires --set residual=none; record residual work as NOT_RUN or FAIL')
    return values


def _conflicts(baseline_head, plan, by_stage):
    conflicts = []
    if plan['baseline']['head'] != baseline_head:
        conflicts.append('plan was recorded against a different task baseline')
    ci, merge = by_stage.get('ci'), by_stage.get('merge')
    post = by_stage.get('ci-postmerge')
    if ci and merge and ci['values'].get('commit') and merge['values'].get('source_head') and ci['values']['commit'] != merge['values']['source_head']:
        conflicts.append(f'ci.commit {ci["values"]["commit"][:12]} must equal merge.source_head '
                         f'{merge["values"]["source_head"][:12]} (record a post-merge run as ci-postmerge)')
    if post and merge and post['values'].get('commit') != merge['values'].get('commit'):
        conflicts.append('ci-postmerge.commit must equal merge.commit')
    for stage in ('ci', 'ci-postmerge'):
        run = by_stage.get(stage)
        if run and run['status'] == 'PASS' and run['values'].get('conclusion') not in (None, 'success'):
            conflicts.append(f'{stage} conclusion {run["values"]["conclusion"]} contradicts a PASS result')
    for stage in ('sync', 'deploy'):
        record = by_stage.get(stage)
        if record and merge and record['values'].get('revision') != merge['values'].get('commit'):
            conflicts.append(f'{stage}.revision must equal merge.commit')
    cleanup = by_stage.get('cleanup')
    if cleanup and cleanup['status'] == 'PASS' and cleanup['values'].get('residual', '').lower() != 'none':
        conflicts.append('cleanup PASS with residual work recorded')
    if plan['target'] in ('local', 'local-deploy'):
        local = by_stage.get('local')
        if local and local['status'] == 'PASS' and local['values'].get('revision') != local['revision']['head']:
            conflicts.append('local.revision must equal recorded candidate')
    if plan['target'] == 'local-deploy':
        fields = {stage: row['values'] for stage, row in by_stage.items()}

        def equal(left, right):
            a, x = left.split('.')
            b, y = right.split('.')
            lhs, rhs = fields.get(a, {}).get(x), fields.get(b, {}).get(y)
            if lhs is not None and rhs is not None and lhs != rhs:
                conflicts.append(f'{left} must equal {right}')

        for left, right in (
            ('build.revision', 'local.revision'), ('build.image_revision', 'build.revision'),
            ('deploy.revision', 'build.revision'), ('deploy.image_revision', 'build.revision'),
            ('deploy.image_id', 'build.image_id'), ('deploy.running_image_id', 'build.image_id'),
            ('deploy.running_revision', 'deploy.revision'), ('postdeploy.revision', 'deploy.revision'),
            ('postdeploy.image_id', 'deploy.image_id'), ('postdeploy.environment', 'deploy.environment'),
            ('deploy.served_revision', 'deploy.revision'), ('postdeploy.served_revision', 'postdeploy.revision'),
        ):
            equal(left, right)
        post = by_stage.get('postdeploy')
        if post and post['status'] == 'PASS':
            values = post['values']
            if (values.get('health') != 'PASS' or values.get('browser') not in ('PASS', 'NOT_APPLICABLE')
                    or (values.get('browser') == 'NOT_APPLICABLE' and not post.get('note'))):
                conflicts.append('postdeploy PASS requires health and browser evidence')
    return conflicts


def status(root, state, key):
    """Read-only report. Never mutates the task record, its phase or the ledger."""
    saved, task, _ = _read(root, state, key)
    room = saved['delivery']
    plan, records = room['plan'], room['records']
    phase = task['phase'] if task else saved.get('phase')
    live = bool(plan) and plan.get('worktree') == str(root)
    current = tasks.revision(root)
    stale = [record for record in records
             if live and record.get('worktree') == str(root) and record['revision'] != current]
    by_stage = {record['stage']: record for record in records if record not in stale}
    missing = [stage for stage in (plan['stages'] if plan else []) if stage not in by_stage]
    not_passed = [f'{stage}={record["status"]}' for stage, record in by_stage.items()
                  if record['status'] != 'PASS']
    conflicts = _conflicts(saved['baseline']['head'], plan, by_stage) if plan else []
    history = room['history']
    tested = next((r for r in reversed(history + records)
                   if r['stage'] in ('local', 'deploy') and r['status'] == 'PASS'
                   and r['values'].get('revision') == r['revision']['head']
                   and (r['stage'] != 'deploy' or (
                       r['values'].get('running_image_id') == r['values'].get('image_id')
                       and r['values'].get('running_revision') == r['values'].get('revision')
                       and (not r['values'].get('served_revision')
                            or r['values'].get('served_revision') == r['values'].get('revision'))
                   ))), None) if plan and plan['target'] == 'local-deploy' else None
    changed = _changed(root, saved['baseline']['head']) if live and plan else []
    unapproved = [name for name in changed if name not in set(plan['files'])] if plan else []
    note = ('Delivery evidence is evaluated in its recording worktree; unapproved paths are '
            'reported for review, not blocked.' if live else
            'Read from the durable ledger; this checkout is not the delivery worktree, so revision '
            'staleness and unapproved paths cannot be re-checked here.')
    if plan and plan['target'] == 'local':
        note += (' Target local records local verification only: no push, merge, remote CI or '
                 'deployment is claimed.')
    return {
        'task': saved['id'],
        'phase': phase,
        'source': 'delivery ledger' if _ledger(state, key).is_file() else 'task record',
        'worktree': plan['worktree'] if plan else saved.get('worktree'),
        'worktree_match': live,
        'revision': current if live else None,
        'target': plan['target'] if plan else None,
        'plan': plan,
        'records': sorted(by_stage.values(), key=lambda record: _RANK[record['stage']]),
        'history': history, 'history_count': len(history),
        'last_tested_candidate': ({'head': tested['revision']['head'],
                                   'image_id': tested['values'].get('image_id'),
                                   'stage': tested['stage']} if tested else None),
        'stale': [{'stage': record['stage'], 'recorded_at': record['at']} for record in stale],
        'missing': missing,
        'not_passed': not_passed,
        'unapproved_paths': unapproved,
        'conflicts': conflicts,
        'evidence_complete': bool(plan) and not missing and not not_passed and not conflicts and not stale,
        'note': note,
        'administrative_close': {
            'permission': 'human-only',
            'performed': False,
            'note': 'Delivery evidence does not close the task. tasks close still requires current '
                    'wiki/knowledge/graph reviews and a passing receipt.',
        },
        'limits': dict(LIMITS),
    }


def plan(root, state, key, scope, approved_by, reference, worktree, target, backup,
         files=None, acceptance=''):
    """Record the approved choices once; all evidence stages are then covered without new approvals."""
    scope = _text(scope, 'scope', 500)
    if worktree not in WORKTREES:
        raise ValueError('worktree must be one of: ' + ', '.join(WORKTREES))
    if target not in TARGETS:
        raise ValueError('target must be one of: ' + ', '.join(TARGETS))
    if target in ('local', 'local-deploy') and worktree != 'existing':
        raise ValueError('local target uses the existing task worktree; do not create a branch or worktree')
    backup = _backup(backup)
    acceptance = _text(acceptance, 'acceptance', 300) if str(acceptance).strip() else ''
    branch = repo.git(root, 'rev-parse', '--abbrev-ref', 'HEAD').decode().strip()
    if branch == 'HEAD' or (target not in ('local', 'local-deploy') and branch in {'iiot-platform', 'main', 'master'}):
        raise ValueError('use a named branch; remote delivery evidence must be recorded on a task branch, not on main, master or iiot-platform')
    names = sorted({_planned_file(root, name) for name in files or ()})
    if len(names) > MAX_FILES:
        raise ValueError(f'at most {MAX_FILES} planned files')
    approval = {
        'by': _text(approved_by, 'approved-by'),
        'reference': _text(reference, 'approval-ref'),
        'at': tasks.now(),
        'verified': False,
        'note': 'Owner attestation supplied by the caller; the harness cannot authenticate it and it '
                'grants no push, merge, deploy, close or deletion right.',
    }
    with tasks.locked(_ledger(state, key)):
        data, task, task_path = _read(root, state, key)
        if data['worktree'] != str(root):
            raise ValueError('delivery ledger already belongs to a different worktree; use a unique task ID')
        if task is None:
            raise ValueError('start the task in its worktree before approving a plan')
        if task['phase'] == 'closed':
            raise ValueError('closed task')
        if data['delivery']['records']:
            raise ValueError('evidence already recorded; a changed plan needs a new task record')
        data['delivery']['plan'] = {
            'schema': SCHEMA, 'id': _plan_id(scope, names), 'created': tasks.now(),
            'worktree': str(root), 'worktree_mode': worktree, 'scope': scope, 'target': target,
            'backup': backup, 'acceptance': acceptance, 'files': names,
            'stages': list(TARGETS[target]), 'baseline': dict(task['baseline']), 'approval': approval,
        }
        _write(state, key, data, task_path)
    return status(root, state, key)


def record(root, state, key, stage, result, source, pairs=None, note='', origin='',
           verified_scope='', remaining_scope=''):
    """Record caller-supplied evidence; do not execute any delivery action."""
    if stage not in ORDER:
        raise ValueError('unknown delivery stage: ' + str(stage))
    if result not in STATUSES:
        raise ValueError('status must be one of: ' + ', '.join(STATUSES))
    source = _text(source, 'source')
    metadata = {k: _text(v, k) for k, v in dict(note=note, origin=origin,
                verified_scope=verified_scope, remaining_scope=remaining_scope).items() if v}
    tasks.validate_evidence(result, metadata, reason='note')
    with tasks.locked(_ledger(state, key)):
        data, task, task_path = _read(root, state, key)
        if data['worktree'] != str(root) and (stage != 'cleanup' or task is not None):
            raise ValueError('delivery ledger belongs to a different worktree; refusing foreign mutation')
        if task is not None and task['phase'] == 'closed':
            raise ValueError('closed task')
        room = data['delivery']
        approved = room['plan']
        if not approved:
            raise ValueError('no approved plan; record one with delivery plan and the owner attestation')
        target = approved['target']
        local_deploy = target == 'local-deploy'
        if target == 'local' and stage in ('ci', 'merge', 'sync'):
            raise ValueError('local target records local verification only; no remote CI, merge or VPS sync is claimed')
        if stage == 'deploy' and target not in ('deploy', 'local-deploy'):
            raise ValueError(f'delivery target is {target}; no Docker deployment is recorded')
        if stage == 'ci-postmerge' and 'merge' not in approved['stages']:
            raise ValueError(f'merge is not part of the {target} target; no post-merge CI is recorded')
        if (local_deploy and stage not in approved['stages']) or (stage == 'build' and not local_deploy):
            raise ValueError(f'{stage} is not part of the {target} target')
        spec = _spec(target, stage)
        values = _validated(stage, spec, result, _values(stage, spec, pairs))
        if local_deploy and result != 'PASS' and not (note or (result == 'PARTIAL' and remaining_scope)):
            raise ValueError('non-PASS local-deploy record requires a note')
        if local_deploy and stage == 'postdeploy' and result == 'PASS':
            if values['health'] != 'PASS' or values['browser'] not in ('PASS', 'NOT_APPLICABLE'):
                raise ValueError('postdeploy PASS requires health PASS and applicable browser evidence')
            if values['browser'] == 'NOT_APPLICABLE' and not note:
                raise ValueError('browser NOT_APPLICABLE requires a reason in note')
        records = room['records']
        recorded = {row['stage'] for row in records}
        earlier = [name for name in approved['stages'] if _RANK[name] < _RANK[stage] and name not in recorded]
        recovery = local_deploy and stage == 'cleanup' and any(row['status'] != 'PASS' for row in records)
        if earlier and not recovery:
            raise ValueError('record earlier stage evidence first: ' + ', '.join(earlier))
        current = tasks.revision(root)
        kept = []
        for row in records:
            same = row['stage'] == stage
            downstream = local_deploy and _RANK[row['stage']] > _RANK[stage]
            if same or downstream:
                room['history'].append({**row, 'superseded_by': stage})
            else:
                kept.append(row)
        kept.append({'stage': stage, 'status': result, 'source': source, 'values': values,
                     'at': tasks.now(), 'revision': current, 'worktree': str(root), **metadata})
        room['records'] = kept
        _write(state, key, data, task_path)
    return status(root, state, key)
