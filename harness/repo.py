"""Read inputs from the Git worktree; put state outside it."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

CONFIG = json.loads(Path(__file__).with_name('config.json').read_text(encoding='utf-8'))
BASE = CONFIG['product_baseline']
SUFFIXES = {'.py', '.ts', '.tsx', '.mjs', '.md', '.sql', '.toml', '.json', '.yml', '.yaml', '.txt', '.sh', '.ps1', '.html', '.css', '.ini'}
EXCLUDED = {'generated', 'node_modules', '__pycache__', '.git', '.venv', 'dist', 'private', 'fixtures-private', 'secrets', '.cache'}
DENIED = re.compile(r'(^|[._-])(secret|secrets|credential|credentials|passwd|private[-_]?key|token)([._-]|$)', re.I)


def git(root, *args):
    return subprocess.run(['git', '--no-optional-locks', '-C', str(root), *args],
                          check=True, capture_output=True).stdout


def root_at(path):
    return Path(os.fsdecode(git(path, 'rev-parse', '--show-toplevel').rstrip(b'\n'))).resolve()


def tracked(root):
    return sorted(set(map(os.fsdecode, git(root, 'ls-files', '-z').split(b'\0'))) - {''})


def candidate(name):
    p = PurePosixPath(name)
    return (p.suffix in SUFFIXES or p.name in {'Dockerfile','pins.env'}) and not any(
        x.startswith('.env') or x in EXCLUDED or DENIED.search(x) for x in p.parts
    ) and not name.startswith(('harness/bench/', 'harness/work/', 'harness/toolchain/selftest/fixtures/'))


def safe_file(root, name):
    rel = PurePosixPath(name)
    if rel.is_absolute() or '..' in rel.parts:
        return None
    path = root
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            return None
    return path if path.is_file() and path.resolve().is_relative_to(root) else None


def kind(name):
    if name.startswith(('harness/', 'AGENTS.md')):
        return 'harness'
    if name.endswith('.md'):
        return 'documentation'
    if '/tests/' in name or name.startswith('tests/') or name == 'conftest.py':
        return 'test'
    if Path(name).suffix in {'.png', '.svg', '.ico', '.jpeg', '.jpg', '.woff2'}:
        return 'asset'
    if name.startswith('apps/') and (('/src/' in name and Path(name).suffix in {'.py', '.ts', '.tsx'}) or '/migrations/' in name):
        return 'runtime'
    if name.startswith('infrastructure/'):
        return 'infrastructure'
    return 'configuration'


def files(root):
    known = tracked(root)
    new = set(map(os.fsdecode, git(root, 'ls-files', '--others', '--exclude-standard', '-z').split(b'\0'))) - {''}
    # Never index arbitrary untracked notes, credentials, backups or binaries.
    return sorted(set(known) | {name for name in new if (name.startswith('harness/') or name=='AGENTS.md') and candidate(name)}), known


def inventory(root):
    names, known = files(root)
    known = set(known)
    for name in names:
        path = safe_file(root, name)
        allowed = path is not None and candidate(name) and path.stat().st_size <= 2_000_000
        content = path.read_bytes() if allowed else None
        if content is not None and b'\0' in content:
            content = None
        yield name, kind(name), name in known, content


def snapshot(root):
    rows = list(inventory(root))
    h = hashlib.sha256()
    for name, category, is_tracked, content in rows:
        for part in (os.fsencode(name), category.encode(), b'T' if is_tracked else b'U',
                     b'-' if content is None else hashlib.sha256(content).digest()):
            h.update(len(part).to_bytes(8, 'big'))
            h.update(part)
    return h.hexdigest(), rows


def diff_digest(root):
    h = hashlib.sha256(git(root, 'diff', '--no-ext-diff', '--binary', 'HEAD', '--'))
    for name in sorted(set(map(os.fsdecode, git(root, 'ls-files', '--others', '--exclude-standard', '-z').split(b'\0'))) - {''}):
        p = safe_file(root, name)
        h.update(os.fsencode(name) + b'\0')
        if p is not None and candidate(name) and p.stat().st_size <= 2_000_000:
            h.update(hashlib.sha256(p.read_bytes()).digest())
        else:
            h.update(b'untracked-opaque')
    return h.hexdigest()


def state_dir(root):
    supplied = os.getenv('HARNESS_STATE_DIR')
    approved=Path('/srv/dangtai/iiot-platform/state').resolve()
    managed=root.is_relative_to('/srv/dangtai') and approved.is_dir()
    default = approved if managed else Path.home() / '.cache' / 'factorix-harness'
    parent = Path(supplied).expanduser() if supplied else default
    parent = parent.resolve()
    if parent.is_relative_to(root):
        raise ValueError('HARNESS_STATE_DIR must be outside the checkout')
    if managed and not parent.is_relative_to(approved):
        raise ValueError('VPS state must stay inside the approved harness-state directory')
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:24]
    return parent / key
