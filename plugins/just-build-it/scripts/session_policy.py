# SPDX-License-Identifier: MIT
"""Plugin-owned session record, independent of the project control files."""
import hashlib
import json
import os
from pathlib import Path
import sys

CONTROLS = ('ACTIVE', 'BASE', 'CORE_BASE', 'FROZEN', 'DONE', 'TEST_CMD')


def record_path(root):
    key = hashlib.sha256(os.fsencode(os.path.normcase(os.path.realpath(root)))).hexdigest()
    return Path.home() / '.just-build-it' / 'sessions' / (key + '.json')


def controls(root):
    pipeline = Path(root) / '.hoard-pipeline'
    if pipeline.is_symlink():
        raise ValueError('Invalid pipeline directory')
    values = {}
    for name in CONTROLS:
        path = pipeline / name
        if path.is_symlink():
            raise ValueError('Invalid link: ' + name)
        values[name] = path.read_bytes().hex() if path.exists() else None
    return values


def active(root):
    record = record_path(root)
    try:
        expected = json.loads(record.read_text(encoding='utf-8'))
    except FileNotFoundError:
        if os.path.lexists(Path(root) / '.hoard-pipeline/ACTIVE'):
            raise ValueError('Unverified ACTIVE or FROZEN: stop automation, review and archive .hoard-pipeline outside the project, then repeat preflight and start')
        return False
    current = controls(root)
    if expected != current or current['ACTIVE'] is None:
        raise ValueError('Session mismatch: ACTIVE, BASE, CORE_BASE, FROZEN, DONE or TEST_CMD')
    return True


def start(root):
    from path_policy import load_frozen
    from core_check import git

    pipeline = Path(root) / '.hoard-pipeline'
    before = controls(root)
    if active(root) or any(before[k] is not None for k in ('DONE', 'CORE_BASE')):
        raise ValueError('Session already exists')
    load_frozen(root)
    base = (pipeline / 'BASE').read_text(encoding='utf-8').strip()
    if not base or '\n' in base:
        raise ValueError('Expected one BASE revision')
    commit = git(root, 'rev-parse', '--verify', '--end-of-options', base + '^{commit}')
    (pipeline / 'BASE').write_bytes(commit)
    record = record_path(root)
    record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with record.open('x', encoding='utf-8') as stream:
        (pipeline / 'ACTIVE').touch(exist_ok=False)
        json.dump(controls(root), stream)


def mount(root, paths):
    from core_check import check, git

    pipeline = Path(root) / '.hoard-pipeline'
    if not active(root) or (pipeline / 'CORE_BASE').exists() or not paths:
        raise ValueError('Expected first mount and explicit paths')
    if check(root):
        raise ValueError('Frozen files changed before mount')
    for path in paths:
        if (not path.strip() or path.startswith(('#', '/', '-')) or '..' in path.split('/')
                or any(c in path for c in '\r\n:*?[]\\') or path != path.strip()):
            raise ValueError('Invalid mount path')
        git(root, 'cat-file', '-e', 'HEAD:' + path)
    with (pipeline / 'CORE_BASE').open('xb') as stream:
        stream.write(git(root, 'rev-parse', 'HEAD'))
    with (pipeline / 'FROZEN').open('a', encoding='utf-8') as stream:
        stream.write('\n' + '\n'.join(paths) + '\n')
    record = record_path(root)
    pending = record.with_suffix('.pending')
    with pending.open('x', encoding='utf-8') as stream:
        json.dump(controls(root), stream)
    pending.replace(record)


def finish(root):
    pipeline = Path(root) / '.hoard-pipeline'
    if not active(root) or (pipeline / 'STATE').read_text().strip() != 'finishing':
        raise ValueError('Stop hook has not authorized finish')
    (pipeline / 'DONE').touch(exist_ok=False)
    (pipeline / 'ACTIVE').unlink()
    record_path(root).unlink()


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    from path_policy import project_root

    verifying = sys.argv[1:] == ['verify']
    try:
        root = project_root(require_git=verifying)
        if verifying:
            sys.exit(0 if active(root) else 1)
    except Exception as error:
        # Stop reserves 1 exclusively for a confirmed inactive session.
        print(f'Session verification failed: {error}', file=sys.stderr)
        sys.exit(2)
    if sys.argv[1:] == ['test']:
        import shutil
        import subprocess

        if not active(root):
            sys.exit('Inactive session')
        command = (Path(root) / '.hoard-pipeline/TEST_CMD').read_text(encoding='utf-8').strip()
        if not command:
            sys.exit('Missing test command')
        sys.exit(subprocess.call([shutil.which('bash') or 'bash', '-c', command], cwd=root))
    elif sys.argv[1:] == ['start']:
        start(root)
    elif sys.argv[1:2] == ['mount']:
        mount(root, sys.argv[2:])
    elif sys.argv[1:] == ['finish']:
        finish(root)
    else:
        sys.exit('Expected start, verify, test, mount PATH..., or finish')
