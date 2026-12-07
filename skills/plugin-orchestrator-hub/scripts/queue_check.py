"""Reconcile check: every line of the hub's queue file against live state (plugin-orchestrator-hub).
Writes nothing.

usage:
    python -I queue_check.py --hub <hub checkout> [--queue <file>] [--no-precheck] [--json <out file>]

--json writes every finding as JSON too ({"findings": [{kind, where, msg, id?, line?, ...}], "built": n}),
for queue_update.py, which fixes the mechanical ones itself.

The queue file is derived from live state; this lists every line whose claim live state does not prove.
Live state is: every PMBook of every component (hub.json components[].statusPmbooks, else pmbook, plus
closed tranches under archive/*/), read on hub.mainBranch in the hub checkout and on each worker checkout's
HEAD; each worker checkout's commits and uncommitted files; the merge commits on main; and the release log
(hub.json paths.releases, default docs/releases.md: the highest "## UAT <n>" heading is the last release).

Item rows (any table with an ID column):
  STALE       the item is Done/Fixed/Closed or Withdrawn/Folded/... on main: the row must go
  BUILT       done on a worker branch, not merged yet: the row may stay only as "waiting merge"
  MISSING     the ID is in no PMBook in any checkout (main, each checkout's HEAD and branch tip, and its
              uncommitted files; every component's PMBooks are read in every checkout, since rows are
              raised at build and often in another component's checkout). A row whose Status says
              "PMBook row with the code" is listed as RAISED AT BUILD instead, not a finding
  SIZE        the row's Size differs from the PMBook's
  UNQUEUED    open in a PMBook, but no queue row names it: add it, or close or withdraw it in its PMBook
Status claims (worker sections):
  STALE STATE        Building/Ready/Built on an item already on main; or Building while the worker's
                     checkout has no unmerged commit and no uncommitted file under its roots
  MERGED BUT LISTED  a "Merged" status, or "Ready <sha>" where the sha is already on main
  READY SHA MISSING  "Ready <sha>" where the sha is not in the worker's checkout
  PARK UNPROVEN      a "Parked" status of an in-hub worker (or one naming a .patch) whose patch file is not
                     found at the path given (give the full path)
Release plan and waits:
  STALE WAIT    "after/follows UAT <n>" anywhere in the file, where UAT n is already released
  RELEASE TAG   a worker row whose Item does not start with "UAT <n>:", "Wishlist:" or "Later:", or is
                tagged for a UAT already released
  PLAN MISMATCH a row tagged "UAT <n>:" whose ID is not in the UAT <n> block; an ID under "On main" that is
                not on main; a planned or still-to-merge ID with no queue row
  PLAN STALE    a released UAT block that is more than its one-line pointer; an ID under "Still to merge"
                or planned that is already on main
Shape:
  SECTION       a "## " section outside Hub, Release plan, Designer rows, Go-live and one per worker; or no
                "## Release plan"
  OLD UPDATED   the "Updated:" line is older than the queue file's last commit, or missing

"On main" for an ID = Done or withdrawn in its PMBook on main, or named in a merge commit on main.
A worker section is matched to its component by the heading before " (": the component's name, short
name or statusName, case and dashes ignored.

Then, unless --no-precheck, when hub.json `status.precheck` is set it runs that command in the status repo
(the publish's own checks) and reports PRECHECK when it fails.

Exit 0 when nothing but BUILT is found, else 1. Rows whose ID cell has no known item ID are checked for
everything but the PMBook findings.
"""
import datetime as dt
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

