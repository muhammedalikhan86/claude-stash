"""One queue update, start to finish (plugin-orchestrator-hub): apply the events, reconcile the whole file
against live state, check it, stamp it, commit it by path, and follow the status publish.

usage:
    python -I queue_update.py [--hub <hub checkout>] [--dry-run] [-m "<what moved>"] [--trailer "<line>"]...
                              [--ruling "<text>"]... [--ruled-by hub|<name>] [--take-queue-edits]
                              [--publish-wait <s>] [--lock-wait <s>] [--events <file.json>] "<event>" ...

Each "<event>" is one quoted argument: a verb, then bare words and key=value pairs (quote values with
spaces). A bare word that names a worker (name, short name or status name; also go-live, designer, hub)
is the worker; any other bare word is a comma list of item IDs. Several events may come in one call;
they apply in order, then one reconcile, one check and one commit cover them all. --events reads a JSON
list of the same strings.

Events (the hub says "queue: <event>"):
  go <worker> <ids> grp=<g> [tier=<t>] [release="UAT 21"] [item="<words>"] [size=<n>] [pointer="..."]
        the worker runs these now: rows written or moved into the worker's table, ">>", status
        "<short> / go given (hub dd-MM); tier: <t>", the pointer, and the IDs in their release's block.
        Alias: group. "ready <worker> <ids> grp=<g>" queues a group next ("ready" in the # column).
  stage <worker> <ids> stage=building|review|gate|integration|built [since=HH:MM] [tier=] [sha=] [note=]
        Aliases: building, review, gate, integration, built. "building" falls back to "go given" when
        queue_check finds nothing yet in the worker's checkout. built needs sha=.
  merged [<worker>] <ids> [sha=<hash>]
        rows leave the worker's table, the IDs go on their release's "On main" line, out of every
        "Still to merge"/planned line, and every "once X is on main"/"waits on X" clause goes.
  blocked <worker> reason=conflict|dirty [detail="<files>"]     the merge-blocked reason in the pointer.
  raise <worker> <id> item="<words>" [release=Later] [grp=X] [size=] [status=] [category=]
        [owner= phase= public="<status-page wording>"]   (owner/phase/public: a row in docs/leftovers.md too)
  split <id> into=<id1>,<id2> [item:<id1>="..."]   resize <id> [size=]   renumber <id> to=<new id>
  withdraw <ids> | close <ids>      (won't fix) rows and plan mentions go; a leftovers.md row goes too.
  move <ids> to=<worker>            rebalance between workers.
  retag <ids> release="UAT 21"|Later|Wishlist      moves the release tag and block, drops "after UAT n".
  hold <ids> reason="..."  |  unhold <ids> reason="..."
  design row=<O106> [item="..."] [for=<worker>] [state=open|done]   (done = the row leaves)
  hub add text="..." [under="On hold"]  |  hub done match="<text>"  |  hub edit match="<text>" text="..."
  owner <REL id> owner=<name>       the Owner cell of a docs/leftovers.md row.
  check                             no change: reconcile, check, restamp and commit only.
  Go-live rows take the same row events with the worker "go-live".

What it enforces, every call: the reconcile (queue_check.py's mechanical findings are fixed: STALE and
merged rows leave, sizes follow the PMBook, plan IDs on main move to On main, waits on a released UAT go,
Building with nothing built falls back to go given), no Done lines, the section order (Hub, Release plan,
Designer rows, Go-live, then the workers in hub.json order), every owner it writes in hub.json
status.planFile (default docs/hub/status-plan.json) backlog.owners, queue_check.py at 0 to fix before the
commit, the Updated: stamp from the clock just before the commit, commit by path only, one writer at a
time (.git/queue-update.lock), no commit while a merge is open, and after the commit the status publish's
result (a failure is shown and, when the queue is not the cause, re-run with status_hooks.py run --force).
It never stashes, resets, restores, checks out or pushes, and refuses a target file someone else has
left uncommitted.

Exit: 0 done; 1 findings left (nothing written); 2 bad event; 3 refused (merge open, wrong branch, dirty
file, lock held); 4 committed, but the status publish failed or is still pending.
"""
import datetime as dt
import difflib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pmbook_points as pp  # noqa: E402
import queue_check as qc  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass

ID_TOKEN = r'[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-\d+'
TAG_SUB = re.compile(r'^(\s*(?:\*\*)?\s*)(UAT\s+\d+|Wishlist|Later)\s*:\s*', re.I)
WAIT_CLAUSE = r'(?:\s*[;,]\s*|\s+)?\b(?:after|follows?|following)\s+(?:the\s+)?UAT\s+{n}\b(?:\s*\([^)]*\))?'
DONE_LINE = re.compile(r'^\s*(?:\d+\.|[-*])?\s*(?:\*\*)?\s*Done\b(?!\s+when)', re.I)
OWNER_PREFIX = re.compile(r'^\s*([A-Za-z][A-Za-z0-9 ,]*?)\s+/\s+')
LOCK_STALE = 600


class EventError(Exception):
    pass


class Refused(Exception):
    pass


def run(cmd, cwd=None, timeout=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace',
                       timeout=timeout)
    return r.returncode, r.stdout + r.stderr


def git(cwd, *a):
    return run(['git', '-C', cwd, *a])


def slurp(path):
    with open(path, encoding='utf-8', errors='replace') as f:
        return f.read()


spawn = subprocess.Popen  # the publish re-run (a seam for the tests)


def now():
    return dt.datetime.now()


def fmt_size(v):
    if v is None:
        return '??'
    return str(int(v)) if float(v).is_integer() else f'{v:g}'


def split_row(line):
    return [c.strip() for c in line.strip()[1:-1].split('|')] if line.strip().endswith('|') \
        else [c.strip() for c in line.strip()[1:].split('|')]


def join_row(cells):
    return '|' + '|'.join(f' {c} ' if c else ' ' for c in cells) + '|'


def is_sep(line):
    s = line.strip()
    return s.startswith('|') and set(s.replace('|', '').strip()) <= set('-: ') and '-' in s


def norm_release(v):
    if v is None:
        return None
    s = v.strip()
    m = re.fullmatch(r'(?i)(?:uat\s*)?(\d+)', s)
    if m:
        return f'UAT {int(m.group(1))}'
    if s.lower() in ('later', 'wishlist'):
        return s.capitalize()
    raise EventError(f'release "{v}": use "UAT <n>", Later or Wishlist')


def item_tag(item):
    m = qc.TAG_RE.match(pp.clean(item) or item or '')
    if not m:
        return None
    return f'UAT {int(m.group(2))}' if m.group(1) else ('Wishlist' if m.group(3) else 'Later')


def set_tag(item, tag):
    if TAG_SUB.match(item or ''):
        return TAG_SUB.sub(lambda m: f'{m.group(1)}{tag}: ', item, count=1)
    return f'{tag}: {item}'.strip()


def words_of(item, limit=70):
    t = TAG_SUB.sub('', pp.clean(item or ''), count=1)
    t = re.sub(r'^PERF:\s*', '', t)
    if len(t) <= limit:
        return t.rstrip('.')
    cut = t[:limit]
    for sep in (';', ':', ','):
        if sep in cut[20:]:
            return cut[:cut.rindex(sep)].rstrip()
    return cut[:cut.rfind(' ')].rstrip() if ' ' in cut else cut


def short_form(rid):
    """OFA-F-363 -> F-363 (ids_in reads a bare F-363 after a prefixed ID in the same text)."""
    parts = rid.split('-')
    return '-'.join(parts[-2:]) if len(parts) >= 3 and re.fullmatch(r'[A-Z]', parts[-2]) else None


def id_regex(rid):
    return re.compile(r'(?<![A-Za-z0-9-])' + re.escape(rid) + r'(?![0-9])')


def tidy(text):
    t = re.sub(r'\(\s*[,;]?\s*\)', '', text)
    t = re.sub(r'([,;:])\s*[,;]+', r'\1', t)
    t = re.sub(r'\(\s*[,;]\s*', '(', t)
    t = re.sub(r'[,;]\s*\(', ' (', t)
    t = re.sub(r'\s*[,;]\s*\)', ')', t)
    t = re.sub(r'\s+([,;.)])', r'\1', t)
    t = re.sub(r'[,;]\s*\.', '.', t)
    t = re.sub(r'(?<=\S)  +', ' ', t)
    t = re.sub(r':\s*[,;]\s*', ': ', t)
    return t.rstrip()


def cut_id(text, rid):
    """Remove one ID and its words (up to the next comma, semicolon, sentence end, next ID or bracket)."""
    for pat in [id_regex(rid)] + ([re.compile(r'(?<![A-Za-z0-9-])' + re.escape(short_form(rid)) + r'(?![0-9])')]
                                  if short_form(rid) else []):
        m = pat.search(text)
        if not m:
            continue
        rest = text[m.end():]
        stop = re.search(r'[,;]|\.(?:\s|$)|[()]|(?<![A-Za-z0-9-])' + ID_TOKEN + r'|(?<![A-Za-z0-9-])[A-Z]-\d+', rest)
        end = m.end() + (stop.start() if stop else len(rest))
        if stop and stop.group(0) in ',;':
            end += 1
        start = m.start()
        before = text[:start]
        mb = re.search(r'(?:\band\s+|\s*[,;]\s*and\s+)$', before)
        if mb and not (stop and stop.group(0) in ',;'):
            start = mb.start()
        return tidy(text[:start] + ' ' + text[end:].lstrip()), True
    return text, False


