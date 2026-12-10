"""Extract literal migration dependencies without importing Alembic/env.py."""
import ast
import re

MIGRATION = re.compile(r'^apps/center/migrations/versions/\d[^/]*\.py$')


def revision(path, raw):
    if not MIGRATION.match(path):
        return None
    values, line = {}, None
    for stmt in ast.parse(raw,filename=path).body:
        targets = stmt.targets if isinstance(stmt,ast.Assign) else [stmt.target] if isinstance(stmt,ast.AnnAssign) else []
        for target in targets:
            if isinstance(target,ast.Name) and target.id in {'revision','down_revision'}:
                values[target.id]=ast.literal_eval(stmt.value)
                if target.id=='revision':
                    line=stmt.lineno
    if set(values)!={'revision','down_revision'} or not isinstance(values['revision'],str):
        raise ValueError(f'{path}: literal revision and down_revision required')
    parent=values['down_revision']
    if parent is None:
        parents=()
    elif isinstance(parent,str):
        parents=(parent,)
    elif isinstance(parent,tuple) and all(isinstance(x,str) for x in parent):
        parents=parent
    else:
        raise ValueError(f'{path}: unsupported down_revision')
    return values['revision'], parents, line


def heads(items):
    if not items:
        return []
    referenced={p for parents in items.values() for p in parents}
    if missing:=referenced-items.keys():
        raise ValueError(f'missing Alembic parents: {sorted(missing)}')
    visited, visiting=set(),set()

    def visit(key):
        if key in visiting:
            raise ValueError('cycle in Alembic revision declarations')
        if key not in visited:
            visiting.add(key)
            for parent in items[key]:
                visit(parent)
            visiting.remove(key)
            visited.add(key)
    for key in items:
        visit(key)
    return sorted(items.keys()-referenced)