FIXED_SECTIONS = ('hub', 'release plan', 'designer rows', 'go-live')
ID_RE = re.compile(r'(?<![A-Za-z0-9-])([A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*)-(\d+)\b')
WAIT_RE = re.compile(r'\b(?:after|follows?|following)\s+(?:the\s+)?UAT\s+(\d+)\b', re.I)
TAG_RE = re.compile(r'^\s*(?:(UAT)\s+(\d+)|(Wishlist)|(Later))\s*:', re.I)
BLOCK_RE = re.compile(r'^\s*\*\*\s*(?:UAT\s+(\d+)|(Wishlist))\b[^*]*\*\*(.*)$', re.I)
NUM_RE = re.compile(r'^\s*\d+\.\s+(.*)$')
AT_BUILD_RE = re.compile(r'pmbook row\b[^|]*\bwith (?:the|its) code', re.I)
UPDATED_RE = re.compile(r'^Updated:\s*(\d{4}-\d{2}-\d{2})[ T](\d{1,2}:\d{2})', re.M)


def git(cwd, *a):
    r = subprocess.run(['git', '-C', cwd, *a], capture_output=True, text=True, encoding='utf-8', errors='replace')
    return r.returncode, r.stdout


def items(root, rev, pmbooks):
    """id -> (state, size, file) for every item row; state is done, excluded or open."""
    """rev None = the working files, uncommitted edits included (archives are read at HEAD)."""
    out = {}
    for p in pmbooks:
        for f in pp.archive_paths(root, rev or 'HEAD', p) + [p]:
            if rev is None and f == p:
                fp = os.path.join(root, *p.split('/'))
                text = open(fp, encoding='utf-8', errors='replace').read() if os.path.isfile(fp) else None
            else:
                text = pp.git_show(root, rev or 'HEAD', f)
            if text is None:
                continue
            for section, header, cells in pp.rows(text):
                row = dict(zip(header, cells))
                rid = pp.clean(row.get('id', ''))
                if not re.search(r'[A-Za-z0-9]', rid):
                    continue
                if 'status' in header:
                    state = pp.state_of(row.get('status', ''))
                elif section.lower().startswith('spike log'):
                    rec = pp.clean(row.get('recommendation', '')).lower()
                    state = 'open' if rec in ('', '-', '—') or rec.startswith('in progress') else 'done'
                else:
                    continue
                # A later file (the live PMBook after its archives) wins for the same ID.
                out[rid] = (state, pp.size_of(row.get('size', '')), f)
    return out


def ids_in(text, known):
    """Known item IDs named in text, in order. A bare "F-194" after "ADVISOR-DASHBOARD-F-193" in the same
    text takes that prefix."""
    out, prefix = [], None
    for m in ID_RE.finditer(text or ''):
        head, num = m.group(1), m.group(2)
        if re.fullmatch(r'[A-Z]', head):
            if not prefix:
                continue
            cand = f'{prefix}-{head}-{num}'
        else:
            cand = f'{head}-{num}'
            parts = head.rsplit('-', 1)
            if len(parts) == 2 and re.fullmatch(r'[A-Z]', parts[1]):
                prefix = parts[0]
        if cand in known and cand not in out:
            out.append(cand)
    return out


RANGE_RE = re.compile(r'\b([A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*)-(\d+)\s+(?:to|-|–)\s+(?:\1-)?(\d+)(?:\s*\((odd|even)\))?')


def ids_of_cell(text, known):
    """ids_in plus ranges in an ID cell: "OFA-B-469 to OFA-B-505 (odd)" names every known ID between."""
    out = ids_in(text, known)
    for m in RANGE_RE.finditer(text or ''):
        head, lo, hi, par = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4)
        for n in range(lo, hi + 1):
            if par and n % 2 != (1 if par == 'odd' else 0):
                continue
            for cand in (f'{head}-{n}', f'{head}-{n:03d}'):
                if cand in known and cand not in out:
                    out.append(cand)
    return out