def clear_waits(text, rid):
    pats = [re.escape(rid)] + ([re.escape(short_form(rid))] if short_form(rid) else [])
    out = text
    for p in pats:
        idp = r'(?<![A-Za-z0-9-])' + p + r'(?![0-9])'
        out = re.sub(r'\s*[;,]?\s*\b(?:once|after|until|when)\s+' + idp +
                     r'(?:\s+(?:is\s+on\s+main|is\s+merged|merges|merged|lands|is\s+in))?', '', out, flags=re.I)
        out = re.sub(r'\s*[;,]?\s*\b(?:waits?|waiting)\s+(?:on|for)\s+' + idp, '', out, flags=re.I)
        out = re.sub(r'\s*[;,]?\s*\bdepends\s+on\s+' + idp, '', out, flags=re.I)
    return tidy(out) if out != text else text


# ---------------------------------------------------------------------------------------------------------
# The document


class Table:
    def __init__(self, head, header, rows, sub):
        self.head, self.header, self.rows, self.sub = head, header, rows, sub

    @property
    def backlog(self):
        return bool(self.sub and 'backlog' in self.sub.lower())

    def col(self, *names):
        for n in names:
            for i, h in enumerate(self.header):
                if h == n or (n == 'status' and h.startswith('status')):
                    return i
        return None

    @property
    def end(self):
        return (self.rows[-1] if self.rows else self.head + 1) + 1


class Doc:
    def __init__(self, text, cfg):
        self.lines = text.split('\n')
        self.cfg = cfg
        self.comps = cfg['components']

    @property
    def text(self):
        return '\n'.join(self.lines)

    # --- sections
    def sections(self):
        heads = [i for i, l in enumerate(self.lines) if l.startswith('## ')]
        return [(h, (heads[k + 1] if k + 1 < len(heads) else len(self.lines)), self.lines[h][3:].strip())
                for k, h in enumerate(heads)]

    def key_of(self, title):
        low = title.lower()
        for f in qc.FIXED_SECTIONS:
            if low.startswith(f):
                return f
        c = qc.component_of(title, self.comps)
        return c['name'] if c else None

    def section(self, key):
        for s in self.sections():
            if self.key_of(s[2]) == key:
                return s
        return None

    def tables(self, start, end):
        out, sub, i = [], None, start + 1
        while i < end:
            line = self.lines[i]
            if line.startswith('### '):
                sub = line[4:].strip()
            if line.strip().startswith('|') and i + 1 < end and is_sep(self.lines[i + 1]):
                header = [pp.clean(c).lower() for c in split_row(line)]
                j, rows = i + 2, []
                while j < end and self.lines[j].strip().startswith('|'):
                    rows.append(j)
                    j += 1
                out.append(Table(i, header, rows, sub))
                i = j
                continue
            i += 1
        return out

    def section_tables(self, key):
        s = self.section(key)
        return self.tables(s[0], s[1]) if s else []

    def main_table(self, key):
        ts = [t for t in self.section_tables(key) if t.col('id') is not None]
        mains = [t for t in ts if not t.backlog]
        return mains[0] if mains else (ts[0] if ts else None)

    def backlog_table(self, key):
        for t in self.section_tables(key):
            if t.backlog and t.col('id') is not None:
                return t
        return None

    def row_sections(self):
        return [s for s in self.sections() if self.key_of(s[2]) not in ('hub', 'release plan', 'designer rows')]

    def find(self, rid):
        """[(section key, table, line)] of every row whose ID cell is rid."""
        out = []
        for s in self.row_sections():
            for t in self.tables(s[0], s[1]):
                ic = t.col('id')
                if ic is None:
                    continue
                for r in t.rows:
                    cells = split_row(self.lines[r])
                    if ic < len(cells) and pp.clean(cells[ic]) == rid:
                        out.append((self.key_of(s[2]), t, r))
        return out

    def get(self, t, r):
        cells = split_row(self.lines[r])
        cells += [''] * (len(t.header) - len(cells))
        return {h: cells[i] for i, h in enumerate(t.header)}, cells

    def put(self, t, r, row):
        cells = [row.get(h, '') for h in t.header]
        self.lines[r] = join_row(cells)

    def status_key(self, t):
        i = t.col('status')
        return t.header[i] if i is not None else None

    def remove(self, r):
        del self.lines[r]

    def insert_row(self, t, row, after=None):
        cells = [row.get(h, '') for h in t.header]
        at = (after + 1) if after is not None else t.end
        self.lines.insert(at, join_row(cells))
        return at

    # --- pointer
    def pointer(self, key):
        s = self.section(key)
        title = self.lines[s[0]][3:]
        i = title.find('(pointer:')
        return (title[:i].rstrip(), title[i + 9:].rstrip()[:-1].strip()) if i >= 0 else (title.rstrip(), None)

    def set_pointer(self, key, text):
        s = self.section(key)
        if not s:
            return
        base, _ = self.pointer(key)
        self.lines[s[0]] = f'## {base} (pointer: {text})'

    # --- release plan
    def blocks(self):
        s = self.section('release plan')
        if not s:
            return []
        out, cur = [], None
        for i in range(s[0] + 1, s[1]):
            st = self.lines[i].strip()
            m = qc.BLOCK_RE.match(st)
            if m:
                cur = {'uat': int(m.group(1)) if m.group(1) else None, 'wishlist': bool(m.group(2)), 'head': i,
                       'items': []}
                out.append(cur)
                continue
            m = qc.NUM_RE.match(st)
            if m and cur is not None:
                low = m.group(1).lower()
                kind = 'main' if low.startswith('on main') else 'still' if low.startswith('still to merge') \
                    else 'planned'
                cur['items'].append((i, kind))
        return out

    def block(self, tag):
        for b in self.blocks():
            if (tag == 'Wishlist' and b['wishlist']) or (b['uat'] is not None and tag == f'UAT {b["uat"]}'):
                return b
        return None

    def ensure_block(self, tag):
        b = self.block(tag)
        if b:
            return b
        s = self.section('release plan')
        if not s:
            raise EventError('the queue has no "## Release plan" section')
        n = int(tag.split()[1]) if tag.startswith('UAT') else None
        at = s[1]
        for bb in self.blocks():
            if bb['wishlist'] or (n is not None and bb['uat'] is not None and bb['uat'] > n):
                at = bb['head']
                break
        while at > s[0] + 1 and not self.lines[at - 1].strip():
            at -= 1
        self.lines[at:at] = ['', f'**{tag}**']
        return self.block(tag)

    def in_block(self, b, rid):
        rx = id_regex(rid)
        return any(rx.search(self.lines[i]) for i, _ in b['items'])

    def add_on_main(self, tag, text):
        b = self.ensure_block(tag)
        for i, kind in b['items']:
            if kind == 'main':
                line = self.lines[i].rstrip()
                if line.endswith('.'):
                    line = line[:-1]
                self.lines[i] = f'{line}; {text}.'
                return
        self.lines.insert(b['head'] + 1, f'0. On main: {text}.')

    def add_planned(self, tag, text):
        b = self.ensure_block(tag)
        nums = [int(re.match(r'\s*(\d+)', self.lines[i]).group(1)) for i, _ in b['items']]
        at = (b['items'][-1][0] if b['items'] else b['head']) + 1
        self.lines.insert(at, f'{(max(nums) + 1) if nums else 1}. {text}')

    def cut_from_plan(self, rid, kinds=('still', 'planned'), tags=None):
        """Remove rid from plan lines of these kinds; a line left with no words goes."""
        hit = False
        for b in reversed(self.blocks()):
            tag = 'Wishlist' if b['wishlist'] else (f'UAT {b["uat"]}' if b['uat'] is not None else None)
            if tags is not None and tag not in tags:
                continue
            for i, kind in reversed(b['items']):
                if kind not in kinds:
                    continue
                new, cut = cut_id(self.lines[i], rid)
                while cut:
                    hit = True
                    nxt, cut = cut_id(new, rid)
                    new = nxt if cut else new
                if new != self.lines[i]:
                    body = re.sub(r'^\s*\d+\.\s*(?:still to merge\s*:?\s*)?', '', new, flags=re.I)
                    if not re.search(r'[A-Za-z0-9]{3,}', re.sub(r'\([^)]*hub[^)]*\)', '', body)) or \
                            re.fullmatch(r'[^:]*:\s*\.?', body.strip()):
                        del self.lines[i]
                    else:
                        self.lines[i] = new
        return hit

    # --- hub section
    def hub_region(self, under=None):
        s = self.section('hub')
        if not s:
            raise EventError('the queue has no "## Hub" section')
        start, end = s[0] + 1, s[1]
        subs = [i for i in range(start, end) if self.lines[i].startswith('### ')]
        if under:
            for k, i in enumerate(subs):
                if self.lines[i][4:].strip().lower().startswith(under.lower()):
                    return i + 1, (subs[k + 1] if k + 1 < len(subs) else end)
            raise EventError(f'no "### {under}" in ## Hub')
        return start, (subs[0] if subs else end)

    # --- shape
    def order_sections(self):
        secs = self.sections()
        if not secs:
            return
        names = [c['name'] for c in self.comps]

        def rank(key):
            fixed = {'hub': 0, 'release plan': 1, 'designer rows': 2, 'go-live': 3}
            if key in fixed:
                return fixed[key]
            if key in names:
                i = names.index(key)
                base = re.sub(r'-\d+$', '', key)
                if base != key and base in names:  # ps2 next to ps
                    return 10 + names.index(base) + 0.5
                return 10 + i
            return 100
        pre = self.lines[:secs[0][0]]
        blocks = []
        for k, (h, e, title) in enumerate(secs):
            body = self.lines[h:e]
            while body and not body[-1].strip():
                body.pop()
            blocks.append((rank(self.key_of(title)), k, body))
        ordered = sorted(blocks, key=lambda b: (b[0], b[1]))
        if [b[1] for b in ordered] == list(range(len(blocks))):
            return
        out = list(pre)
        for _, _, body in ordered:
            out += body + ['']
        self.lines = out

    def drop_done_lines(self):
        out, gone = [], []
        for l in self.lines:
            if not l.strip().startswith('|') and DONE_LINE.match(l):
                gone.append(l)
                continue
            out.append(l)
        self.lines = out
        return gone

    def stamp(self, when):
        st = f'Updated: {when:%Y-%m-%d %H:%M}'
        for i, l in enumerate(self.lines):
            if re.match(r'^Updated:', l):
                self.lines[i] = st
                return
        first = next((i for i, l in enumerate(self.lines) if l.startswith('# ')), -1)
        self.lines.insert(first + 1, st)


