"""Check every row of the hub's queue file against the PMBooks (plugin-orchestrator-hub). Writes nothing.

usage:
    python -I queue_check.py --hub <hub checkout> [--queue <file>]

The queue file holds only current and future work; the PMBook is the only source of an item's state and
size. This reads every PMBook of every component (hub.json components[].statusPmbooks, else pmbook, plus
closed tranches under archive/*/) twice: on hub.mainBranch in the hub checkout, and on each worker
checkout's HEAD (its branch may be ahead of main). Then for every queue row with an item ID:

  STALE    the item is Done/Fixed/Closed or Withdrawn/Folded/... on main: the row must go
  BUILT    done on a worker branch, not merged yet: the row may stay only as "waiting merge"
  MISSING  the ID is in no PMBook: fix the ID, or raise the item in its PMBook first
  SIZE     the row's Size differs from the PMBook's
And for every open, sized-or-not PMBook item that no queue row names:
  UNQUEUED the item is open in a PMBook but not in the queue: add it (Grp X if not grouped yet), or close
           or withdraw it in its PMBook. The queue is the whole of what comes next.

Then, when hub.json `status.precheck` is set, it runs that command in the status repo (the publish's own
checks, e.g. a builder's dry run) and reports PRECHECK when it fails. The precheck must read the working
files as they are, uncommitted edits included, since it runs before the commit.

Exit 0 when nothing but BUILT is found, else 1. The queue's ID column is found by its header (`ID`);
rows whose ID cell has no letter or digit (`-`, blank) are skipped.
"""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pmbook_points as pp  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass


def items(root, rev, pmbooks):
    """id -> (state, size, file) for every item row; state is done, excluded or open."""
    out = {}
    for p in pmbooks:
        for f in pp.archive_paths(root, rev, p) + [p]:
            text = pp.git_show(root, rev, f)
            if text is None:
                continue
            for section, header, cells in pp.rows(text):
                row = dict(zip(header, cells))
                rid = pp.clean(row.get('id', ''))
                if not re.search(r'[A-Za-z0-9]', rid):
                    continue
                if 'status' in header:
                    st = pp.clean(row.get('status', '')).lower()
                elif section.lower().startswith('spike log'):
                    rec = pp.clean(row.get('recommendation', '')).lower()
                    st = 'open' if rec in ('', '-', '—') or rec.startswith('in progress') else 'done'
                else:
                    continue
                state = 'done' if pp.DONE.match(st) else 'excluded' if pp.EXCLUDED.match(st) else 'open'
                # A later file (the live PMBook after its archives) wins for the same ID.
                out[rid] = (state, pp.size_of(row.get('size', '')), f)
    return out


def queue_rows(text):
    """(section, id, size cell) for each queue table row that has an item ID."""
    section, header = '', None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith('#'):
            section, header = s.lstrip('#').strip(), None
            continue
        if not s.startswith('|'):
            header = None
            continue
        cells = [c.strip() for c in s.strip('|').split('|')]
        if set(s.replace('|', '').strip()) <= set('-: '):
            continue
        if header is None:
            header = [pp.clean(c).lower() for c in cells]
            continue
        if 'id' not in header:
            continue
        row = dict(zip(header, cells))
        rid = pp.clean(row.get('id', ''))
        if re.search(r'[A-Za-z0-9]', rid):
            yield section, rid, row.get('size', '')


def main():
    a = sys.argv[1:]
    if '--hub' not in a:
        sys.exit(__doc__)
    hub = os.path.abspath(a[a.index('--hub') + 1])
    cfg = json.load(open(os.path.join(hub, '.claude', 'hub.json'), encoding='utf-8'))
    qpath = a[a.index('--queue') + 1] if '--queue' in a else \
        os.path.join(hub, cfg.get('paths', {}).get('queue') or '.claude/queue.md')
    main_rev = cfg.get('hub', {}).get('mainBranch', 'main')
    excl = set(cfg.get('status', {}).get('excludeComponents', []))

    on_main, on_branch = {}, {}
    for c in cfg['components']:
        if c['name'] in excl:
            continue
        books = c.get('statusPmbooks') or [c['pmbook']]
        on_main.update(items(hub, main_rev, books))
        co = os.path.normpath(os.path.join(hub, c.get('checkout', '.')))
        if os.path.isdir(co):
            for rid, v in items(co, 'HEAD', books).items():
                if v[0] != 'open' or rid not in on_branch:
                    on_branch[rid] = v

    with open(qpath, encoding='utf-8') as f:
        rows = list(queue_rows(f.read()))
    named = {rid for _, rid, _ in rows}
    problems = built = 0
    for section, rid, size_cell in rows:
        m, b = on_main.get(rid), on_branch.get(rid)
        if m is None and b is None:
            print(f'MISSING   {rid} ({section}): in no PMBook'); problems += 1
            continue
        if m and m[0] != 'open':
            print(f'STALE     {rid} ({section}): {m[0]} on {main_rev} ({m[2]}); remove the row'); problems += 1
            continue
        if b and b[0] != 'open':
            print(f'BUILT     {rid} ({section}): {b[0]} on its branch, not merged; "waiting merge" at most'); built += 1
        src = m or b
        qs = pp.size_of(size_cell)
        if src[1] is not None and qs is not None and qs != src[1]:
            print(f'SIZE      {rid} ({section}): queue {qs:g}, PMBook {src[1]:g}'); problems += 1
    for rid, (state, size, f) in sorted(on_main.items()):
        b = on_branch.get(rid)
        if state == 'open' and rid not in named and not (b and b[0] != 'open'):
            print(f'UNQUEUED  {rid} ({f}): open in its PMBook, no queue row'); problems += 1
    print(f'{len(rows)} queue rows checked; {problems} to fix, {built} built and waiting merge')
    pre = cfg.get('status', {}).get('precheck')
    if pre and cfg['status'].get('repo'):
        # The publish's own checks (owner names, page wording for every queued ID, ...), on the working
        # files as they are now, so a publish failure is caught before the commit, not after.
        import shlex
        here = os.path.dirname(os.path.abspath(__file__))
        cmd = shlex.split(pre.format(log='precheck', hub=hub.replace('\\', '/'), scripts=here.replace('\\', '/'),
                                     date=''), posix=True)
        r = subprocess.run(cmd, cwd=os.path.normpath(os.path.join(hub, cfg['status']['repo'])),
                           capture_output=True, text=True, encoding='utf-8', errors='replace')
        if r.returncode:
            print('PRECHECK  the status publish would fail:')
            print('\n'.join('          ' + l for l in (r.stdout + r.stderr).strip().splitlines()[-12:]))
            problems += 1
        else:
            print('precheck passed (status.precheck)')
    sys.exit(1 if problems else 0)


if __name__ == '__main__':
    main()
