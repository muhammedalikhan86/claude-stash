"""Early merge check of every worker branch against main (plugin-orchestrator-hub). Changes no checkout.

usage:
    python -I merge_probe.py --hub <hub checkout> [--strict] [<worker short name> ...]

For each worker that has its own checkout (not inHubCheckout), it fetches the worker's branch tip into
the hub repo as refs/probe/<short> (no FETCH_HEAD, no working tree touched) and reports:

  ahead      commits on the branch not on main
  behind     commits on main not on the branch
  CONFLICT   files `git merge-tree` says would conflict if merged now
  DIRTY OVERLAP  files the merge would write (the merged tree against the hub checkout's HEAD) that are
             uncommitted in the hub checkout: another session's work the merge would overwrite. Do not
             merge: ask that session to commit or park first
  DOCS MOVED main changed files under this worker's roots since the branch last took main: another
             worker that shares those roots (e.g. two checkouts of one component) has merged. The worker
             should merge main in at its next safe point, before its gates
  sharing    other workers whose roots overlap this one's (they write the same docs)

Roots overlap when one is the same as, or a folder above, the other. hub.json
components[].sharesDocsWith (names) adds pairs the roots do not show.

Exit 0 without --strict; read the report. With --strict, exit 1 when any probed worker shows CONFLICT
or DIRTY OVERLAP: the hub runs `--strict <worker>` right before every merge and merges only on exit 0
(it never resolves or aborts a merge in the hub checkout). It also runs it on each heartbeat, on an
Integration announcement, and right after a merge (Merging step 9).
"""
import json
import os
import subprocess
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass


def git(cwd, *a):
    r = subprocess.run(['git', '-C', cwd, *a], capture_output=True, text=True, encoding='utf-8', errors='replace')
    return r.returncode, r.stdout.strip()


def dirty_paths(cwd):
    # Not stripped: the leading space of " M <path>" is part of the format.
    out = subprocess.run(['git', '-C', cwd, 'status', '--porcelain', '--untracked-files=all'],
                         capture_output=True, text=True, encoding='utf-8', errors='replace').stdout
    return {l[3:].split(' -> ')[-1].strip('"') for l in out.splitlines() if len(l) > 3}


def norm(p):
    return p.replace('\\', '/').strip('/')


def overlaps(a, b):
    a, b = norm(a), norm(b)
    return a == b or a.startswith(b + '/') or b.startswith(a + '/')


def main():
    a = sys.argv[1:]
    if '--hub' not in a:
        sys.exit(__doc__)
    i = a.index('--hub')
    hub = os.path.abspath(a[i + 1])
    strict = '--strict' in a
    want = set(x for x in a[:i] + a[i + 2:] if x != '--strict')
    dirty = dirty_paths(hub)
    bad = 0
    cfg = json.load(open(os.path.join(hub, '.claude', 'hub.json'), encoding='utf-8'))
    main_ref = cfg.get('hub', {}).get('mainBranch', 'main')
    comps = cfg['components']
    share = {}
    for c in comps:
        s = set(c.get('sharesDocsWith', []))
        for d in comps:
            if d is not c and any(overlaps(x, y) for x in c.get('roots', []) for y in d.get('roots', [])):
                s.add(d['name'])
        share[c['name']] = s
    for c in comps:
        short = c.get('short', c['name'])
        if c.get('inHubCheckout') or (want and short not in want and c['name'] not in want):
            continue
        co = os.path.normpath(os.path.join(hub, c['checkout']))
        if not os.path.isdir(co):
            print(f'{short}: checkout {co} not found')
            continue
        ref = f'refs/probe/{short}'
        rc, out = git(hub, 'fetch', '-q', '--no-write-fetch-head', co, f'+{c["branch"]}:{ref}')
        if rc:
            print(f'{short}: fetch failed: {out}')
            continue
        _, ahead = git(hub, 'rev-list', '--count', f'{main_ref}..{ref}')
        _, behind = git(hub, 'rev-list', '--count', f'{ref}..{main_ref}')
        rc, out = git(hub, 'merge-tree', '--write-tree', '--name-only', '--no-messages', main_ref, ref)
        conflicts = [l for l in out.splitlines()[1:] if l.strip()] if rc == 1 else []
        tree = out.splitlines()[0].strip() if out else ''
        writes = set(conflicts)
        if tree:
            _, changed = git(hub, 'diff', '--name-only', 'HEAD', tree)
            writes |= {l for l in changed.splitlines() if l}
        overlap = sorted(writes & dirty)
        _, base = git(hub, 'merge-base', main_ref, ref)
        moved = []
        if base:
            _, changed = git(hub, 'diff', '--name-only', base, main_ref, '--', *c.get('roots', []))
            moved = [l for l in changed.splitlines() if l]
        line = f'{short}: ahead {ahead}, behind {behind}'
        line += f'; CONFLICT in {len(conflicts)}: ' + ', '.join(conflicts[:10]) if conflicts else '; merges clean'
        print(line)
        if overlap:
            print(f'  DIRTY OVERLAP: {len(overlap)} file(s) the merge would write are uncommitted in the hub checkout '
                  f'({", ".join(overlap[:8])}{" ..." if len(overlap) > 8 else ""}): do not merge; ask their session '
                  'to commit or park them')
        elif dirty:
            print(f'  hub tree: {len(dirty)} uncommitted file(s), none the merge would write')
        bad += bool(conflicts or overlap)
        if moved:
            print(f'  DOCS MOVED: main changed {len(moved)} file(s) under its roots since it last took main '
                  f'({", ".join(moved[:6])}{" ..." if len(moved) > 6 else ""}): merge main in at the next safe '
                  'point, before its gates')
        if share[c['name']]:
            print(f'  sharing roots with: {", ".join(sorted(share[c["name"]]))}')
    if strict and bad:
        print(f'NOT SAFE TO MERGE: {bad} worker(s) with CONFLICT or DIRTY OVERLAP')
        sys.exit(1)


if __name__ == '__main__':
    main()