# ---------------------------------------------------------------------------------------------------------
# Events


class Ctx:
    def __init__(self, hub, cfg, doc, extra):
        self.hub, self.cfg, self.doc, self.extra = hub, cfg, doc, extra
        self.when = now()
        self.dm = f'{self.when:%d-%m}'
        self.touched = set()      # IDs whose rows this call wrote
        self.pointers = set()     # sections whose pointer is recomputed
        self.fixed_pointer = {}   # section -> pointer given by the event
        self.notes = []
        self.summary = []
        self.live = None
        self.released, _ = qc.released_uat(hub, cfg)
        self.leftovers_changed = False
        self.plan_changed = False

    def comp(self, key):
        for c in self.cfg['components']:
            if c['name'] == key:
                return c
        return None

    def short(self, key):
        c = self.comp(key)
        return (c.get('short') or c['name']) if c else None

    def prefix(self, key, text):
        s = self.short(key)
        return f'{s} / {text}' if s else text

    def next_uat(self):
        return f'UAT {(self.released or 0) + 1}'

    def live_items(self):
        if self.live is None:
            on_main, on_branch, _ = qc.live_state(self.hub, self.cfg)
            self.live = (on_main, on_branch)
        return self.live

    def pm(self, rid):
        on_main, on_branch = self.live_items()
        return on_main.get(rid) or on_branch.get(rid)


def resolve_worker(tok, cfg):
    t = qc.norm(tok)
    if t in ('go live', 'golive'):
        return 'go-live'
    if t in ('designer', 'designer rows', 'design'):
        return 'designer rows'
    if t == 'hub':
        return 'hub'
    for c in cfg['components']:
        if t in {qc.norm(c['name']), qc.norm(c.get('short')), qc.norm(c.get('statusName'))} - {''}:
            return c['name']
    return None


class Event:
    def __init__(self, text, cfg):
        self.text = text
        toks = shlex.split(text, posix=True)
        if not toks:
            raise EventError('empty event')
        self.verb = toks[0].lower().rstrip(':')
        if self.verb == 'queue' and len(toks) > 1:
            toks = toks[1:]
            self.verb = toks[0].lower().rstrip(':')
        self.kv, self.ids, self.worker, self.words = {}, [], None, []
        for t in toks[1:]:
            m = re.match(r'^([A-Za-z][\w-]*)(:[^=]+)?=(.*)$', t, re.S)
            if m:
                self.kv[m.group(1).lower() + (m.group(2) or '')] = m.group(3)
                continue
            w = resolve_worker(t, cfg) if self.worker is None else None
            if w and not re.fullmatch(ID_TOKEN, t):
                self.worker = w
            else:
                self.words.append(t)
                self.ids += [x.strip() for x in t.split(',') if x.strip()]
        for k in ('id', 'ids'):
            if k in self.kv:
                self.ids += [x.strip() for x in self.kv.pop(k).split(',') if x.strip()]
        if 'worker' in self.kv:
            self.worker = resolve_worker(self.kv.pop('worker'), cfg)
            if not self.worker:
                raise EventError(f'{text}: unknown worker')

    def need_ids(self):
        if not self.ids:
            raise EventError(f'"{self.text}": which item IDs?')
        return self.ids

    def need_worker(self):
        if not self.worker:
            raise EventError(f'"{self.text}": which worker?')
        return self.worker


def ensure_section(ctx, key, title=None):
    d = ctx.doc
    if d.section(key):
        return
    c = ctx.comp(key)
    if key == 'designer rows':
        new = ['## Designer rows (out with the designer)', '']
    elif key == 'go-live':
        new = ['## Go-live', '', '| # | Grp | ID | Item | Size | Status |', '|---|---|---|---|---|---|', '']
    elif c:
        header = None
        for k in [x['name'] for x in ctx.cfg['components']]:
            t = d.main_table(k)
            if t:
                header = d.lines[t.head]
                break
        header = header or '| # | Grp | ID | Item | Size | Status / depends on |'
        name = title or c['name'].replace('-', ' ').title()
        new = [f'## {name} (pointer: idle)', '', header,
               '|' + '|'.join('---' for _ in split_row(header)) + '|', '']
    else:
        raise EventError(f'no section for {key}')
    if d.lines and d.lines[-1].strip():
        d.lines.append('')
    d.lines += new
    d.order_sections()


def take_row(ctx, rid):
    """Remove rid's row wherever it is; (section key, row dict) or (None, None)."""
    d = ctx.doc
    hits = d.find(rid)
    if not hits:
        return None, None
    key, t, r = hits[0]
    row, _ = d.get(t, r)
    sk = d.status_key(t)
    if sk and sk != 'status':
        row['status'] = row.pop(sk)
    d.remove(r)
    ctx.pointers.add(key)
    return key, row


def place_row(ctx, key, row, backlog=False, after_running=False):
    d = ctx.doc
    ensure_section(ctx, key)
    t = (d.backlog_table(key) if backlog else None) or d.main_table(key)
    if t is None:
        raise EventError(f'section {key} has no item table')
    sk = d.status_key(t)
    if sk and 'status' in row and sk != 'status':
        row[sk] = row.pop('status')
    if 'category' in t.header and not row.get('category'):
        row['category'] = 'Functional'
    after = None
    if after_running:
        run_rows = [r for r in t.rows if d.get(t, r)[0].get('#', '').strip() == '>>']
        after = run_rows[-1] if run_rows else t.head + 1
    d.insert_row(t, row, after)
    ctx.pointers.add(key)


def update_row(ctx, rid, fn):
    d = ctx.doc
    hits = d.find(rid)
    if not hits:
        raise EventError(f'{rid}: no queue row')
    for key, t, r in hits:
        row, _ = d.get(t, r)
        sk = d.status_key(t)
        row['status'] = row.get(sk, '') if sk else ''
        fn(row, key)
        if sk:
            row[sk] = row.pop('status')
        d.put(t, r, row)
        ctx.pointers.add(key)
        ctx.touched.add(rid)
    return hits


def tier_of(status):
    m = re.search(r'tier:\s*([\w-]+)', status or '')
    return m.group(1) if m else None


def stage_word(status):
    s = OWNER_PREFIX.sub('', pp.clean(status or ''), count=1)
    s = re.split(r';|:\s', s)[0].strip()
    return s if len(s) <= 60 else s[:s.rfind(' ', 0, 60)].rstrip()


def auto_pointer(ctx, key):
    d = ctx.doc
    t = d.main_table(key)
    if t is None:
        return 'idle'
    rows = [d.get(t, r)[0] for r in t.rows]
    sk = d.status_key(t)
    running = [r for r in rows if r.get('#', '').strip() == '>>']
    ready = [r for r in rows if r.get('#', '').strip().lower() == 'ready']
    held = [r for r in rows if r.get('#', '').strip().lower() == 'held']

    def grp(rs):
        gs = []
        for r in rs:
            g = r.get('grp', '').strip()
            if g and g not in gs:
                gs.append(g)
        return gs
    if running:
        gs = grp(running)
        ids = ', '.join(pp.clean(r.get('id', '')) for r in running)
        st = stage_word(running[0].get(sk, '')) if sk else ''
        out = f'group {"/".join(gs)}: {ids} {st}'.strip() if gs else f'{ids} {st}'.strip()
    elif ready:
        gs = grp(ready)
        out = f'ready: group {"/".join(gs)} ({", ".join(pp.clean(r.get("id", "")) for r in ready)})'
    elif held:
        out = 'held: ' + ', '.join(pp.clean(r.get('id', '')) for r in held)
    else:
        return 'idle'
    if running:
        nxt = [g for g in grp(ready + held) if g not in grp(running)]
        if nxt:
            out += f'; next: group {nxt[0]}'
    return out


