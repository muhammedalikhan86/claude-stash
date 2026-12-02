"""Wait for the user's push of main, re-check the release preconditions, then run the release (plugin-orchestrator-hub).

usage:
    python -I release_when_pushed.py --hub <hub checkout> --parts <a,b> [--env UAT] [--expect <sha>]
                                     [--every 60] [--timeout 180] [--dry-run]

The hub starts this with run_in_background after it has given the user the push command, so the user
can walk away. Every --every seconds (default 60) it fetches origin/main and checks:

  1. the checkout is on main;
  2. nothing tracked is uncommitted;
  3. main is not behind origin/main (behind or diverged ends the wait: someone else pushed);
  4. main equals origin/main (still ahead = the push has not happened yet, keep waiting);
  5. --expect, when given, is in origin/main (the commit the user was asked to push).

When 1-5 hold, it runs hub.json `release.precheck` (if set; exit 0 = go, e.g. "no stack is running"),
then `release.command` with {parts} and {env} filled in, from the hub checkout, its output in a log file
in the hub's git folder. It never pushes, pulls, switches or resets anything.

hub.json `release` (`references/config.md`): {"command": "...{parts}...{env}...",
"precheck": "...", "environments": ["UAT"]}. --env defaults to the first environment listed; an
environment not listed is refused (production stays the user's unless hub.json delegation says so).

Ends with one line the hub copies into its report: "RELEASE DONE: ..." (exit 0), or
"RELEASE NOT RUN: <why>" / "RELEASE FAILED: <why>, log <path>" (exit 1). --timeout is in minutes
(default 180). --dry-run checks once, prints the command, and runs nothing.
"""
import datetime as dt
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import status_hooks as sh  # noqa: E402


def arg(a, flag, default=None):
    return a[a.index(flag) + 1] if flag in a else default


def say(line):
    print(line, flush=True)


def stop(prefix, why):
    say(f'{prefix}: {why}')
    sys.exit(1)


def git(repo, *a):
    return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, encoding='utf-8')


def ready(hub, expect):
    """(True, head) when the release may run; (False, why) to keep waiting; raises SystemExit to end."""
    if git(hub, 'fetch', '-q', 'origin', 'main').returncode:
        return False, 'could not reach origin'
    branch = git(hub, 'rev-parse', '--abbrev-ref', 'HEAD').stdout.strip()
    if branch != 'main':
        stop('RELEASE NOT RUN', f'the hub checkout is on {branch!r}, not main')
    dirty = git(hub, 'status', '--porcelain', '--untracked-files=no').stdout.strip()
    if dirty:
        return False, f'uncommitted tracked changes ({len(dirty.splitlines())} files)'
    behind = int(git(hub, 'rev-list', '--count', 'HEAD..origin/main').stdout.strip() or 0)
    ahead = int(git(hub, 'rev-list', '--count', 'origin/main..HEAD').stdout.strip() or 0)
    if behind:
        stop('RELEASE NOT RUN', f'main is {behind} commit(s) behind origin/main'
             + (f' and {ahead} ahead' if ahead else '') + '; someone else pushed, check before releasing')
    if ahead:
        return False, f'waiting for the push ({ahead} commit(s) not on origin)'
    if expect and git(hub, 'merge-base', '--is-ancestor', expect, 'origin/main').returncode:
        return False, f'{expect} is not on origin/main yet'
    return True, git(hub, 'rev-parse', '--short', 'HEAD').stdout.strip()


def main():
    a = sys.argv[1:]
    hub, parts = arg(a, '--hub'), arg(a, '--parts')
    if not hub or not parts:
        sys.exit(__doc__)
    hub = os.path.abspath(hub)
    rel = sh.load(hub).get('release') or {}
    if not rel.get('command'):
        stop('RELEASE NOT RUN', 'hub.json has no release.command')
    envs = rel.get('environments') or ['UAT']
    env = arg(a, '--env', envs[0])
    if env not in envs:
        stop('RELEASE NOT RUN', f'{env} is not in hub.json release.environments {envs}')
    expect = arg(a, '--expect')
    every = max(15, int(arg(a, '--every', '60')))
    deadline = time.time() + 60 * int(arg(a, '--timeout', '180'))
    cmd = rel['command'].format(parts=parts, env=env)
    dry = '--dry-run' in a

    last = None
    while True:
        ok, info = ready(hub, expect)
        if ok:
            break
        if info != last:
            say(f'{dt.datetime.now():%H:%M} {info}')
            last = info
        if dry:
            say(f'dry run: would wait, then run: {cmd}')
            return
        if time.time() > deadline:
            stop('RELEASE NOT RUN', f'timed out; last check: {info}')
        time.sleep(every)
    head = info
    say(f'{dt.datetime.now():%H:%M} main = origin/main at {head}; preconditions hold')

    if rel.get('precheck'):
        p = subprocess.run(rel['precheck'], shell=True, cwd=hub, capture_output=True, text=True,
                           encoding='utf-8', errors='replace')
        if p.returncode:
            stop('RELEASE NOT RUN', f'precheck failed ({p.returncode}): '
                 f'{(p.stdout + p.stderr).strip()[-300:]}')
    if dry:
        say(f'dry run: would run now: {cmd}')
        return

    log = os.path.join(sh.git_dir(hub), f'release-{dt.datetime.now():%Y%m%d-%H%M}.log')
    say(f'{dt.datetime.now():%H:%M} running: {cmd} (log {log})')
    with open(log, 'w', encoding='utf-8') as f:
        r = subprocess.run(cmd, shell=True, cwd=hub, stdout=f, stderr=subprocess.STDOUT)
    with open(log, encoding='utf-8', errors='replace') as f:
        tail = f.read().strip().splitlines()[-15:]
    say('\n'.join(tail))
    if r.returncode:
        stop('RELEASE FAILED', f'exit {r.returncode} from {head}, log {log}')
    say(f'RELEASE DONE: {env} {parts} from {head} at {dt.datetime.now():%H:%M}, log {log}')


if __name__ == '__main__':
    main()
