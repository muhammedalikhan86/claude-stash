"""Push the status repo only when hub.json's push schedule allows it (plugin-orchestrator-hub).

usage:
    python -I status_push.py --hub <hub checkout> [--asked] [--dry-run]

--asked   the user just said to push (counts only when the schedule has onRequest: true).
--dry-run say what would happen, push nothing.

hub.json `push.statusRepo` is a schedule:
    {"afterHours": "18:00-08:00", "weekends": true, "onRequest": true, "hourly": false}
  afterHours  push when the local time is inside this window (it may wrap past midnight). Empty: never.
  weekends    Saturday and Sunday count as after hours all day.
  onRequest   push when the user asks (--asked).
  hourly      push on every hourly timer pass, any time of day.
Older values still read: false → never; true → hourly and onRequest; "after-hours" → 18:00-08:00,
weekends and onRequest.

It pushes the status repo's current branch to its upstream, only when it is ahead, and never anything
else. It never asks the user: when the schedule says no, it prints "held" and the reason.
"""
import datetime as dt
import json
import os
import subprocess
import sys


def schedule(v):
    if v is True:
        return {'afterHours': '', 'weekends': False, 'onRequest': True, 'hourly': True}
    if v == 'after-hours':
        return {'afterHours': '18:00-08:00', 'weekends': True, 'onRequest': True, 'hourly': False}
    if isinstance(v, dict):
        return {'afterHours': v.get('afterHours', ''), 'weekends': v.get('weekends', False),
                'onRequest': v.get('onRequest', True), 'hourly': v.get('hourly', False)}
    return {'afterHours': '', 'weekends': False, 'onRequest': False, 'hourly': False}


def after_hours(win, weekends, now):
    if weekends and now.weekday() >= 5:
        return True
    if not win:
        return False
    a, b = (dt.time.fromisoformat(x.strip()) for x in win.split('-'))
    t = now.time()
    return (a <= t < b) if a < b else (t >= a or t < b)


def main():
    a = sys.argv[1:]
    if '--hub' not in a:
        sys.exit(__doc__)
    hub = os.path.abspath(a[a.index('--hub') + 1])
    with open(os.path.join(hub, '.claude', 'hub.json'), encoding='utf-8') as f:
        cfg = json.load(f)
    repo = cfg.get('status', {}).get('repo')
    if not repo:
        sys.exit('no status.repo in hub.json')
    repo = os.path.normpath(os.path.join(hub, repo))
    s = schedule(cfg.get('push', {}).get('statusRepo', False))
    now = dt.datetime.now()
    why = ('asked' if '--asked' in a and s['onRequest'] else
           'after hours' if after_hours(s['afterHours'], s['weekends'], now) else
           'hourly' if s['hourly'] and '--asked' not in a else '')
    if not why:
        print(f'held: {now:%a %H:%M} is inside working hours and the schedule does not allow a push now')
        return
    subprocess.run(['git', '-C', repo, 'fetch', '-q'], capture_output=True)
    ahead = subprocess.run(['git', '-C', repo, 'rev-list', '--count', '@{u}..HEAD'],
                           capture_output=True, text=True).stdout.strip()
    if ahead in ('', '0'):
        print('nothing to push')
        return
    if '--dry-run' in a:
        print(f'would push {ahead} commit(s) ({why})')
        return
    r = subprocess.run(['git', '-C', repo, 'push', '-q'], capture_output=True, text=True)
    print(f'pushed {ahead} commit(s) ({why})' if r.returncode == 0 else f'push failed: {r.stderr.strip()}')
    sys.exit(r.returncode)


if __name__ == '__main__':
    main()