def note_plan(ctx, key, rids, tag, label):
    """Make sure every rid is named in tag's block (and in no other UAT block's planned/still lines)."""
    d = ctx.doc
    if not tag or not tag.startswith('UAT'):
        for rid in rids:
            d.cut_from_plan(rid)
        if tag == 'Wishlist' and d.block('Wishlist'):
            items = [f'{rid} {label.get(rid, "")}'.strip() for rid in rids
                     if not d.in_block(d.block('Wishlist'), rid)]
            if items:
                d.add_planned('Wishlist', ', '.join(items))
        return
    if ctx.released is not None and int(tag.split()[1]) <= ctx.released:
        raise EventError(f'{tag} is already released; use release="{ctx.next_uat()}"')
    others = [f'UAT {b["uat"]}' for b in d.blocks() if b['uat'] is not None and f'UAT {b["uat"]}' != tag] + \
        ['Wishlist']
    missing = []
    for rid in rids:
        d.cut_from_plan(rid, tags=others)
        if not d.in_block(d.ensure_block(tag), rid):
            missing.append(rid)
    if missing:
        who = f'{ctx.short(key)} ' if ctx.short(key) else ''
        d.add_planned(tag, f'{who}(hub {ctx.dm}): ' + ', '.join(f'{rid} {label.get(rid, "")}'.strip()
                                                              for rid in missing))


def ev_go(ctx, ev, mark='>>'):
    key = ev.need_worker()
    ids = ev.need_ids()
    tier = ev.kv.get('tier') or ctx.cfg.get('testing', {}).get('workerScope') or 'affected'
    release = norm_release(ev.kv['release']) if 'release' in ev.kv else None
    labels, tags = {}, {}
    for rid in ids:
        old_key, row = take_row(ctx, rid)
        if row is None:
            if 'item' not in ev.kv or len(ids) > 1:
                raise EventError(f'{rid} has no queue row: raise it first (raise {key} {rid} item="...")')
            row = {'id': rid, 'item': ev.kv['item'], 'size': ev.kv.get('size') or fmt_size((ctx.pm(rid) or
                                                                                              (0, None))[1])}
        if old_key and old_key != key:
            ctx.notes.append(f'{rid} moved from {old_key} to {key}')
        row['#'] = mark
        if 'grp' in ev.kv or 'group' in ev.kv:
            row['grp'] = ev.kv.get('grp') or ev.kv.get('group')
        elif row.get('grp', '').strip().upper() in ('', 'X'):
            row['grp'] = '1'
        tag = release or item_tag(row.get('item', '')) or ctx.next_uat()
        row['item'] = set_tag(row.get('item', ''), tag)
        row['item'] = re.sub(WAIT_CLAUSE.format(n=r'\d+'), '', row['item'], flags=re.I) if release else row['item']
        word = 'go given' if mark == '>>' else f'ready, group {row["grp"]}'
        row['status'] = ctx.prefix(key, f'{word} (hub {ctx.dm}); tier: {tier}')
        place_row(ctx, key, row, after_running=(mark == '>>'))
        ctx.touched.add(rid)
        labels[rid] = words_of(row['item'], 50)
        tags[rid] = tag
    for tag in dict.fromkeys(tags.values()):
        note_plan(ctx, key, [r for r in ids if tags[r] == tag], tag, labels)
    if 'pointer' in ev.kv:
        ctx.fixed_pointer[key] = ev.kv['pointer']
    ctx.summary.append(f'{"go" if mark == ">>" else "ready"} {ctx.short(key) or key} {", ".join(ids)}')


STAGES = {
    'building': lambda c, ev, row: f'building since {ev.kv.get("since") or c.when.strftime("%H:%M")}',
    'review': lambda c, ev, row: f'in review since {ev.kv.get("since") or c.when.strftime("%H:%M")}',
    'gate': lambda c, ev, row: 'gate passed',
    'integration': lambda c, ev, row: f'Integration since {ev.kv.get("since") or c.when.strftime("%H:%M")} '
                                      f'({ev.kv.get("tier") or tier_of(row.get("status")) or "affected"})',
    'built': lambda c, ev, row: f'built, waiting merge {ev.kv["sha"]}',
}
STAGE_ALIASES = {'building': 'building', 'build': 'building', 'review': 'review', 'in-review': 'review',
                 'gate': 'gate', 'gate-passed': 'gate', 'gate passed': 'gate', 'passed': 'gate',
                 'integration': 'integration', 'built': 'built', 'waiting-merge': 'built'}


def ev_stage(ctx, ev):
    stage = STAGE_ALIASES.get((ev.kv.get('stage') or ev.verb).lower())
    if not stage:
        raise EventError(f'"{ev.text}": stage is one of building, review, gate, integration, built')
    if stage == 'built' and not ev.kv.get('sha'):
        raise EventError(f'"{ev.text}": built needs sha=<hash>')
    key = ev.worker
    ids = ev.ids
    if not ids and key:
        t = ctx.doc.main_table(key)
        ids = [pp.clean(ctx.doc.get(t, r)[0].get('id', '')) for r in t.rows
               if ctx.doc.get(t, r)[0].get('#', '').strip() == '>>'] if t else []
    if not ids:
        raise EventError(f'"{ev.text}": which item IDs? (no ">>" rows for {key})')

    def fn(row, k):
        tier = None if stage == 'integration' else (ev.kv.get('tier') or tier_of(row.get('status')))
        text = STAGES[stage](ctx, ev, row) + (f'; tier: {tier}' if tier else '') + \
            (f'; {ev.kv["note"]}' if ev.kv.get('note') else '')
        row['status'] = ctx.prefix(k, text)
        if row.get('#', '').strip() in ('', 'ready'):
            row['#'] = '>>'
    for rid in ids:
        update_row(ctx, rid, fn)
    if key and 'pointer' in ev.kv:
        ctx.fixed_pointer[key] = ev.kv['pointer']
    ctx.summary.append(f'{", ".join(ids)} {stage}')


def merged_one(ctx, rid, sha=None):
    """Row out, ID on its release's On main line, out of still/planned lines, waits on it cleared."""
    d = ctx.doc
    key, row = take_row(ctx, rid)
    tag = item_tag(row.get('item', '')) if row else None
    if not tag or not tag.startswith('UAT') or (ctx.released is not None and int(tag.split()[1]) <= ctx.released):
        # find the block that plans it, else the next release
        tag = None
        for b in d.blocks():
            if b['uat'] is not None and (ctx.released is None or b['uat'] > ctx.released) and d.in_block(b, rid):
                tag = f'UAT {b["uat"]}'
                break
        tag = tag or ctx.next_uat()
    on_main_lines = [i for b in d.blocks() for i, k in b['items'] if k == 'main']
    already = any(id_regex(rid).search(d.lines[i]) for i in on_main_lines)
    d.cut_from_plan(rid)
    if not already:
        label = words_of(row.get('item', ''), 60) if row else ''
        d.add_on_main(tag, f'{rid} {label}'.strip() + (f' ({sha})' if sha else ''))
    for i, l in enumerate(d.lines):
        if not l.startswith('## ') and not qc.BLOCK_RE.match(l.strip()):
            new = clear_waits(l, rid)
            if new != l:
                d.lines[i] = new
    return key


def ev_merged(ctx, ev):
    for rid in ev.need_ids():
        merged_one(ctx, rid, ev.kv.get('sha'))
    ctx.summary.append(f'{", ".join(ev.ids)} on main' + (f' ({ev.kv["sha"]})' if ev.kv.get('sha') else ''))


def ev_blocked(ctx, ev):
    key = ev.need_worker()
    reason = (ev.kv.get('reason') or (ev.words[0] if ev.words else '')).lower()
    kind = 'CONFLICT' if reason.startswith('conf') else 'DIRTY OVERLAP' if reason.startswith('dirt') else None
    if not kind:
        raise EventError(f'"{ev.text}": reason=conflict or reason=dirty')
    detail = ev.kv.get('detail') or ev.kv.get('files') or ''
    ctx.fixed_pointer[key] = f'{auto_pointer(ctx, key)}; merge blocked: {kind}' + (f' ({detail})' if detail else '')
    ctx.summary.append(f'{ctx.short(key)} merge blocked: {kind}')


def leftovers_path(ctx):
    p = ctx.cfg.get('paths', {}).get('leftovers')
    if p:
        return p
    for c in ctx.cfg['components']:
        if os.path.basename(c.get('pmbook', '')) == 'leftovers.md':
            return c['pmbook']
    return None


