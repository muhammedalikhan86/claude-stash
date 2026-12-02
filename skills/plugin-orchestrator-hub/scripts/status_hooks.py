"""Keep the status site fresh from git hooks in the hub checkout (plugin-orchestrator-hub).

usage:
    python -I status_hooks.py install --hub <hub checkout>     write .git/hooks/post-commit and post-merge
    python -I status_hooks.py run --hub <hub checkout> [--merge] what the hooks call (in the background)
    python -I status_hooks.py run --hub <hub checkout> --force   rebuild now, whatever the last commit touched

install writes two small shell hooks. Each runs `run` in the background, so the commit returns at once,
and appends its output to <hub>/.git/status-autopublish.log. An existing hook that this script did not
write is kept as <name>.local and still runs first.

run does nothing unless the hub checkout is on hub.json `hub.mainBranch` and the commit (post-merge: the
whole merge, ORIG_HEAD..HEAD) touched a path that matches one of hub.json `status.refreshPaths` (regular
expressions on repo paths; default: the queue file and every PMBook). Then:

  - `status.publish` set: runs that command in the status repo. Placeholders: {log} the log line,
    {hub} the hub checkout, {scripts} this folder, {date} today. Example:
        python -I scripts/publish-status.py "{log}" --hub "{hub}" --patcher-dir "{scripts}"
  - not set: status_patch.py --hub, then copies the queue file over <status repo>/queue.md, then commits
    status.file and queue.md in the status repo, by path.

It commits locally and never pushes (pushing is status_push.py's job). This hook is the one owner of the
queue copy in the status repo; nothing else copies it.
"""
import datetime as dt
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
MARK = '# plugin-orchestrator-hub status hook'
HOOK = '''#!/bin/sh
{mark} (written by status_hooks.py install; re-run install to change it)
[ -x "$(dirname "$0")/{name}.local" ] && "$(dirname "$0")/{name}.local" "$@"
HUB="$(git rev-parse --show-toplevel)"
S="${{CLAUDE_CONFIG_DIR:-$HOME/.claude}}/skills/plugin-orchestrator-hub/scripts"
[ -f "$S/status_hooks.py" ] || S="{scripts}"
( python -I "$S/status_hooks.py" run --hub "$HUB" {flag} >> "$HUB/.git/status-autopublish.log" 2>&1 ) &
exit 0
'''


def git(cwd, *a, check=True):
    r = subprocess.run(['git', '-C', cwd, *a], capture_output=True, text=True, encoding='utf-8')
    if check and r.returncode:
        raise SystemExit(f'git {" ".join(a)}: {r.stderr.strip()}')
    return r.stdout.strip()


def load(hub):
    with open(os.path.join(hub, '.claude', 'hub.json'), encoding='utf-8') as f:
        return json.load(f)


def install(hub):
    hooks = git(hub, 'rev-parse', '--git-path', 'hooks')
    hooks = hooks if os.path.isabs(hooks) else os.path.join(hub, hooks)
    os.makedirs(hooks, exist_ok=True)
    for name, flag in (('post-commit', ''), ('post-merge', '--merge')):
        p = os.path.join(hooks, name)
        if os.path.exists(p):
            with open(p, encoding='utf-8', errors='replace') as f:
                old = f.read()
            if MARK not in old:
                os.replace(p, p + '.local')
                print(f'kept the old {name} as {name}.local (it still runs first)')
        with open(p, 'w', encoding='utf-8', newline='\n') as f:
            f.write(HOOK.format(mark=MARK, name=name, flag=flag, scripts=HERE.replace('\\', '/')))
        os.chmod(p, 0o755)
        print(f'wrote {p}')


def touched(hub, merge):
    rng = ['ORIG_HEAD', 'HEAD'] if merge else []
    if rng:
        out = git(hub, 'diff', '--name-only', *rng, check=False)
    else:
        out = git(hub, 'diff-tree', '--root', '--no-commit-id', '--name-only', '-r', '-m', 'HEAD', check=False)
    return [l for l in out.splitlines() if l]


def default_patterns(cfg):
    queue = cfg.get('paths', {}).get('queue') or '.claude/queue.md'
    pats = ['^' + re.escape(queue) + '$']
    for c in cfg.get('components', []):
        for p in c.get('statusPmbooks') or [c.get('pmbook')]:
            if p:
                pats.append('^' + re.escape(p) + '$')
    return pats


def run(hub, merge, force):
    cfg = load(hub)
    st = cfg.get('status', {})
    if not st.get('repo'):
        return
    main = cfg.get('hub', {}).get('mainBranch', 'main')
    if git(hub, 'branch', '--show-current', check=False) != main:
        return
    pats = [re.compile(p) for p in (st.get('refreshPaths') or default_patterns(cfg))]
    hits = [p for p in touched(hub, merge) if any(r.search(p) for r in pats)]
    if not hits and not force:
        return
    repo = os.path.normpath(os.path.join(hub, st['repo']))
    sha = git(hub, 'rev-parse', '--short', 'HEAD')
    log = f'auto: hub {main} {sha}'
    now = dt.datetime.now()
    print(f'--- {now:%Y-%m-%d %H:%M:%S} {log} ({", ".join(hits) or "forced"})', flush=True)
    if st.get('publish'):
        cmd = st['publish'].format(log=log, hub=hub.replace('\\', '/'), scripts=HERE.replace('\\', '/'),
                                   date=f'{now:%Y-%m-%d}')
        r = subprocess.run(shlex.split(cmd, posix=True), cwd=repo)
        print(f'publish exit {r.returncode}', flush=True)
        return
    patcher = os.path.join(HERE, 'status_patch.py') if st.get('patcher', 'skill') == 'skill' \
        else os.path.join(hub, st['patcher'])
    r = subprocess.run([sys.executable, '-I', patcher, '--hub', hub, f'{now:%Y-%m-%d}', log])
    if r.returncode:
        print(f'patch exit {r.returncode}; nothing committed', flush=True)
        return
    queue = os.path.join(hub, cfg.get('paths', {}).get('queue') or '.claude/queue.md')
    paths = [st.get('file', 'status.json')]
    if os.path.exists(queue):
        shutil.copyfile(queue, os.path.join(repo, 'queue.md'))
        paths.append('queue.md')
    git(repo, 'add', '--', *paths)
    if git(repo, 'diff', '--cached', '--name-only', '--', *paths, check=False):
        git(repo, 'commit', '-q', '-m', f'status: {log}', '--', *paths)
        print('committed in the status repo (not pushed)', flush=True)


def main():
    a = sys.argv[1:]
    if not a or a[0] not in ('install', 'run') or '--hub' not in a:
        sys.exit(__doc__)
    hub = os.path.abspath(a[a.index('--hub') + 1])
    if a[0] == 'install':
        install(hub)
    else:
        run(hub, '--merge' in a, '--force' in a)


if __name__ == '__main__':
    main()
