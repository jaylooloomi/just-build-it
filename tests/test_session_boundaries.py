# SPDX-License-Identifier: MIT
"""Exercise production entry points with UTF-8 hook events, never execute probes."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

S = Path(__file__).resolve().parents[1] / 'plugins/just-build-it/scripts'


def invoke(root, script, *args, event=None):
    env = dict(os.environ, PYTHONIOENCODING='cp950', PYTHONUTF8='0')
    env.pop('CLAUDE_PROJECT_DIR', None)
    return subprocess.run([sys.executable, S / (script + '.py'), *args], cwd=root, env=env,
                          input=json.dumps(event, ensure_ascii=False).encode(), capture_output=True)


def git(root, *args):
    subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=t@example.org', *args],
                   cwd=root, check=True, capture_output=True)


def setup(root, frozen='docs'):
    root.mkdir()
    git(root, 'init', '-b', 'main')
    (root / 'docs').mkdir()
    (root / 'docs/design.md').write_bytes(b'base')
    git(root, 'add', '.')
    git(root, 'commit', '-m', 'base')
    p = root / '.hoard-pipeline'
    p.mkdir()
    for name, value in [('BASE', 'main'), ('FROZEN', frozen), ('TEST_CMD', 'exit 0')]:
        (p / name).write_text(value, encoding='utf-8')
    result = invoke(root, 'session_policy', 'start')
    assert result.returncode == 0, result.stderr
    return root


@pytest.fixture
def live(tmp_path, pin_session):
    return setup(tmp_path / 'repo', 'docs/')


def probe(root, command, tool='bash', **extra):
    field = 'command' if tool == 'bash' else 'file_path'
    event = {'cwd': str(root), 'tool_input': {field: command}}
    event.update(extra)
    return invoke(root, 'guard_' + tool, event=event)


@pytest.mark.parametrize('mount', [False, True])
@pytest.mark.parametrize('tool', ['bash', 'write', 'core'])
def test_directory_without_slash(tmp_path, pin_session, mount, tool):
    root = setup(tmp_path / 'repo', '' if mount else 'docs')
    if mount:
        assert invoke(root, 'session_policy', 'mount', 'docs').returncode == 0
    if tool == 'core':
        (root / 'docs/design.md').write_bytes(b'changed')
        assert invoke(root, 'core_check').returncode == 1
    else:
        path = 'docs/design.md'
        assert probe(root, 'echo x > ' + path if tool == 'bash' else path, tool).returncode == 2


def test_head_violation_survives_restored_index(live):
    (live / 'docs/design.md').write_bytes(b'changed')
    git(live, 'commit', '-am', 'violation')
    git(live, 'checkout', 'HEAD^', '--', 'docs/design.md')
    assert invoke(live, 'core_check').returncode == 1


@pytest.mark.parametrize('command', ['git branch -D demo', 'git branch -m new', 'git branch demo',
                                     'git commit --amend', 'git commit --amen -m changed'])
def test_no_history_rewrite(live, command):
    assert probe(live, command).returncode == 2


@pytest.mark.parametrize('tool', ['bash', 'write'])
def test_spec_protected_paths(live, tool):
    paths = ['NuGet.config', 'Cargo.lock', 'requirements.in', 'appsettings.yaml', 'a.csproj',
             'package.json', 'pnpm-lock.yaml', 'packages.lock.json', 'Jenkinsfile', 'migrations/a', '.env.local', '.gitlab-ci.yml',
             '.github/workflows/test.yml', '.hoard-pipeline/blocked.log']
    for path in paths:
        assert probe(live, 'echo x > ' + path if tool == 'bash' else path, tool).returncode == 2, path


@pytest.mark.parametrize('name', ['路徑 專案', '測試'])
def test_utf8_session(tmp_path, pin_session, name):
    root = setup(tmp_path / name)
    assert probe(root, 'ls').returncode == 0
    assert probe(root, '功能.py', 'write').returncode == 0
    for tool, command in [('bash', 'npm test'), ('write', 'docs/design.md')]:
        result = probe(root, command, tool)
        assert result.returncode == 2 and '阻擋' in result.stderr.decode()
    assert invoke(root, 'session_policy', 'mount', 'docs').returncode == 0
    assert invoke(root, 'session_policy', 'test').returncode == 0
    assert invoke(root, 'core_check').returncode == 0
    (root / '.hoard-pipeline/STATE').write_bytes(b'finishing')
    assert invoke(root, 'session_policy', 'finish').returncode == 0


def test_utf8_preflight(tmp_path):
    result = invoke(tmp_path, 'preflight', str(tmp_path))
    assert result.returncode == 0 and '≥' in result.stdout.decode()


@pytest.mark.parametrize('tool', ['bash', 'write'])
def test_unexpected_guard_error_is_denial(live, tool):
    data = ('[' * 10000 + ']' * 10000).encode()
    result = subprocess.run([sys.executable, S / ('guard_' + tool + '.py')], cwd=live,
                            input=data, capture_output=True)
    assert result.returncode == 2


@pytest.mark.parametrize('tool', ['bash', 'write'])
def test_event_cwd_controls_writes(live, tool):
    value = 'echo x > design.md' if tool == 'bash' else 'design.md'
    field = 'command' if tool == 'bash' else 'file_path'
    missing = {'tool_input': {field: value, 'cwd': str(live)}}
    assert invoke(live, 'guard_' + tool, event=missing).returncode == 2
    for cwd in (str(live / 'docs'), None, 'relative', str(live / 'missing')):
        assert probe(live, value, tool, cwd=cwd).returncode == 2
    assert probe(live, value, tool).returncode == 0


@pytest.mark.parametrize('tool', ['bash', 'write'])
def test_git_root_failure_does_not_disable_guard(live, tool):
    # Simulate a failed Git lookup while the hook runs in a subdirectory.
    event = {'cwd': str(live / 'docs'), 'tool_input': {'command': 'ls', 'file_path': 'file'}}
    env = dict(os.environ, GIT_DIR=str(live / 'missing'))
    env.pop('CLAUDE_PROJECT_DIR', None)
    result = subprocess.run([sys.executable, S / ('guard_' + tool + '.py')], cwd=live / 'docs',
                            env=env, input=json.dumps(event).encode(), capture_output=True)
    assert result.returncode == 2


def test_documented_commands_pass_guard(live):
    skill = (S.parent / 'skills/feature-hoarder/SKILL.md').read_text(encoding='utf-8')
    stop = (S / 'hoard-stop.sh').read_text(encoding='utf-8')
    active = skill.split('從此 hook 接管。', 1)[1]
    commands = [line.split(' #')[0].strip() for block in re.findall(r'```bash\n(.*?)```', active, re.S)
                for line in block.splitlines() if line.strip()]
    commands += re.findall(r'`((?:git|cat|touch|rm|bash|python3|date) [^`\n]+)`', active)
    commands += re.findall(r'((?:git|python3|bash) [^。；\n]+?)(?=。|；| 與 )', stop.split('finish() {', 1)[1])
    assert any('removability_check.sh' in cmd for cmd in commands)
    assert any('git push' in cmd for cmd in commands)
    assert any('session_policy.py' in cmd and 'finish' in cmd for cmd in commands)
    assert len(commands) >= 10
    for cmd in commands:
        cmd = (cmd.replace('scripts/', S.as_posix() + '/').replace('$S/', S.as_posix() + '/')
               .replace('${base}', 'a' * 40).replace('<BASE_SHA>', 'a' * 40)
               .replace('<date>', '2026-01-01').replace('<範圍>', 'app')
               .replace('<NN-slug>', '01-new').replace('<掛載點相對路徑...>', 'app/router.py'))
        assert probe(live, cmd).returncode == 0, cmd


def test_safe_queries_and_filters(live):
    for cmd in ['find . -name "*.py"', 'rg -n word docs', 'pytest -k "one or two"', 'git branch --show-current']:
        assert probe(live, cmd).returncode == 0, cmd
    for cmd in ['find . *', 'rg *', 'find . -delete', 'find . -exec ls {} +', 'find . -fprint docs/design.md',
                'rg --pre bash word', 'rg -z word', 'pytest -k x --junitxml=out', 'git stash',
                'git checkout -- .', 'git clean -fd', 'git branch --list -D demo']:
        assert probe(live, cmd).returncode == 2, cmd