def ev_raise(ctx, ev):
    key = ev.need_worker()
    ids = ev.need_ids()
    if len(ids) != 1:
        raise EventError(f'"{ev.text}": raise one item at a time')
    rid = ids[0]
    if ctx.doc.find(rid):
        raise EventError(f'{rid} already has a queue row')
    if 'item' not in ev.kv:
        raise EventError(f'"{ev.text}": item="<plain words>" is required')
    release = norm_release(ev.kv.get('release', 'Later'))
    pm = ctx.pm(rid)
    size = fmt_size(pm[1]) if pm and pm[1] is not None else (ev.kv.get('size') or '??')
    if pm and pm[1] is not None and ev.kv.get('size') and float(ev.kv['size']) != pm[1]:
        ctx.notes.append(f'{rid}: size {ev.kv["size"]} given, PMBook says {fmt_size(pm[1])}; the PMBook wins')
    grp = ev.kv.get('grp', 'X')
    if 'owner' in ev.kv or 'phase' in ev.kv:
        add_leftovers_row(ctx, rid, ev, size)
    status = ev.kv.get('status') or f'Raised {ctx.dm}'
    row = {'#': '', 'grp': grp, 'id': rid, 'item': set_tag(ev.kv['item'], release), 'size': size,
           'status': ctx.prefix(key, status) if ev.kv.get('status') is None else status}
    if ev.kv.get('category'):
        row['category'] = ev.kv['category']
    place_row(ctx, key, row, backlog=(grp.upper() == 'X'))
    ctx.touched.add(rid)
    if release.startswith('UAT') or release == 'Wishlist':
        note_plan(ctx, key, [rid], release, {rid: words_of(ev.kv['item'], 50)})
    ctx.summary.append(f'raised {rid}')


def ev_split(ctx, ev):
    rid = ev.need_ids()[0]
    new = [x.strip() for x in ev.kv.get('into', '').split(',') if x.strip()]
    if len(new) < 2:
        raise EventError(f'"{ev.text}": into=<id1>,<id2> (two or more)')
    d = ctx.doc
    hits = d.find(rid)
    if not hits:
        raise EventError(f'{rid}: no queue row')
    key, t, r = hits[0]
    row, _ = d.get(t, r)
    tag = item_tag(row.get('item', '')) or 'Later'
    d.remove(r)
    for k, nid in enumerate(new):
        nr = dict(row)
        nr['id'] = nid
        if ev.kv.get(f'item:{nid}'):
            nr['item'] = set_tag(ev.kv[f'item:{nid}'], tag)
        pm = ctx.pm(nid)
        nr['size'] = fmt_size(pm[1]) if pm and pm[1] is not None else '??'
        d.insert_row(t, nr, after=r - 1 + k)
        ctx.touched.add(nid)
    for i, l in enumerate(d.lines):
        if id_regex(rid).search(l) and not l.strip().startswith('|'):
            d.lines[i] = id_regex(rid).sub(', '.join(new), l)
    ctx.pointers.add(key)
    ctx.summary.append(f'{rid} split into {", ".join(new)}')


def ev_resize(ctx, ev):
    for rid in ev.need_ids():
        pm = ctx.pm(rid)
        size = fmt_size(pm[1]) if pm and pm[1] is not None else (ev.kv.get('size') or '??')
        if pm and pm[1] is not None and ev.kv.get('size') and float(ev.kv['size']) != pm[1]:
            ctx.notes.append(f'{rid}: size {ev.kv["size"]} given, PMBook says {size}; the PMBook wins '
                             '(resize the PMBook row first)')

        def fn(row, k, size=size):
            row['size'] = size
        update_row(ctx, rid, fn)
    ctx.summary.append(f'resized {", ".join(ev.ids)}')


def ev_renumber(ctx, ev):
    rid = ev.need_ids()[0]
    to = ev.kv.get('to')
    if not to:
        raise EventError(f'"{ev.text}": to=<new id>')
    if ctx.doc.find(to):
        raise EventError(f'{to} already has a queue row')
    if not ctx.doc.find(rid):
        raise EventError(f'{rid}: no queue row')
    rx = id_regex(rid)
    ctx.doc.lines = [rx.sub(to, l) for l in ctx.doc.lines]
    ctx.touched.add(to)
    for k, _, _ in ctx.doc.find(to):
        ctx.pointers.add(k)
    ctx.summary.append(f'{rid} renumbered {to}')


def withdraw_one(ctx, rid, leftovers=True):
    d = ctx.doc
    while d.find(rid):
        take_row(ctx, rid)
    d.cut_from_plan(rid, kinds=('main', 'still', 'planned'))
    for i, l in enumerate(d.lines):
        new = clear_waits(l, rid)
        if new != l:
            d.lines[i] = new
    if leftovers:
        drop_leftovers_row(ctx, rid)


def ev_withdraw(ctx, ev):
    for rid in ev.need_ids():
        withdraw_one(ctx, rid)
    ctx.summary.append(f'{", ".join(ev.ids)} {"closed" if ev.verb == "close" else "withdrawn"}')


def ev_move(ctx, ev):
    to = resolve_worker(ev.kv.get('to', ''), ctx.cfg)
    if not to or to in ('hub', 'designer rows'):
        raise EventError(f'"{ev.text}": to=<worker>')
    for rid in ev.need_ids():
        old, row = take_row(ctx, rid)
        if row is None:
            raise EventError(f'{rid}: no queue row')
        st = row.get('status', '')
        if old and ctx.short(old):
            st = re.sub(r'^\s*' + re.escape(ctx.short(old)) + r'\s+/\s+', '', st)
        row['status'] = ctx.prefix(to, OWNER_PREFIX.sub('', st, count=1) if OWNER_PREFIX.match(st) else st)
        if row.get('#', '').strip() == '>>':
            row['#'] = 'ready'
        place_row(ctx, to, row, backlog=row.get('grp', '').strip().upper() == 'X')
        ctx.touched.add(rid)
    ctx.summary.append(f'{", ".join(ev.ids)} moved to {ctx.short(to) or to}')


def ev_retag(ctx, ev):
    tag = norm_release(ev.kv.get('release') or ev.kv.get('to'))
    if not tag:
        raise EventError(f'"{ev.text}": release="UAT <n>"|Later|Wishlist')
    d = ctx.doc
    labels = {}
    for rid in ev.need_ids():
        hits = d.find(rid)
        if not hits:
            raise EventError(f'{rid}: no queue row')
        key, t, r = hits[0]

        def fn(row, k):
            row['item'] = re.sub(WAIT_CLAUSE.format(n=r'\d+'), '', set_tag(row.get('item', ''), tag), flags=re.I)
            row['status'] = tidy(re.sub(WAIT_CLAUSE.format(n=r'\d+'), '', row.get('status', ''), flags=re.I))
            labels[rid] = words_of(row['item'], 50)
        update_row(ctx, rid, fn)
        if tag in ('Later', 'Wishlist'):
            k2, t2, r2 = d.find(rid)[0]
            row, _ = d.get(t2, r2)
            if row.get('grp', '').strip().upper() == 'X' and not t2.backlog and d.backlog_table(k2):
                _, row = take_row(ctx, rid)
                place_row(ctx, k2, row, backlog=True)
        note_plan(ctx, key, [rid], tag, labels)
    ctx.summary.append(f'{", ".join(ev.ids)} to {tag}')


def ev_hold(ctx, ev, on=True):
    reason = ev.kv.get('reason')
    if not reason:
        raise EventError(f'"{ev.text}": reason="..."')

    def fn(row, k):
        row['#'] = 'held' if on else 'ready'
        word = 'held' if on else 'released from hold'
        row['status'] = ctx.prefix(k, f'{word} (hub {ctx.dm}): {reason}')
    for rid in ev.need_ids():
        update_row(ctx, rid, fn)
    ctx.summary.append(f'{", ".join(ev.ids)} {"held" if on else "released from hold"}')


def ev_design(ctx, ev):
    d = ctx.doc
    row_id = ev.kv.get('row') or (ev.ids[0] if ev.ids else None)
    if not row_id:
        raise EventError(f'"{ev.text}": row=<design row ID>')
    state = (ev.kv.get('state') or 'open').lower()
    ensure_section(ctx, 'designer rows')
    s = d.section('designer rows')
    t = next((x for x in d.tables(s[0], s[1]) if x.col('row') is not None), None)
    if t is None:
        at = s[1]
        while at > s[0] + 1 and not d.lines[at - 1].strip():
            at -= 1
        d.lines[at:at] = ['', '| Row | Item | For | Status |', '|---|---|---|---|']
        s = d.section('designer rows')
        t = next(x for x in d.tables(s[0], s[1]) if x.col('row') is not None)
    hit = next((r for r in t.rows if pp.clean(split_row(d.lines[r])[t.col('row')]) == row_id), None)
    if state == 'done':
        if hit is None:
            raise EventError(f'design row {row_id}: not in the Designer rows table')
        d.remove(hit)
        ctx.summary.append(f'design row {row_id} back')
        return
    row = d.get(t, hit)[0] if hit is not None else {'row': row_id}
    if ev.kv.get('item'):
        row['item'] = ev.kv['item']
    if ev.kv.get('for'):
        w = resolve_worker(ev.kv['for'], ctx.cfg)
        row['for'] = ctx.short(w) if w and ctx.short(w) else ev.kv['for']
    row['status'] = ev.kv.get('status') or 'Open'
    if hit is None:
        d.insert_row(t, row)
    else:
        d.put(t, hit, row)
    ctx.summary.append(f'design row {row_id} open')