def parse(text):
    """sections [(line no, title)], rows [dict(section, line, cells by header)], plan blocks, updated."""
    sections, rows, blocks = [], [], []
    section, header, block = '', None, None
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if s.startswith('## '):
            section, header, block = s[3:].strip(), None, None
            sections.append((n, section))
            continue
        if s.startswith('#'):
            header = None
            continue
        if section.lower().startswith('release plan'):
            m = BLOCK_RE.match(s)
            if m:
                block = {'uat': int(m.group(1)) if m.group(1) else None, 'wishlist': bool(m.group(2)),
                         'line': n, 'head': m.group(3), 'items': []}
                blocks.append(block)
                continue
            m = NUM_RE.match(s)
            if m and block is not None:
                body = m.group(1)
                low = body.lower()
                kind = 'main' if low.startswith('on main') else 'still' if low.startswith('still to merge') \
                    else 'planned'
                block['items'].append((n, kind, body))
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
        row = dict(zip(header, cells))
        row['_section'], row['_line'] = section, n
        rows.append(row)
    return sections, rows, blocks


def status_cell(row):
    for k, v in row.items():
        if not k.startswith('_') and k.startswith('status'):
            return v
    return ''


def norm(x):
    return re.sub(r'[\s_-]+', ' ', (x or '').lower()).strip()


def component_of(section, comps):
    base = norm(section.split('(')[0])
    for c in comps:
        if base in {norm(c['name']), norm(c.get('short')), norm(c.get('statusName'))} - {''}:
            return c
    return None


def released_uat(hub, cfg):
    path = os.path.join(hub, cfg.get('paths', {}).get('releases') or 'docs/releases.md')
    if not os.path.isfile(path):
        return None, path
    with open(path, encoding='utf-8') as f:
        ns = [int(m.group(1)) for m in re.finditer(r'^##\s+UAT\s+(\d+)\b', f.read(), re.M)]
    return (max(ns) if ns else None), path


def porcelain(cwd, roots=None):
    # Not stripped: the leading space of " M <path>" is part of the format.
    out = subprocess.run(['git', '-C', cwd, 'status', '--porcelain', '--untracked-files=all', '--', *(roots or [])],
                         capture_output=True, text=True, encoding='utf-8', errors='replace').stdout
    return [l[3:].split(' -> ')[-1].strip('"') for l in out.splitlines() if len(l) > 3]


def live_state(hub, cfg):
    """(on_main, on_branch, all_books): id -> (state, size, file) on hub.mainBranch, and on every checkout's
    HEAD, branch tip and uncommitted PMBook files."""
    main_rev = cfg.get('hub', {}).get('mainBranch', 'main')
    excl = set(cfg.get('status', {}).get('excludeComponents', []))
    comps = cfg['components']
    on_main, on_branch = {}, {}
    all_books = []
    for c in comps:
        if c['name'] in excl:
            continue
        books = c.get('statusPmbooks') or [c['pmbook']]
        all_books += [b for b in books if b not in all_books]
        on_main.update(items(hub, main_rev, books))
    # Rows are raised at build, often for another component's PMBook and often before the commit: read
    # every PMBook in every checkout, at its HEAD, its branch tip and its working files.
    seen_co = set()
    _, main_tip = git(hub, 'rev-parse', main_rev)
    for c in comps:
        co = os.path.normpath(os.path.join(hub, c.get('checkout', '.')))
        if co in seen_co or not os.path.isdir(co):
            continue
        seen_co.add(co)
        done_shas = {main_tip.strip()}  # main is read above; each commit once
        for rev in ('HEAD', c.get('branch')):
            rc, sha = git(co, 'rev-parse', '-q', '--verify', f'{rev}^{{commit}}') if rev else (1, '')
            if rc or sha.strip() in done_shas:
                continue
            done_shas.add(sha.strip())
            for rid, v in items(co, sha.strip(), all_books).items():
                if v[0] != 'open' or rid not in on_branch:
                    on_branch[rid] = v
        dirty = [b for b in all_books if b in set(porcelain(co, all_books))]  # uncommitted PMBook edits only
        for rid, v in (items(co, None, dirty) if dirty else {}).items():
            if v[0] != 'open' or rid not in on_branch:
                on_branch[rid] = v
    return on_main, on_branch, all_books


