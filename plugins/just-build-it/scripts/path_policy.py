#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Shared, canonical path policy for file tools and known shell write operations.

This is a guardrail, not a sandbox for arbitrary interpreters or scripts.
"""
import os
import re
import subprocess
import sys


class PolicyError(ValueError):
    pass


PROTECTED = re.compile(
    r'(^|/)(\.(?:git|just-build-it)(?:/.*)?'
    r'|\.hoard-pipeline(?:/(?:ACTIVE|BASE|CORE_BASE|FROZEN|DONE|STATE|START|DEADLINE|turns|TEST_CMD|blocked\.log)(?:/.*)?)?'
    r'|\.gitlab-ci\.ya?ml|\.github/workflows(?:/.*)?|migrations?(?:/.*)?'
    r'|\.circleci/config\.ya?ml|Jenkinsfile|azure-pipelines\.ya?ml|\.travis\.ya?ml'
    r'|appsettings[^/]*|\.env[^/]*|[^/]*\.config|[^/]*\.csproj'
    r'|package\.json|package-lock\.json|pnpm-lock\.yaml|[^/]*\.lock|bun\.lockb|[^/]*[.-]lock\.(?:json|yaml|yml)'
    r'|requirements[^/]*|Directory\.Packages\.props)$', re.I)


def project_root(*, require_git=False):
    root = os.environ.get('CLAUDE_PROJECT_DIR')
    if root:
        return os.path.realpath(native_path(root))
    try:
        result = subprocess.run(['git', 'rev-parse', '--show-toplevel'],
                                capture_output=True, encoding="utf-8", timeout=5, check=True)
        return os.path.realpath(result.stdout.strip())
    except subprocess.CalledProcessError:
        if require_git:
            raise
        # Outside a project there is no Git root. Never fall back to an
        # unguarded subdirectory when Git failed inside a checkout.
        from pathlib import Path
        here = Path.cwd()
        if any(os.path.lexists(parent / '.git') for parent in (here, *here.parents)):
            raise
        return str(here)


def native_path(path):
    # MSYS reports /c/... to shell hooks, Windows Python expects C:/...
    if os.name == 'nt' and re.match(r'^/[A-Za-z]/', path):
        return path[1] + ':' + path[2:]
    return path


def event_cwd(event, root):
    cwd = event.get('cwd')
    if cwd is None:
        return None
    if isinstance(cwd, str):
        cwd = native_path(cwd)
    if not isinstance(cwd, str) or not os.path.isabs(cwd) or not os.path.isdir(cwd):
        raise PolicyError('Invalid event cwd')
    cwd = canonical(cwd)
    if os.path.commonpath([canonical(root), cwd]) != canonical(root):
        raise PolicyError('Outside project cwd')
    return cwd


def run_guard(main):
    try:
        sys.stderr.reconfigure(encoding='utf-8')
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stdin.reconfigure(encoding='utf-8', errors='strict')
        main()
    except Exception as exc:
        # Only exit 2 blocks the tool. A parser/IO error must never leak exit 1.
        try:
            print('囤貨防線阻擋：無法驗證操作，請檢查工作目錄及輸入。', exc, file=sys.stderr)
        finally:
            sys.exit(2)


def canonical(path):
    return os.path.normcase(os.path.realpath(path))


def load_frozen(root):
    """Match entries and descendants even after a directory was removed or replaced.

    Empty or comments-only files are valid: a measured project can have no
    frozen candidates. Missing, unreadable or malformed files are errors.
    """
    try:
        with open(os.path.join(root, '.hoard-pipeline', 'FROZEN'), encoding='utf-8') as stream:
            lines = stream.read().splitlines()
    except (OSError, UnicodeError) as error:
        raise PolicyError('FROZEN missing or unreadable') from error
    entries = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        normalized = line.replace('\\', '/')
        if ('\0' in normalized or re.search(r'[*?\[\]]', normalized)
                or normalized.startswith('/') or re.match(r'^[A-Za-z]:', normalized)
                or '..' in normalized.split('/') or normalized.rstrip('/') in ('', '.')):
            raise PolicyError('Invalid FROZEN entry: ' + line)
        normalized = os.path.normpath(normalized).replace('\\', '/')
        if line.endswith(('/', '\\')):
            normalized += '/'
        entries.append(normalized)
    return entries


def is_frozen(rel, frozen):
    rel = os.path.normcase(os.path.normpath(rel)).replace('\\', '/')
    for entry in frozen:
        entry = os.path.normcase(entry).replace('\\', '/')
        if rel == entry.rstrip('/') or rel.startswith(entry.rstrip('/') + '/'):
            return True
    return False


class PathPolicy:
    def __init__(self, root):
        self.root = canonical(root)
        self.frozen = load_frozen(self.root)
        self.frozen_absolute = [canonical(os.path.join(self.root, entry))
                                for entry in self.frozen]

    def check_write(self, path, cwd=None, recursive=False):
        if not isinstance(path, str) or not path or '\0' in path:
            raise PolicyError('Invalid write target')
        # A literal target cannot safely represent shell expansion.
        if re.search(r'[$`*?\[\]{}]', path) or path.startswith('~'):
            raise PolicyError('Cannot resolve shell write target: ' + path)
        path = native_path(path)
        if not cwd and not os.path.isabs(path):
            raise PolicyError('Relative write requires an absolute event cwd')
        base = cwd or self.root
        lexical = os.path.abspath(os.path.join(base, path))
        absolute = canonical(lexical)
        if os.name == 'nt' and (':' in os.path.splitdrive(path)[1]
                                or any(part.endswith((' ', '.')) and part not in ('.', '..')
                                       for part in path.replace('\\', '/').split('/'))):
            return 'Ambiguous Windows path: ' + path
        if os.path.commonpath([self.root, absolute]) != self.root:
            return 'Outside project: ' + path
        for candidate in (lexical, absolute):
            rel = os.path.relpath(candidate, self.root).replace('\\', '/')
            if PROTECTED.search(rel):
                return '禁改清單：' + rel
        for frozen in self.frozen_absolute:
            if (absolute == frozen or absolute.startswith(frozen + os.sep)
                    or (recursive and frozen.startswith(absolute.rstrip(os.sep) + os.sep))):
                return '核心凍結：' + path
        if recursive and os.path.isdir(absolute):
            # Removing/moving a parent directory must not remove protected
            # descendants (e.g. mv .github backup or rm -r a/config-dir).
            for parent, dirs, files in os.walk(absolute):
                dirs[:] = [name for name in dirs if name not in ('.git', 'node_modules', '.venv', 'venv', '__pycache__')]
                for name in dirs + files:
                    rel = os.path.relpath(os.path.join(parent, name), self.root).replace('\\', '/')
                    if PROTECTED.search(rel):
                        return '禁改清單：' + rel
        return None