def ev_hub(ctx, ev):
    d = ctx.doc
    action = (ev.words[0].lower() if ev.words else ev.kv.get('action', '')).strip()
    if action == 'add':
        text = ev.kv.get('text')
        if not text:
            raise EventError(f'"{ev.text}": text="..."')
        start, end = d.hub_region(ev.kv.get('under'))
        nums = [(i, int(m.group(1))) for i in range(start, end) for m in [re.match(r'^(\d+)\.\s', d.lines[i])] if m]
        if nums:
            d.lines.insert(nums[-1][0] + 1, f'{nums[-1][1] + 1}. {text}')
        else:
            at = end
            while at > start and not d.lines[at - 1].strip():
                at -= 1
            d.lines[at:at] = ['', f'1. {text}'] if at > start and d.lines[at - 1].strip() else [f'1. {text}']
        ctx.summary.append('hub item added')
        return
    if action in ('done', 'remove', 'edit'):
        match = ev.kv.get('match')
        if not match:
            raise EventError(f'"{ev.text}": match="<words in the line>"')
        s = d.section('hub')
        hits = [i for i in range(s[0] + 1, s[1]) if match.lower() in d.lines[i].lower()]
        if len(hits) != 1:
            raise EventError(f'hub {action}: "{match}" matches {len(hits)} lines in ## Hub; make it match one')
        i = hits[0]
        if action == 'edit':
            m = re.match(r'^(\s*(?:\d+\.|[-*])\s+)', d.lines[i])
            d.lines[i] = (m.group(1) if m else '') + ev.kv['text']
        else:
            del d.lines[i]
        ctx.summary.append(f'hub item {"edited" if action == "edit" else "done"}')
        return
    raise EventError(f'"{ev.text}": hub add|done|edit')


# --- docs/leftovers.md


def leftovers_tables(text):
    """[(h3, header line, [row lines])] of the tables under ## The stack, with line indexes."""
    lines = text.split('\n')
    out, h2, h3 = [], '', ''
    i = 0
    while i < len(lines):
        l = lines[i]
        if l.startswith('## '):
            h2, h3 = l[3:].strip(), ''
        elif l.startswith('### '):
            h3 = l[4:].strip()
        if h2 == 'The stack' and l.strip().startswith('|') and i + 1 < len(lines) and is_sep(lines[i + 1]):
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith('|'):
                j += 1
            out.append((h3, i, list(range(i + 2, j))))
            i = j
            continue
        i += 1
    return lines, out


def add_leftovers_row(ctx, rid, ev, size):
    p = leftovers_path(ctx)
    if not p:
        raise EventError('no docs/leftovers.md in hub.json; drop owner=/phase=')
    owner, phase = ev.kv.get('owner'), ev.kv.get('phase')
    if not owner or not phase:
        raise EventError(f'"{ev.text}": a leftovers.md row needs owner= and phase=')
    text = ctx.extra.get(p) if p in ctx.extra else read(ctx.hub, p)
    lines, tabs = leftovers_tables(text)
    tab = next((t for t in tabs if t[0].lower().startswith(phase.lower())), None)
    if not tab:
        raise EventError(f'phase "{phase}": not a table under The stack ({", ".join(t[0] for t in tabs)})')
    header = [pp.clean(c).lower() for c in split_row(lines[tab[1]])]
    nums = [int(m.group(1)) for r in tab[2] for m in [re.match(r'\s*(\d+)', split_row(lines[r])[0])] if m]
    row = {'#': str(max(nums) + 1 if nums else 1), 'id': rid, 'item': TAG_SUB.sub('', ev.kv['item'], count=1),
           'size': size, 'owner': owner, 'status': 'Open', 'depends on': ev.kv.get('depends', '')}
    at = (tab[2][-1] if tab[2] else tab[1] + 1) + 1
    lines.insert(at, join_row([row.get(h, '') for h in header]))
    ctx.extra[p] = '\n'.join(lines)
    ctx.leftovers_changed = True
    ctx.touched.add(rid)
    if ev.kv.get('public'):
        add_public_wording(ctx, rid, ev.kv['public'])


def drop_leftovers_row(ctx, rid):
    p = leftovers_path(ctx)
    if not p:
        return
    text = ctx.extra.get(p) if p in ctx.extra else read(ctx.hub, p)
    if text is None:
        return
    lines, tabs = leftovers_tables(text)
    for _, head, rows in tabs:
        header = [pp.clean(c).lower() for c in split_row(lines[head])]
        if 'id' not in header:
            continue
        for r in rows:
            if pp.clean(split_row(lines[r])[header.index('id')]) == rid:
                del lines[r]
                ctx.extra[p] = '\n'.join(lines)
                ctx.leftovers_changed = True
                return


def ev_owner(ctx, ev):
    p = leftovers_path(ctx)
    owner = ev.kv.get('owner')
    if not p or not owner:
        raise EventError(f'"{ev.text}": owner <REL id> owner=<name>')
    text = ctx.extra.get(p) if p in ctx.extra else read(ctx.hub, p)
    lines, tabs = leftovers_tables(text)
    for rid in ev.need_ids():
        done = False
        for _, head, rows in tabs:
            header = [pp.clean(c).lower() for c in split_row(lines[head])]
            if 'id' not in header or 'owner' not in header:
                continue
            for r in rows:
                cells = split_row(lines[r])
                if pp.clean(cells[header.index('id')]) == rid:
                    cells[header.index('owner')] = owner
                    lines[r] = join_row(cells)
                    done = True
        if not done:
            raise EventError(f'{rid}: no row in {p}')
        ctx.touched.add(rid)
    ctx.extra[p] = '\n'.join(lines)
    ctx.leftovers_changed = True
    ctx.summary.append(f'{", ".join(ev.ids)} owner {owner}')


def plan_file(cfg):
    return cfg.get('status', {}).get('planFile') or 'docs/hub/status-plan.json'


def add_public_wording(ctx, rid, words):
    p = plan_file(ctx.cfg)
    text = ctx.extra.get(p) if p in ctx.extra else read(ctx.hub, p)
    if text is None:
        raise EventError(f'public=: no {p}')
    data = json.loads(text)
    if rid in data.get('backlog', {}).get('items', {}):
        return
    m = re.search(r'"backlog"\s*:\s*\{.*?"items"\s*:\s*\{(\s*)', text, re.S)
    if not m:
        raise EventError(f'public=: no backlog.items in {p}')
    indent = m.group(1) if m.group(1).strip() == '' and '\n' in m.group(1) else '\n    '
    ins = f'{indent}{json.dumps(rid)}: {json.dumps(words, ensure_ascii=False)},'
    text = text[:m.start(1)] + ins + text[m.start(1):]
    json.loads(text)
    ctx.extra[p] = text
    ctx.plan_changed = True


EVENTS = {
    'go': ev_go, 'group': ev_go, 'ready': lambda c, e: ev_go(c, e, mark='ready'),
    'stage': ev_stage, **{k: ev_stage for k in ('building', 'review', 'gate', 'gate-passed', 'integration', 'built')},
    'merged': ev_merged, 'merge': ev_merged, 'blocked': ev_blocked, 'raise': ev_raise, 'split': ev_split,
    'resize': ev_resize, 'renumber': ev_renumber, 'withdraw': ev_withdraw, 'close': ev_withdraw,
    'move': ev_move, 'rebalance': ev_move, 'retag': ev_retag, 'hold': ev_hold,
    'unhold': lambda c, e: ev_hold(c, e, on=False), 'design': ev_design, 'hub': ev_hub, 'owner': ev_owner,
    'check': lambda c, e: c.summary.append('reconcile'),
}


# ---------------------------------------------------------------------------------------------------------
# Reconcile, check, owners


def read(hub, rel):
    p = os.path.join(hub, *rel.split('/'))
    if not os.path.isfile(p):
        return None
    with open(p, encoding='utf-8', newline='') as f:
        return f.read()


def write(hub, rel, text):
    with open(os.path.join(hub, *rel.split('/')), 'w', encoding='utf-8', newline='') as f:
        f.write(text)


