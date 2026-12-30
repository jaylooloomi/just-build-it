#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Arthur Wang
"""PreToolUse(Bash) guard for hoarding sessions.

Allow only modeled commands and explicit test runners. This is not a sandbox: arbitrary programs
and interpreter bodies still require the post-operation core check.
Exit 2 + stderr = block. Exit 0 = allow.
"""
import json, os, re, shlex, sys
from session_policy import active
from path_policy import PathPolicy, PolicyError, project_root, event_cwd, run_guard, native_path

SCRIPTS = os.path.dirname(os.path.realpath(__file__))
ROOT = None
CMD = ''
POLICY = None

def log_block(root, rule, detail):
    """Append every blocked attempt to .hoard-pipeline/blocked.log — written by the hook, not the model."""
    try:
        import datetime
        line = detail.replace('\n', ' ⏎ ')[:300]
        with open(os.path.join(root, '.hoard-pipeline', 'blocked.log'), 'a', encoding='utf-8') as f:
            f.write(f"{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\t{rule}\t{line}\n")
    except Exception:
        pass

def deny(msg):
    if ROOT: log_block(ROOT, msg, CMD)
    script = os.path.join(SCRIPTS, 'session_policy.py').replace(os.sep, '/')
    sys.stderr.write(f'囤貨防線阻擋：{msg}。請改用檔案工具、git grep 或 python3 "{script}" test。\n')
    sys.exit(2)

def mark_redirections(cmd):
    """Keep the distinction between syntax `>` and quoted text `'>'`."""
    out, quote, escaped, i = [], None, False, 0
    while i < len(cmd):
        char = cmd[i]
        if escaped:
            out.append(char); escaped = False
        elif char == '\\' and quote != "'":
            out.append(char); escaped = True
        elif quote:
            out.append(char)
            if char == quote: quote = None
        elif char in "'\"":
            quote = char; out.append(char)
        elif char in '*?[{':
            deny('Quote literal patterns to avoid shell expansion')
        elif char == '>':
            fd = re.match(r'>&(\d+|-)', cmd[i:])
            if fd:
                out.append(" __JBI_OUT__ '&" + fd.group(1) + "' ")
                i += len(fd.group(0)) - 1
                i += 1
                continue
            append = i + 1 < len(cmd) and cmd[i + 1] == '>'
            out.append(' __JBI_APPEND__ ' if append else ' __JBI_OUT__ ')
            if append: i += 1
        else:
            out.append(char)
        i += 1
    return ''.join(out)


def segments(cmd):
    if any(token in cmd for token in ('<<', '$', '>|', '<>', '`', '<(', '>(', '__JBI_', '\\' + '\n')):
        deny('Unsupported shell expansion or heredoc')
    lex = shlex.shlex(mark_redirections(cmd), posix=True, punctuation_chars=';&|<>()\n')
    lex.whitespace_split = True
    lex.whitespace = ' \t\r'
    lex.commenters = ''
    seg = []
    for tok in lex:
        if tok in (';', '&&', '||', '|', '&', '(', ')', '\n') or set(tok) <= set(';&|()\n'):
            if seg: yield seg
            seg = []
            for char in tok:
                if char in '()': yield [char]
        else:
            seg.append(tok)
    if seg: yield seg

def executable_name(path):
    # Git Bash may invoke the same utility through an absolute Windows path
    # or its explicit .exe filename. Neither form changes the policy.
    name = path.replace('\\', '/').rsplit('/', 1)[-1].casefold()
    return name[:-4] if name.endswith('.exe') else name


def operands(args, value_options=()):
    """Skip options and their values, retaining file operands."""
    result, i, literal = [], 0, False
    while i < len(args):
        arg = args[i]
        if arg == '--' and not literal:
            literal = True
        elif not literal and arg in value_options:
            i += 1
        elif literal or not arg.startswith('-'):
            result.append(arg)
        i += 1
    return result


def check_target(target, cwd, recursive=False):
    if target in ('/dev/null', '/dev/stdout', '/dev/stderr') or re.fullmatch(r'&\d+', target):
        return
    try:
        reason = POLICY.check_write(target, cwd=cwd, recursive=recursive)
    except (PolicyError, OSError, ValueError) as error:
        deny(str(error))
    if reason:
        deny(reason)