def main():
    a = sys.argv[1:]
    if '--hub' not in a:
        sys.exit(__doc__)
    hub = os.path.abspath(a[a.index('--hub') + 1])
    cfg = json.load(open(os.path.join(hub, '.claude', 'hub.json'), encoding='utf-8'))
    qrel = cfg.get('paths', {}).get('queue') or '.claude/queue.md'
    qpath = a[a.index('--queue') + 1] if '--queue' in a else os.path.join(hub, qrel)
    main_rev = cfg.get('hub', {}).get('mainBranch', 'main')
    excl = set(cfg.get('status', {}).get('excludeComponents', []))
    comps = cfg['components']

    on_main, on_branch, all_books = live_state(hub, cfg)
    known = set(on_main) | set(on_branch)
    _, merges = git(hub, 'log', '--merges', '--format=%B', '-n', '5000', main_rev)
    merged_ids = set(ids_in(merges, known))
    _, main_sha = git(hub, 'rev-parse', main_rev)
    main_sha = main_sha.strip()

    def is_on_main(rid):
        m = on_main.get(rid)
        return bool(m and m[0] != 'open') or rid in merged_ids

    with open(qpath, encoding='utf-8') as f:
        text = f.read()
    sections, rows, blocks = parse(text)
    released, rel_path = released_uat(hub, cfg)
    problems = built = 0
    found = []

    def find(kind, where, msg, **extra):
        nonlocal problems
        print(f'{kind:<18} {where}: {msg}')
        problems += 1
        found.append({'kind': kind, 'where': where, 'msg': msg, **extra})

    # --- item rows against the PMBooks (as before)
    named = set()
    for row in rows:
        if 'id' not in row:
            continue
        rid = pp.clean(row.get('id', ''))
        if not re.search(r'[A-Za-z0-9]', rid) or rid.startswith('('):
            continue
        named.add(rid)
        named.update(ids_of_cell(rid, known))
        sec = row['_section']
        m, b = on_main.get(rid), on_branch.get(rid)
        if m is None and b is None:
            if ids_in(rid, known):
                continue
            if AT_BUILD_RE.search(status_cell(row)):
                print(f'{"RAISED AT BUILD":<18} {rid} ({sec}): no PMBook row yet; the row says it lands with the code')
            else:
                find('MISSING', f'{rid} ({sec})', 'in no PMBook in any checkout (committed or not); raise its row, '
                                                 'or say "PMBook row with the code" in its Status when it is raised at build')
            continue
        if m and m[0] != 'open':
            find('STALE', f'{rid} ({sec})', f'{m[0]} on {main_rev} ({m[2]}); remove the row', id=rid, line=row['_line'],
                 state=m[0])
            continue
        if b and b[0] != 'open':
            print(f'{"BUILT":<18} {rid} ({sec}): {b[0]} on its branch, not merged; "waiting merge" at most')
            built += 1
        src = m or b
        qs = pp.size_of(row.get('size', ''))
        if src[1] is not None and qs is not None and qs != src[1]:
            find('SIZE', f'{rid} ({sec})', f'queue {qs:g}, PMBook {src[1]:g}', id=rid, line=row['_line'], size=src[1])
    # A row deleted from a PMBook in the hub checkout, not yet committed (a leftovers.md row closed in the
    # same commit as its queue row), is not unqueued.
    hub_dirty = [b for b in all_books if b in set(porcelain(hub, all_books))]
    hub_work = items(hub, None, hub_dirty) if hub_dirty else {}
    for rid, (state, size, f) in sorted(on_main.items()):
        b = on_branch.get(rid)
        if f in hub_dirty and rid not in hub_work:
            continue
        if state == 'open' and rid not in named and not (b and b[0] != 'open'):
            find('UNQUEUED', f'{rid} ({f})', 'open in its PMBook, no queue row', id=rid, size=size, pmbook=f)

    # --- shape
    titles = [t for _, t in sections]
    if not any(t.lower().startswith('release plan') for t in titles):
        find('SECTION', qrel, 'no "## Release plan" section')
    for n, t in sections:
        if not (t.lower().startswith(FIXED_SECTIONS) or component_of(t, comps)):
            find('SECTION', f'line {n}', f'"## {t}" is not an allowed section (Hub, Release plan, Designer rows, '
                                         'Go-live, one per worker): move its lines into one of them or delete them')
    m = UPDATED_RE.search(text)
    rc, last = git(hub, 'log', '-1', '--format=%cI', '--', qrel)
    if not m:
        find('OLD UPDATED', qrel, 'no "Updated: YYYY-MM-DD HH:MM" line')
    elif not rc and last.strip():
        stamp = dt.datetime.fromisoformat(f'{m.group(1)}T{int(m.group(2).split(":")[0]):02d}:{m.group(2).split(":")[1]}')
        commit = dt.datetime.fromisoformat(last.strip()).replace(tzinfo=None, second=0, microsecond=0)
        if stamp < commit:
            find('OLD UPDATED', qrel, f'Updated: {stamp:%Y-%m-%d %H:%M} is older than its last commit '
                                      f'({commit:%Y-%m-%d %H:%M}); reconcile the file and stamp it')

    # --- waits on a released UAT, anywhere
    if released is not None:
        for n, line in enumerate(text.splitlines(), 1):
            for w in WAIT_RE.finditer(line):
                if int(w.group(1)) <= released:
                    find('STALE WAIT', f'line {n}', f'"{w.group(0)}": UAT {released} is released ({rel_path}); '
                                                    'move it forward or drop the wait', line=n, text=w.group(0))
    else:
        print(f'note: no "## UAT <n>" entry in {rel_path}; release checks skipped')

    # --- release plan blocks
    plan_ids = {}
    for bl in blocks:
        where = f'Release plan line {bl["line"]}'
        if bl['uat'] is not None and released is not None and bl['uat'] < released:
            find('PLAN STALE', where, f'UAT {bl["uat"]} is older than the last release (UAT {released}): delete it')
            continue
        if bl['uat'] is not None and released is not None and bl['uat'] == released:
            if bl['items']:
                find('PLAN STALE', where, f'UAT {released} is released: collapse it to its one-line pointer')
            continue
        for n, kind, body in bl['items']:
            for rid in ids_in(body, known):
                if bl['uat'] is not None:
                    plan_ids.setdefault(rid, set()).add(bl['uat'])
                if kind == 'main' and not is_on_main(rid):
                    find('PLAN MISMATCH', f'Release plan line {n}', f'{rid} is listed On main but is not on {main_rev}')
                elif kind != 'main' and is_on_main(rid):
                    find('PLAN STALE', f'Release plan line {n}', f'{rid} is on {main_rev}: move it to "On main"',
                         id=rid, line=n, onmain=True)
                elif kind != 'main' and rid not in named:
                    find('PLAN MISMATCH', f'Release plan line {n}', f'{rid} has no queue row and is not on {main_rev}')

    # --- worker rows: tags and status claims
    probe = {}
    for row in rows:
        c = component_of(row['_section'], comps)
        if not c:
            continue
        where = f'line {row["_line"]} ({row["_section"].split("(")[0].strip()})'
        ids = ids_of_cell(row.get('id', ''), known)
        is_range = bool(RANGE_RE.search(row.get('id', '')))
        item = row.get('item', '')
        status = status_cell(row)
        t = TAG_RE.match(pp.clean(item) or item)
        if not t:
            find('RELEASE TAG', where, 'Item must start with "UAT <n>:", "Wishlist:" or "Later:"')
        elif t.group(1):
            n_ = int(t.group(2))
            if released is not None and n_ <= released:
                find('RELEASE TAG', where, f'tagged UAT {n_}, already released: retag it or remove the row')
            else:
                for rid in ([] if is_range else ids):  # a range row's release block names the work, not each ID
                    if n_ not in plan_ids.get(rid, set()):
                        find('PLAN MISMATCH', where, f'{rid} is tagged UAT {n_} but is not in the UAT {n_} block')
        low = status.lower()
        co = os.path.normpath(os.path.join(hub, c.get('checkout', '.')))
        if re.match(r'\W*merged\b', low):
            find('MERGED BUT LISTED', where, 'a merged item leaves the worker table (list it On main in the Release plan)',
                 line=row['_line'], ids=ids)
        if ids and all(is_on_main(r) for r in ids) and re.search(r'\b(building|ready|built)\b', low):
            find('STALE STATE', where, f'{", ".join(ids)} is on {main_rev} but the row says '
                                       f'"{re.search(r"(?i)building|ready|built", status).group(0)}"',
                 line=row['_line'], ids=ids, onmain=True)
        for sha in re.findall(r'(?i)\bready\s+([0-9a-f]{7,40})\b', status):
            if git(co, 'cat-file', '-e', f'{sha}^{{commit}}')[0]:
                find('READY SHA MISSING', where, f'{sha} is not in {co}')
            elif not git(hub, 'cat-file', '-e', f'{sha}^{{commit}}')[0] and \
                    not git(hub, 'merge-base', '--is-ancestor', sha, main_rev)[0]:
                find('MERGED BUT LISTED', where, f'Ready {sha} is already on {main_rev}', line=row['_line'], ids=ids)
        if re.search(r'\bbuilding\b', low):
            if c['name'] not in probe:
                dirty = porcelain(co, c.get('roots') if c.get('inHubCheckout') else None)
                ahead = 1
                if not c.get('inHubCheckout') and main_sha and not git(co, 'cat-file', '-e', f'{main_sha}^{{commit}}')[0]:
                    _, cnt = git(co, 'rev-list', '--count', 'HEAD', '--not', main_sha)
                    ahead = int(cnt.strip() or 0)
                elif c.get('inHubCheckout'):
                    ahead = 0
                probe[c['name']] = (len(dirty), ahead)
            d, ah = probe[c['name']]
            if not d and not ah:
                find('STALE STATE', where, f'says Building, but {co} has no unmerged commit and no uncommitted file '
                                           'under its roots', line=row['_line'], building=True)
        pats = re.findall(r'[^\s,;()`"\']+\.patch\b', status)
        if re.search(r'\bparked\b', low) and (pats or c.get('inHubCheckout')) and \
                not re.search(r'\bparked\s+[0-9a-f]{7,40}\b', low):
            # An in-hub worker parks uncommitted work as a patch, so its row names the patch file. A worker
            # with its own checkout parks on its branch ("parked <hash>", or a hold) and needs no patch.
            if not any(os.path.isfile(p) or os.path.isfile(os.path.join(co, p)) for p in pats):
                find('PARK UNPROVEN', where, 'Parked, but no .patch file found at the path given: write its full path'
                     if pats else 'Parked, but no patch path given')

    print(f'{len(rows)} queue rows checked; {problems} to fix, {built} built and waiting merge')
    pre = cfg.get('status', {}).get('precheck')
    if pre and cfg['status'].get('repo') and '--no-precheck' not in a:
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
            found.append({'kind': 'PRECHECK', 'where': 'status.precheck', 'msg': (r.stdout + r.stderr).strip()[-2000:]})
        else:
            print('precheck passed (status.precheck)')
    if '--json' in a:
        with open(a[a.index('--json') + 1], 'w', encoding='utf-8') as f:
            json.dump({'findings': found, 'built': built, 'rows': len(rows)}, f)
    sys.exit(1 if problems else 0)


if __name__ == '__main__':
    main()
