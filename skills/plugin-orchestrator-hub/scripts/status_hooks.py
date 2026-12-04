"""Keep the status site fresh from git hooks in the hub checkout (plugin-orchestrator-hub).

usage:
    python -I status_hooks.py install  --hub <hub checkout>            write .git/hooks/post-commit and post-merge
    python -I status_hooks.py precheck --hub <hub checkout> [--merge]  what the hooks run first, in the foreground
    python -I status_hooks.py run      --hub <hub checkout> [--merge]  what the hooks then run, in the background
    python -I status_hooks.py run      --hub <hub checkout> --force    rebuild now, whatever the last commit touched
    python -I status_hooks.py alert                                    the hub session's PostToolUse hook (below)

install writes two small shell hooks. An existing hook that this script did not write is kept as
<name>.local and still runs first. Each hook:
  1. runs `precheck` in the foreground: the queue gate (queue_check.py --no-precheck, unless hub.json
     `status.queueGate` is false), then, when hub.json `status.precheck` is set, that command in the status
     repo; any finding or failure is printed to the committer's terminal as "STATUS NOT PUBLISHED: ...";
  2. runs `run` in the background, so the commit returns at once. `run` writes its own log,
     <hub>/.git/status-autopublish.log; a crash of the script itself lands in status-autopublish.err.

Both do nothing unless the hub checkout is on hub.json `hub.mainBranch` and the commit (post-merge: the
whole merge, ORIG_HEAD..HEAD) touched a path matching one of `status.refreshPaths` (regular expressions on
repo paths; default: the queue file and every PMBook).

run:
  - takes a lock (.git/status-autopublish.lock), so two commits never publish at once; a second waits;
  - waits, up to 15 minutes, until no file matching the queue file or `status.waitForClean` (regular
    expressions) has uncommitted changes in the hub checkout, then builds from the newest commit, so a
    commit made while the queue is mid-edit publishes once the queue is committed, instead of failing;
  - skips the build when the newest commit was already published by an earlier run (unless --force);
  - refuses to build while queue_check.py has findings (the queue gate, unless `status.queueGate` is
    false): the queue page and the counts are generated from the queue file and the PMBooks only, so a
    stale queue is never published; the findings go into the failure marker;
  - `status.publish` set: runs that command in the status repo. Placeholders: {log} the log line,
    {hub} the hub checkout, {scripts} this folder, {date} today. Example:
        python -I scripts/publish-status.py "{log}" --hub "{hub}" --patcher-dir "{scripts}"
  - not set: status_patch.py --hub, then copies the queue file over <status repo>/queue.md, then commits
    status.file and queue.md in the status repo, by path;
  - on any failure writes .git/status-autopublish.failed (when, which commit, the last lines of output);
    on success deletes it.

alert (a PostToolUse hook on Bash in the hub session, from SKILL.md's frontmatter): when the current
folder's git checkout has .git/status-autopublish.failed, it injects the failure into the hub's context,
on every Bash call, until a publish succeeds. Otherwise it prints nothing.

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
import time

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
MARK = '# plugin-orchestrator-hub status hook'
FAILED = 'status-autopublish.failed'
WAIT_SECONDS, POLL_SECONDS = 15 * 60, 10
HOOK = '''#!/bin/sh
{mark} (written by status_hooks.py install; re-run install to change it)
[ -x "$(dirname "$0")/{name}.local" ] && "$(dirname "$0")/{name}.local" "$@"
HUB="$(git rev-parse --show-toplevel)"
S="${{CLAUDE_CONFIG_DIR:-$HOME/.claude}}/skills/plugin-orchestrator-hub/scripts"
[ -f "$S/status_hooks.py" ] || S="{scripts}"
python -I "$S/status_hooks.py" precheck --hub "$HUB" {flag}
( python -I "$S/status_hooks.py" run --hub "$HUB" {flag} >> "$HUB/.git/status-autopublish.err" 2>&1 ) &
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


def git_dir(hub):
    d = git(hub, 'rev-parse', '--git-dir')
    return d if os.path.isabs(d) else os.path.join(hub, d)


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
    if merge:
        out = git(hub, 'diff', '--name-only', 'ORIG_HEAD', 'HEAD', check=False)
    else:
        out = git(hub, 'diff-tree', '--root', '--no-commit-id', '--name-only', '-r', '-m', 'HEAD', check=False)
    return [l for l in out.splitlines() if l]


def queue_path(cfg):
    return cfg.get('paths', {}).get('queue') or '.claude/queue.md'


def default_patterns(cfg):
    pats = ['^' + re.escape(queue_path(cfg)) + '$']
    for c in cfg.get('components', []):
        for p in c.get('statusPmbooks') or [c.get('pmbook')]:
            if p:
                pats.append('^' + re.escape(p) + '$')
    return pats


def should_run(hub, cfg, merge, force):
    """The paths that call for a refresh ([] = none), or None when this checkout is not on main."""
    st = cfg.get('status', {})
    if not st.get('repo'):
        return None
    if git(hub, 'branch', '--show-current', check=False) != cfg.get('hub', {}).get('mainBranch', 'main'):
        return None
    pats = [re.compile(p) for p in (st.get('refreshPaths') or default_patterns(cfg))]
    hits = [p for p in touched(hub, merge) if any(r.search(p) for r in pats)]
    return hits or (['forced'] if force else [])


def fill(cmd, log, hub, now):
    return shlex.split(cmd.format(log=log, hub=hub.replace('\\', '/'), scripts=HERE.replace('\\', '/'),
                                  date=f'{now:%Y-%m-%d}'), posix=True)


def queue_gate(hub, cfg):
    """(ok, findings text). The queue file must pass queue_check.py before anything is published."""
    if cfg.get('status', {}).get('queueGate', True) is False:
        return True, ''
    r = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'queue_check.py'), '--hub', hub, '--no-precheck'],
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    lines = [l for l in (r.stdout + r.stderr).splitlines() if not l.startswith(('BUILT', 'note:'))]
    return r.returncode == 0, '\n'.join(lines)


def precheck(hub, merge):
    cfg = load(hub)
    if not should_run(hub, cfg, merge, False):
        return
    ok, found = queue_gate(hub, cfg)
    if not ok:
        tail = '\n'.join(found.strip().splitlines()[-15:])
        print('STATUS NOT PUBLISHED: the queue has findings; reconcile it (SKILL.md, Queue file step 3), '
              f'then commit it again:\n{tail}', file=sys.stderr)
    st = cfg['status']
    if not st.get('precheck'):
        return
    repo = os.path.normpath(os.path.join(hub, st['repo']))
    try:
        r = subprocess.run(fill(st['precheck'], 'precheck', hub, dt.datetime.now()), cwd=repo,
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
    except subprocess.TimeoutExpired:
        print('STATUS PRECHECK: timed out after 120 s; the background publish still runs', file=sys.stderr)
        return
    if r.returncode:
        tail = '\n'.join((r.stdout + r.stderr).strip().splitlines()[-8:])
        print(f'STATUS NOT PUBLISHED (precheck failed; fix it and commit again):\n{tail}', file=sys.stderr)


def dirty_blockers(hub, cfg):
    pats = [re.compile('^' + re.escape(queue_path(cfg)) + '$')] + \
           [re.compile(p) for p in cfg.get('status', {}).get('waitForClean', [])]
    # Not git(): its strip() would eat the leading space of " M <path>" and shift every path by one.
    out = subprocess.run(['git', '-C', hub, 'status', '--porcelain', '--untracked-files=no'],
                         capture_output=True, text=True, encoding='utf-8').stdout
    paths = [l[3:].split(' -> ')[-1].strip('"') for l in out.splitlines() if len(l) > 3]
    return [p for p in paths if any(r.search(p) for r in pats)]


class Lock:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        end = time.time() + WAIT_SECONDS
        while True:
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self.fd, str(os.getpid()).encode())
                return self
            except FileExistsError:
                # A lock older than the wait is left over from a run that died: take it over.
                if time.time() - os.path.getmtime(self.path) > WAIT_SECONDS or time.time() > end:
                    os.remove(self.path)
                    continue
                time.sleep(POLL_SECONDS)

    def __exit__(self, *exc):
        os.close(self.fd)
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass


def build(hub, cfg, log, now):
    """(exit code, output) of one publish."""
    st = cfg['status']
    repo = os.path.normpath(os.path.join(hub, st['repo']))
    run_ = lambda cmd, cwd=None: subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                                                encoding='utf-8', errors='replace')
    if st.get('publish'):
        r = run_(fill(st['publish'], log, hub, now), repo)
        return r.returncode, r.stdout + r.stderr
    patcher = os.path.join(HERE, 'status_patch.py') if st.get('patcher', 'skill') == 'skill' \
        else os.path.join(hub, st['patcher'])
    r = run_([sys.executable, '-I', patcher, '--hub', hub, f'{now:%Y-%m-%d}', log])
    out = r.stdout + r.stderr
    if r.returncode:
        return r.returncode, out
    queue = os.path.join(hub, queue_path(cfg))
    paths = [st.get('file', 'status.json')]
    if os.path.exists(queue):
        shutil.copyfile(queue, os.path.join(repo, 'queue.md'))
        paths.append('queue.md')
    git(repo, 'add', '--', *paths)
    if git(repo, 'diff', '--cached', '--name-only', '--', *paths, check=False):
        c = run_(['git', '-C', repo, 'commit', '-q', '-m', f'status: {log}', '--', *paths])
        out += c.stdout + c.stderr
        if c.returncode:
            return c.returncode, out
        out += 'committed in the status repo (not pushed)\n'
    return 0, out


def run(hub, merge, force):
    cfg = load(hub)
    hits = should_run(hub, cfg, merge, force)
    if not hits:
        return
    gd = git_dir(hub)
    marker = os.path.join(gd, FAILED)
    last = os.path.join(gd, 'status-autopublish.last')

    def say(text):
        # One open-append-close per line, so two runs never garble the log (a shared shell redirect did).
        with open(os.path.join(gd, 'status-autopublish.log'), 'a', encoding='utf-8') as f:
            f.write(text.rstrip() + '\n')

    head = git(hub, 'rev-parse', '--short', 'HEAD')
    say(f'{dt.datetime.now():%H:%M:%S} hook for {head} (pid {os.getpid()}): {", ".join(hits)}')
    with Lock(os.path.join(gd, 'status-autopublish.lock')):
        end = time.time() + WAIT_SECONDS
        blockers = dirty_blockers(hub, cfg)
        if blockers:
            say(f'  waiting for {", ".join(blockers)} to be committed')
        while blockers and time.time() < end:
            time.sleep(POLL_SECONDS)
            blockers = dirty_blockers(hub, cfg)
        now = dt.datetime.now()
        sha = git(hub, 'rev-parse', '--short', 'HEAD')
        if not force and not blockers and os.path.exists(last) and open(last).read().strip() == sha:
            say(f'  {sha} already published by an earlier run; nothing to do')
            return
        log = f'auto: hub {cfg["hub"].get("mainBranch", "main")} {sha}'
        say(f'--- {now:%Y-%m-%d %H:%M:%S} {log} ({", ".join(hits)})')
        ok, found = (True, '') if blockers else queue_gate(hub, cfg)
        if blockers:
            code, out = 1, f'gave up after {WAIT_SECONDS // 60} minutes: {", ".join(blockers)} still uncommitted\n'
        elif not ok:
            code, out = 1, ('not published: the queue has findings (queue_check.py); reconcile the queue file and '
                            f'commit it again:\n{found}\n')
        else:
            code, out = build(hub, cfg, log, now)
        say(out)
        say(f'publish exit {code}')
        if not code:
            with open(last, 'w') as f:
                f.write(sha)
        if code:
            tail = '\n'.join(out.strip().splitlines()[-12:])
            with open(marker, 'w', encoding='utf-8') as f:
                f.write(f'{now:%Y-%m-%d %H:%M} {log}: exit {code}\n{tail}\n')
        elif os.path.exists(marker):
            os.remove(marker)


def alert():
    d = os.getcwd()
    while True:
        if os.path.isdir(os.path.join(d, '.git')):
            break
        up = os.path.dirname(d)
        if up == d:
            return
        d = up
    marker = os.path.join(d, '.git', FAILED)
    if not os.path.exists(marker):
        return
    with open(marker, encoding='utf-8', errors='replace') as f:
        body = f.read()[:3000]
    text = ('STATUS PAGE NOT PUBLISHED. The last status publish failed; the page and the queue page are stale '
            'until it is fixed. Fix the cause, commit, or run `status_hooks.py run --hub <hub> --force`, '
            'then tell the user only if you cannot fix it. Failure:\n' + body)
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': text}}))


def main():
    a = sys.argv[1:]
    if a[:1] == ['alert']:
        try:
            alert()
        except Exception:  # a hook must never break the session
            pass
        return
    if not a or a[0] not in ('install', 'precheck', 'run') or '--hub' not in a:
        sys.exit(__doc__)
    hub = os.path.abspath(a[a.index('--hub') + 1])
    if a[0] == 'install':
        install(hub)
    elif a[0] == 'precheck':
        precheck(hub, '--merge' in a)
    else:
        run(hub, '--merge' in a, '--force' in a)


if __name__ == '__main__':
    main()