def run_check(hub, qpath, precheck=True):
    fd, out = tempfile.mkstemp(suffix='.json', prefix='queue-check-')
    os.close(fd)
    try:
        cmd = [sys.executable, '-I', os.path.join(HERE, 'queue_check.py'), '--hub', hub, '--queue', qpath,
               '--json', out] + ([] if precheck else ['--no-precheck'])
        rc, text = run(cmd)
        try:
            with open(out, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {'findings': [{'kind': 'CHECK FAILED', 'where': 'queue_check.py', 'msg': text.strip()[-1500:]}]}
        return rc, text, data
    finally:
        os.remove(out)


def autofix(ctx, findings):
    """Fix queue_check's mechanical findings in ctx.doc; return how many it fixed."""
    d = ctx.doc
    fixed = 0
    by_line = sorted([f for f in findings if f.get('line') and f['kind'] in ('STALE WAIT', 'PLAN STALE')
                      or (f['kind'] == 'STALE STATE' and f.get('building'))], key=lambda f: -f['line'])
    plan_moves = []
    for f in by_line:
        i = f['line'] - 1
        if i >= len(d.lines):
            continue
        if f['kind'] == 'STALE WAIT':
            new = tidy(re.sub(r'\s*[;,]?\s*' + re.escape(f['text']) + r'(?:\s*\([^)]*\))?', '', d.lines[i]))
            if new != d.lines[i]:
                d.lines[i] = new
                fixed += 1
        elif f['kind'] == 'PLAN STALE' and f.get('onmain'):
            plan_moves.append(f['id'])
        elif f['kind'] == 'STALE STATE':
            cells = split_row(d.lines[i])
            for k, c in enumerate(cells):
                if re.search(r'\bbuilding\b', c, re.I):
                    m = OWNER_PREFIX.match(c)
                    head = m.group(0) if m else ''
                    rest = c[len(head):]
                    tail = rest.split(';', 1)[1].strip() if ';' in rest else ''
                    cells[k] = f'{head}go given (hub {ctx.dm})' + (f'; {tail}' if tail else '')
                    d.lines[i] = join_row(cells)
                    fixed += 1
                    sec = next((s for s in d.sections() if s[0] < i < s[1]), None)
                    if sec:
                        ctx.pointers.add(d.key_of(sec[2]))
                    ctx.notes.append(f'line {f["line"]}: "building" with nothing in the checkout yet -> "go given"')
                    break
    for f in findings:
        if f['kind'] == 'STALE' and f.get('id'):
            if f.get('state') == 'excluded':  # withdrawn, folded, split...: gone, never "On main"
                withdraw_one(ctx, f['id'], leftovers=False)
            else:
                merged_one(ctx, f['id'])
            fixed += 1
        elif f['kind'] in ('MERGED BUT LISTED', 'STALE STATE') and f.get('ids') and \
                (f['kind'] == 'MERGED BUT LISTED' or f.get('onmain')):
            for rid in f['ids']:
                if d.find(rid):
                    merged_one(ctx, rid)
                    fixed += 1
        elif f['kind'] == 'SIZE' and f.get('id'):
            sz = fmt_size(f['size'])
            for key, t, r in d.find(f['id']):
                row, _ = d.get(t, r)
                row['size'] = sz
                d.put(t, r, row)
                fixed += 1
    for rid in dict.fromkeys(plan_moves):
        merged_one(ctx, rid)
        fixed += 1
    return fixed


def owner_problems(ctx, qtext):
    """Owner names that the status publish would refuse (status-plan.json backlog.owners)."""
    plan = read(ctx.hub, plan_file(ctx.cfg)) if plan_file(ctx.cfg) not in ctx.extra else ctx.extra[plan_file(ctx.cfg)]
    if plan is None:
        return []
    try:
        data = json.loads(plan)
        owners = data['backlog']['owners']
        words = data['backlog'].get('items', {})
    except (ValueError, KeyError, TypeError):
        return [f'{plan_file(ctx.cfg)}: no backlog.owners']
    probs = []
    doc = Doc(qtext, ctx.cfg)
    for s in doc.row_sections():
        for t in doc.tables(s[0], s[1]):
            sk, ic = doc.status_key(t), t.col('id')
            if sk is None or ic is None:
                continue
            for r in t.rows:
                row, _ = doc.get(t, r)
                rid = pp.clean(row.get('id', ''))
                if rid not in ctx.touched:
                    continue
                m = OWNER_PREFIX.match(pp.clean(row.get(sk, '')))
                if m and m.group(1) not in owners:
                    probs.append(f'OWNER  {rid} (queue): "{m.group(1)}" is not in {plan_file(ctx.cfg)} backlog.owners '
                                 f'({", ".join(owners)})')
    lp = leftovers_path(ctx)
    ltext = ctx.extra.get(lp) if lp in ctx.extra else (read(ctx.hub, lp) if lp else None)
    if ltext:
        lines, tabs = leftovers_tables(ltext)
        for h3, head, rows in tabs:
            header = [pp.clean(c).lower() for c in split_row(lines[head])]
            if 'id' not in header or 'owner' not in header:
                continue
            for r in rows:
                cells = split_row(lines[r]) + [''] * len(header)
                rid = pp.clean(cells[header.index('id')])
                if not re.search(r'[A-Za-z0-9]', rid):
                    continue
                own = pp.clean(cells[header.index('owner')])
                if own not in owners:
                    probs.append(f'OWNER  {rid} ({lp}): "{own}" is not in {plan_file(ctx.cfg)} backlog.owners '
                                 f'({", ".join(owners)})')
                if rid in ctx.touched and rid not in words:
                    probs.append(f'WORDING  {rid} ({lp}): no public wording in {plan_file(ctx.cfg)} backlog.items; '
                                 'give public="..."')
    return probs


def unified(rel, old, new):
    if old == new:
        return ''
    diff = difflib.unified_diff((old or '').split('\n'), new.split('\n'), f'a/{rel}', f'b/{rel}', n=0, lineterm='')
    out = []
    for l in diff:
        out.append(l if len(l) <= 220 else l[:217] + '...')
    return '\n'.join(out)


# ---------------------------------------------------------------------------------------------------------
# Git side: lock, refusals, commit, publish


class Lock:
    def __init__(self, path, wait):
        self.path, self.wait = path, wait

    def __enter__(self):
        end = time.time() + self.wait
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f'{os.getpid()} {now():%H:%M:%S}'.encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    age = time.time() - os.path.getmtime(self.path)
                except FileNotFoundError:
                    continue
                if age > LOCK_STALE:
                    os.remove(self.path)
                    continue
                if time.time() > end:
                    holder = slurp(self.path).strip()
                    raise Refused(f'another queue update holds {self.path} (pid/time {holder}); retry when it '
                                  'finishes')
                time.sleep(1)

    def __exit__(self, *exc):
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass


def git_dir(hub):
    _, out = git(hub, 'rev-parse', '--absolute-git-dir')
    return out.strip()


def dirty(hub, rel):
    _, out = git(hub, 'status', '--porcelain', '--', rel)
    return bool(out.strip())


def follow_publish(hub, cfg, sha, wait):
    """Report the status publish for this commit. Returns 0 fine, 4 failed or unknown."""
    st = cfg.get('status', {})
    if not st.get('repo'):
        return 0
    gd = git_dir(hub)
    log, marker = os.path.join(gd, 'status-autopublish.log'), os.path.join(gd, 'status-autopublish.failed')
    hook = os.path.join(gd, 'hooks', 'post-commit')
    hooked = os.path.isfile(hook) and 'status_hooks' in slurp(hook)
    if not hooked:
        print('publish: the status hooks are not installed here; run status_hooks.py install --hub <hub>')
        return 4
    end = time.time() + wait
    seen, finished = False, False
    while time.time() < end:
        text = slurp(log) if os.path.isfile(log) else ''
        k = text.rfind(f'hook for {sha}')
        if k >= 0:
            seen = True
            tail = text[k:]
            if re.search(r'publish exit \d+|nothing to do', tail):
                finished = True
                break
        elif not seen and time.time() > end - wait + 20:
            break
        time.sleep(2)
    if seen and not finished:
        print(f'publish: still running after {wait}s (it waits for uncommitted PMBook/leftovers files); '
              'the PostToolUse hook reports it if it fails')
        return 4
    if os.path.exists(marker):
        body = slurp(marker).strip()
        print('STATUS NOT PUBLISHED:\n' + '\n'.join('  ' + l for l in body.splitlines()[-14:]))
        if 'queue has findings' in body:
            rc, out, _ = run_check(hub, os.path.join(hub, cfg.get('paths', {}).get('queue') or '.claude/queue.md'))
            if rc:
                print('The queue is the cause; it still has findings:\n' + out.strip())
                return 4
        print('Re-running the publish: status_hooks.py run --force')
        p = spawn([sys.executable, '-I', os.path.join(HERE, 'status_hooks.py'), 'run', '--hub', hub,
                              '--force'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding='utf-8', errors='replace')
        try:
            p.wait(timeout=max(wait, 60))
        except subprocess.TimeoutExpired:
            print('publish: still running in the background; the PostToolUse hook reports it if it fails')
            return 4
        if os.path.exists(marker):
            body = slurp(marker).strip()
            print('STILL NOT PUBLISHED after the re-run:\n' + '\n'.join('  ' + l for l in body.splitlines()[-14:]))
            return 4
        print('publish: re-run succeeded')
        return 0
    if finished:
        print('publish: done')
        return 0
    print('publish: no run seen for this commit yet; the PostToolUse hook reports it if it fails')
    return 4


def commit(hub, paths, msg, trailers, queue_rel, doc):
    """Restamp, write the queue, commit by path. Returns the short sha."""
    t = now()
    if t.second >= 55:
        time.sleep(61 - t.second)
        t = now()
    doc.stamp(t)
    write(hub, queue_rel, doc.text)
    rc, out = git(hub, 'add', '--', *paths)
    if rc:
        raise Refused(f'git add failed: {out.strip()}')
    body = msg + ('\n\n' + '\n'.join(trailers) if trailers else '')
    rc, out = git(hub, 'commit', '-q', '-m', body, '--', *paths)
    if rc:
        raise Refused(f'git commit failed (nothing pushed):\n{out.strip()}')
    _, c = git(hub, 'log', '-1', '--format=%cI')
    cm = dt.datetime.fromisoformat(c.strip()).replace(tzinfo=None, second=0, microsecond=0)
    if cm > t.replace(second=0, microsecond=0):
        doc.stamp(now())
        write(hub, queue_rel, doc.text)
        git(hub, 'commit', '-q', '-m', 'docs(hub): queue Updated stamp' +
            ('\n\n' + '\n'.join(trailers) if trailers else ''), '--', queue_rel)
        print('restamped: the commit crossed a minute boundary')
    _, sha = git(hub, 'rev-parse', '--short', 'HEAD')
    return sha.strip()


def append_rulings(ctx, rulings, by):
    p = ctx.cfg.get('paths', {}).get('rulingsLog') or 'docs/hub/rulings.md'
    text = read(ctx.hub, p)
    if text is None:
        raise EventError(f'--ruling: no {p}')
    add = []
    for r in rulings:
        r = r.strip()
        add.append(r if r.startswith('- ') else f'- {ctx.when:%Y-%m-%d %H:%M}, {by}: {r}')
    ctx.extra[p] = text.rstrip('\n') + '\n' + '\n'.join(add) + '\n'
    return p


# ---------------------------------------------------------------------------------------------------------


def opts(argv):
    o = {'hub': None, 'dry': False, 'msg': None, 'trailers': [], 'rulings': [], 'by': 'hub', 'take': False,
         'pubwait': 90, 'lockwait': 120, 'events': [], 'nopub': False}
    i = 0
    while i < len(argv):
        a = argv[i]
        val = (lambda: argv[i + 1]) if i + 1 < len(argv) else (lambda: sys.exit(f'{a} needs a value'))
        if a == '--hub':
            o['hub'] = val(); i += 2
        elif a == '--dry-run':
            o['dry'] = True; i += 1
        elif a in ('-m', '--message'):
            o['msg'] = val(); i += 2
        elif a == '--trailer':
            o['trailers'].append(val()); i += 2
        elif a == '--ruling':
            o['rulings'].append(val()); i += 2
        elif a == '--ruled-by':
            o['by'] = val(); i += 2
        elif a == '--take-queue-edits':
            o['take'] = True; i += 1
        elif a == '--publish-wait':
            o['pubwait'] = int(val()); i += 2
        elif a == '--no-publish-wait':
            o['nopub'] = True; i += 1
        elif a == '--lock-wait':
            o['lockwait'] = int(val()); i += 2
        elif a == '--events':
            with open(val(), encoding='utf-8') as f:
                o['events'] += json.load(f)
            i += 2
        elif a in ('-h', '--help'):
            print(__doc__); sys.exit(0)
        elif a.startswith('--'):
            sys.exit(f'unknown option {a}\n\n{__doc__}')
        else:
            o['events'].append(a); i += 1
    return o


def main(argv=None):
    o = opts(sys.argv[1:] if argv is None else argv)
    if not o['events'] and not o['rulings']:
        sys.exit(__doc__)
    hub = o['hub']
    if not hub:
        rc, top = git(os.getcwd(), 'rev-parse', '--show-toplevel')
        hub = top.strip() if not rc else os.getcwd()
    hub = os.path.abspath(hub)
    cfg = json.loads(slurp(os.path.join(hub, '.claude', 'hub.json')))
    qrel = cfg.get('paths', {}).get('queue') or '.claude/queue.md'
    gd = git_dir(hub)
    if not o['dry']:
        if os.path.exists(os.path.join(gd, 'MERGE_HEAD')):
            print('REFUSED: a merge is open in the hub checkout (MERGE_HEAD); git cannot do a partial commit during a '
                  'merge. Retry after the merge.')
            return 3
        work = cfg.get('hub', {}).get('workBranch') or cfg.get('hub', {}).get('mainBranch', 'main')
        _, br = git(hub, 'rev-parse', '--abbrev-ref', 'HEAD')
        if br.strip() != work:
            print(f'REFUSED: the hub checkout is on {br.strip()}, not hub.workBranch {work}.')
            return 3
    try:
        if o['dry']:
            return go(hub, cfg, qrel, o)
        with Lock(os.path.join(gd, 'queue-update.lock'), o['lockwait']):
            return go(hub, cfg, qrel, o)
    except EventError as e:
        print(f'EVENT ERROR: {e}')
        return 2
    except Refused as e:
        print(f'REFUSED: {e}')
        return 3


def go(hub, cfg, qrel, o):
    qold = read(hub, qrel)
    if qold is None:
        raise EventError(f'no queue file at {qrel}; create it first (SKILL.md, Queue file step 8)')
    if not o['dry'] and dirty(hub, qrel) and not o['take']:
        raise Refused(f'{qrel} has uncommitted edits (another writer?). Commit them, or pass --take-queue-edits '
                      'to fold them into this commit.')
    doc = Doc(qold, cfg)
    ctx = Ctx(hub, cfg, doc, {})
    events = [Event(t, cfg) for t in o['events']]
    for ev in events:
        fn = EVENTS.get(ev.verb)
        if not fn:
            raise EventError(f'unknown event "{ev.verb}" (one of: {", ".join(sorted(EVENTS))})')
        fn(ctx, ev)
    if o['rulings']:
        append_rulings(ctx, o['rulings'], o['by'])
    for rel in ctx.extra:
        if not o['dry'] and dirty(hub, rel):
            raise Refused(f'{rel} has uncommitted edits by another session; this update would commit them. Ask '
                          'that session to commit first, then retry.')

    gone = doc.drop_done_lines()
    if gone:
        ctx.notes.append(f'{len(gone)} Done line(s) removed (forward view only)')
    doc.order_sections()

    def pointers():
        for key in [k for k in ctx.pointers if k and ctx.comp(k)] + list(ctx.fixed_pointer):
            if doc.section(key):
                doc.set_pointer(key, ctx.fixed_pointer.get(key) or auto_pointer(ctx, key))
    pointers()

    originals = {qrel: qold, **{rel: read(hub, rel) for rel in ctx.extra}}
    cand = os.path.join(git_dir(hub), 'queue-update.candidate.md')
    wrote = False

    def put_all():
        nonlocal wrote
        doc.stamp(now())
        if o['dry']:
            with open(cand, 'w', encoding='utf-8', newline='') as f:
                f.write(doc.text)
            return cand
        write(hub, qrel, doc.text)
        for rel, text in ctx.extra.items():
            write(hub, rel, text)
        wrote = True
        return os.path.join(hub, qrel)

    def restore():
        if wrote:
            for rel, text in originals.items():
                if text is not None:
                    write(hub, rel, text)

    try:
        for attempt in range(6):
            qpath = put_all()
            rc, out, data = run_check(hub, qpath)
            findings = data.get('findings', [])
            if not findings or attempt == 5:
                break
            n = autofix(ctx, findings)
            pointers()
            if not n:
                break
        problems = owner_problems(ctx, doc.text)
        final = [f for f in data.get('findings', [])]

        print('== diff')
        for rel, old in originals.items():
            new = doc.text if rel == qrel else ctx.extra.get(rel)
            u = unified(rel, old, new) if new is not None else ''
            if u:
                print(u)
        print('== summary: ' + ('; '.join(ctx.summary) or 'no events'))
        for n_ in ctx.notes:
            print(f'note: {n_}')
        if final or problems:
            print('== NOT COMMITTED: findings left (nothing written)')
            for f in final:
                print(f'{f["kind"]:<18} {f["where"]}: {f["msg"]}')
            for p in problems:
                print(p)
            restore()
            return 1
        print(f'== queue_check: 0 to fix ({data.get("rows", "?")} rows, {data.get("built", 0)} waiting merge)')
        unstamped = lambda t: re.sub(r'(?m)^Updated:.*$', '', t or '')
        if unstamped(doc.text) == unstamped(qold) and all(ctx.extra[r] == originals[r] for r in ctx.extra):
            print('== no change: nothing to commit')
            restore()
            wrote = False
            return 0
        if o['dry']:
            if ctx.extra:
                print(f'note: the check read {", ".join(ctx.extra)} as committed (a dry run writes nothing)')
            print('== dry run: nothing written')
            return 0
        paths = [qrel] + [rel for rel in ctx.extra]
        msg = o['msg'] or ('docs(hub): queue, ' + '; '.join(ctx.summary))
        if len(msg.split('\n')[0]) > 100:
            msg = msg[:97] + '...'
        if not o['trailers']:
            print('note: no --trailer given; the commit carries no session trailers')
        sha = commit(hub, paths, msg, o['trailers'], qrel, doc)
        wrote = False
        print(f'== committed {sha}: {", ".join(paths)} (not pushed)')
    finally:
        if o['dry'] and os.path.exists(cand):
            os.remove(cand)
        if wrote:
            restore()
    if o['nopub']:
        return 0
    return follow_publish(hub, cfg, sha, o['pubwait'])


if __name__ == '__main__':
    sys.exit(main())