def check_segment(seg, cwd):

    # Redirection belongs to the surrounding shell, before a cd or wrapper.
    for i, arg in enumerate(seg):
        if arg in ('__JBI_OUT__', '__JBI_APPEND__'):
            if i + 1 >= len(seg): deny('缺少 shell 寫入目標')
            check_target(seg[i + 1], cwd)
    # Strip redirection tokens before interpreting command operands.
    clean, i = [], 0
    while i < len(seg):
        if seg[i] in ('__JBI_OUT__', '__JBI_APPEND__'):
            i += 2
        else:
            clean.append(seg[i]); i += 1
    seg = clean
    if not seg: return cwd
    w = executable_name(seg[0])
    if '/' in seg[0] or '\\' in seg[0]:
        deny('Expected a command on the trusted PATH')
    if w == 'command' and seg[1:2] in (['-v'], ['-V']):
        return cwd
    if w in ('find', 'rg'):
        # Positive option lists exclude actions, preprocessors, compressed search
        # and output-file switches, including abbreviated and clustered forms.
        allowed = ({'-name', '-iname', '-type', '-path', '-maxdepth', '-mindepth', '-print', '-print0'}
                   if w == 'find' else
                   {'-n', '-i', '-l', '-F', '-g', '--files', '--hidden', '--glob', '--line-number', '--'})
        if any(arg.startswith('-') and arg not in allowed for arg in seg[1:]):
            deny('Unsupported search option')
        return cwd
    if w == 'pytest' or (w in ('python', 'python3') and seg[1:3] == ['-m', 'pytest']):
        args = seg[1:] if w == 'pytest' else seg[3:]
        if any(arg.startswith('@') or (arg.startswith('-') and arg not in ('-q', '-v', '-x', '-k'))
               for arg in args):
            deny('Use the pinned test command for custom options')
        return cwd
    if w in ('python', 'python3', 'bash') and len(seg) >= 2:
        candidate = native_path(seg[1])
        if not cwd and not os.path.isabs(candidate): deny('Missing script cwd')
        script = os.path.abspath(os.path.join(cwd or ROOT, candidate))
        if os.path.normcase(os.path.dirname(script)) == os.path.normcase(SCRIPTS):
            name = os.path.basename(script)
            if w == 'bash' and name in ('core_check.sh', 'removability_check.sh'):
                return cwd
            if w != 'bash' and name == 'session_policy.py' and seg[2:3] in (['mount'], ['test'], ['finish']):
                return cwd
    if w not in ('git', 'cat', 'echo', 'printf', 'ls', 'pwd', 'date', 'head', 'tail',
                 'grep', 'wc', 'sort', 'tee', 'touch', 'rm', 'rmdir', 'unlink', 'mkdir',
                 'cp', 'mv', 'truncate'):
        deny('Unsupported command: ' + w)
    if w == 'sort' and any(arg.startswith('-') for arg in seg[1:]):
        deny('Unsupported sort options')
    if w == 'git':
        sub, args = seg[1] if len(seg) > 1 else None, seg[2:]
        if sub not in ('push', 'status', 'log', 'diff', 'show', 'rev-parse', 'add', 'commit',
                       'ls-files', 'branch', 'grep'):
            deny('Unsupported git operation')
        if any(arg.startswith(('--output', '--exec', '--open-files-in-pager', '-O')) for arg in args):
            deny('Unsupported git output or executable option')
        if sub == 'branch' and any(arg not in ('--show-current', '--list', '-l', '-a', '-r', '-v', '-vv')
                                   for arg in args):
            deny('Use git branch --show-current or git branch --list')
        if sub == 'commit' and any(arg.startswith('--') and arg not in ('--', '--message', '--all', '--verbose')
                                   for arg in args):
            deny('Use git commit -m with a new message')
        if sub == 'push':
            flags = [a for a in args if a.startswith('-')]
            pos = [a for a in args if not a.startswith('-')]
            if any(f not in ('-u', '--set-upstream') for f in flags):
                deny("git push 帶 force/delete/mirror")
            if len(pos) != 2 or ':' in pos[1] or not pos[1].startswith('hoard/'):
                deny("git push 只允許 `git push [-u] <remote> hoard/<…>`")
    elif w == 'rm':
        flags = ''.join(a[1:] for a in seg[1:] if a.startswith('-') and not a.startswith('--'))
        if ('r' in flags or 'R' in flags or '--recursive' in seg) and ('f' in flags or '--force' in seg):
            deny("rm -rf")

    targets, recursive = [], False
    if w in ('tee', 'truncate', 'touch', 'rm', 'rmdir', 'unlink', 'mkdir'):
        targets = operands(seg[1:])
        recursive = w in ('rm', 'rmdir')
    elif w in ('mv', 'cp'):
        if len(seg) != 3 or any(arg.startswith('-') for arg in seg[1:]):
            deny('Expected a simple source and destination')
        source, destination = seg[1:]
        targets = [destination, os.path.join(destination, os.path.basename(source))]
        if w == 'mv':
            targets.append(source)
        recursive = True
    for target in targets:
        check_target(target, cwd, recursive)
    return cwd


def check_command(cmd, cwd):
    try:
        parsed = list(segments(cmd))
    except ValueError:
        deny('shell 指令無法解析，無法驗證凍結邊界')
    for seg in parsed:
        check_segment(seg, cwd)


def main():
    root = project_root()
    try:
        if not active(root):
            return
    except (ValueError, OSError) as error:
        deny(str(error))
    try:
        event = json.load(sys.stdin)
        ti = event.get('tool_input', {})
        cmd = ti.get('command', '')
        if not isinstance(cmd, str): raise ValueError('command must be a string')
    except (ValueError, TypeError, AttributeError):
        deny('無法解析工具輸入')
    global ROOT, CMD, POLICY
    ROOT, CMD = root, cmd
    try:
        POLICY = PathPolicy(root)
    except (PolicyError, OSError, ValueError) as error:
        deny(str(error))
    cwd = event_cwd(event, root)
    check_command(cmd, cwd)

if __name__ == '__main__':
    run_guard(main)
