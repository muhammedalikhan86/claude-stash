"""Tests for scripts/queue_update.py: one fixture hub (git repos in a temp folder) per test.

Run: python -m unittest discover -s <skill>/tests -v
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), 'scripts')
UPDATE = os.path.join(SCRIPTS, 'queue_update.py')
CHECK = os.path.join(SCRIPTS, 'queue_check.py')
sys.path.insert(0, SCRIPTS)
import queue_update as qu  # noqa: E402


def slurp(*parts):
    with open(os.path.join(*parts), encoding='utf-8') as f:
        return f.read()


def put(path, text):
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)


DM = None  # dd-MM of the run, set per test

HUB_JSON = {
    'project': 'fixture',
    'hub': {'sessionName': 'hub', 'workBranch': 'main', 'mainBranch': 'main'},
    'components': [
        {'name': 'shell', 'short': 'shell', 'checkout': '.', 'branch': 'main', 'inHubCheckout': True,
         'roots': ['apps/shell', 'docs/shell'], 'pmbook': 'docs/shell/project-management.md'},
        {'name': 'release', 'short': 'rel', 'checkout': '.', 'branch': 'main', 'inHubCheckout': True,
         'roots': ['docs/leftovers.md'], 'pmbook': 'docs/leftovers.md'},
        {'name': 'ps', 'short': 'ps', 'checkout': '../ps', 'branch': 'ps', 'inHubCheckout': False,
         'roots': ['apps/ps', 'docs/ps'], 'pmbook': 'docs/ps/project-management.md'},
        {'name': 'ps-2', 'short': 'ps2', 'checkout': '../ps2', 'branch': 'ps-2', 'inHubCheckout': False,
         'roots': ['apps/ps', 'docs/ps'], 'pmbook': 'docs/ps/project-management.md'},
    ],
    'paths': {'rulingsLog': 'docs/hub/rulings.md'},
    'testing': {'workerScope': 'affected'},
}

SHELL_PM = """# Shell PMBook

## Items

| ID | Item | Size | Status |
|---|---|---|---|
| SHELL-F-1 | a | 3 | Open |
| SHELL-F-2 | b | 2 | Open |
| SHELL-F-3 | c | 5 | Done 2026-12-01 |
"""

PS_ROWS = [('OFA-F-10', 3, 'Open'), ('OFA-F-11', 5, 'Open'), ('OFA-F-12', 2, 'Open'), ('OFA-F-13', 1, 'Open')]

LEFTOVERS = """# Leftovers

## The stack

### Go-live

| # | ID | Item | Size | Owner | Status | Depends on |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | REL-001 | Go-live thing | 2 | hub | Open | |

## Waiting on others

| Ref | Who | What |
| --- | --- | --- |
"""

PLAN = {'backlog': {'owners': {'hub': 'Development team', 'shell': 'Development team', 'ps': 'Development team',
                               'ps2': 'Development team', 'Muhammed': 'Muhammed'},
                    'items': {'REL-001': 'Go-live thing'}}}

QUEUE = """# Worker queue

What is left, in order.
Updated: {stamp}

## Hub

1. Tonight's full run on main.
2. Check the email wall once OFA-F-10 is on main.

## Release plan

**UAT 19** (released 07-12 08:31): see docs/releases.md.

**UAT 20** (next)
0. On main: SHELL-F-3 old thing (abc1234).
1. ps (hub 07-12): OFA-F-10 ten, OFA-F-11 eleven

**Wishlist**

## Go-live

| # | Grp | ID | Item | Size | Status |
|---|---|---|---|---|---|
| | 1 | REL-001 | UAT 20: go-live thing | 2 | hub / Open |

## Shell (pointer: idle)

| # | Grp | ID | Item | Size | Status |
|---|---|---|---|---|---|
| | X | SHELL-F-1 | Later: a | 3 | Raised 07-12 |
| | X | SHELL-F-2 | Later: b | 2 | Raised 07-12 |

## Ps (pointer: group 1: OFA-F-10 go given)

| # | Grp | ID | Item | Size | Status |
|---|---|---|---|---|---|
| >> | 1 | OFA-F-10 | UAT 20: ten | 3 | ps / go given (hub 07-12); tier: affected |
| ready | 2 | OFA-F-11 | UAT 20: eleven | 5 | ps / ready, group 2; waits on OFA-F-10 |

### Backlog (unscheduled)

| # | Grp | ID | Item | Size | Status |
|---|---|---|---|---|---|
| | X | OFA-F-12 | Later: twelve | 2 | Raised 07-12 |
| | X | OFA-F-13 | Later: thirteen | 1 | Raised 07-12 |
"""


def ps_pm(rows):
    out = '# PS PMBook\n\n## Items\n\n| ID | Item | Size | Status |\n|---|---|---|---|\n'
    return out + ''.join(f'| {i} | {i.lower()} | {s} | {st} |\n' for i, s, st in rows)


class Fixture(unittest.TestCase):
    def setUp(self):
        global DM
        self.tmp = tempfile.mkdtemp(prefix='qu-test-')
        gcfg = os.path.join(self.tmp, 'gitconfig')
        put(gcfg, '')
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=gcfg, GIT_CONFIG_NOSYSTEM='1',
                        GIT_AUTHOR_NAME='T', GIT_AUTHOR_EMAIL='t@example.com',
                        GIT_COMMITTER_NAME='T', GIT_COMMITTER_EMAIL='t@example.com')
        self._env = mock.patch.dict(os.environ, self.env)
        self._env.start()
        self.hub = os.path.join(self.tmp, 'hub')
        os.makedirs(self.hub)
        self.g('init', '-q', '-b', 'main')
        self.files({'.claude/hub.json': json.dumps(HUB_JSON, indent=2),
                    'docs/shell/project-management.md': SHELL_PM,
                    'docs/ps/project-management.md': ps_pm(PS_ROWS),
                    'docs/leftovers.md': LEFTOVERS,
                    'docs/hub/status-plan.json': json.dumps(PLAN, indent=2) + '\n',
                    'docs/hub/rulings.md': '# Hub rulings log\n\n- 2026-12-01 09:00, hub: first.\n',
                    'docs/releases.md': '# Releases\n\n## UAT 19\n\nShipped.\n',
                    'apps/shell/a.txt': 'x\n', 'apps/ps/a.txt': 'x\n'})
        t = dt.datetime.now()
        if t.second >= 57:
            time.sleep(61 - t.second)
        self.files({'.claude/queue.md': QUEUE.format(stamp=dt.datetime.now().strftime('%Y-%m-%d %H:%M'))})
        self.g('add', '-A')
        self.g('commit', '-q', '-m', 'fixture')
        for name, br in (('ps', 'ps'), ('ps2', 'ps-2')):
            co = os.path.join(self.tmp, name)
            subprocess.run(['git', 'clone', '-q', self.hub, co], check=True, env=self.env)
            subprocess.run(['git', '-C', co, 'checkout', '-q', '-b', br], check=True, env=self.env)
        DM = dt.datetime.now().strftime('%d-%m')

    def tearDown(self):
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- helpers
    def g(self, *a, cwd=None):
        r = subprocess.run(['git', '-C', cwd or self.hub, *a], capture_output=True, text=True, env=self.env)
        if r.returncode:
            raise AssertionError(r.stderr)
        return r.stdout.strip()

    def files(self, d, root=None):
        for rel, text in d.items():
            p = os.path.join(root or self.hub, *rel.split('/'))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w', encoding='utf-8', newline='\n') as f:
                f.write(text)

    def commit_files(self, d, msg='change'):
        self.files(d)
        self.g('add', '-A')
        self.g('commit', '-q', '-m', msg)

    def run_update(self, *events, extra=()):
        r = subprocess.run([sys.executable, '-I', UPDATE, '--hub', self.hub, '--no-publish-wait', *extra, *events],
                           capture_output=True, text=True, encoding='utf-8', env=self.env)
        return r.returncode, r.stdout + r.stderr

    def ok(self, *events, extra=()):
        rc, out = self.run_update(*events, extra=extra)
        self.assertEqual(rc, 0, out)
        return out

    def queue(self):
        return slurp(self.hub, '.claude', 'queue.md')

    def section(self, title):
        q = self.queue()
        m = re.search(r'^## ' + re.escape(title) + r'.*?(?=^## |\Z)', q, re.M | re.S)
        self.assertIsNotNone(m, f'no section {title}')
        return m.group(0)

    def row(self, rid):
        for l in self.queue().splitlines():
            cells = [c.strip() for c in l.strip().strip('|').split('|')]
            if l.startswith('|') and len(cells) > 2 and cells[2] == rid:
                return cells
        return None

    def check_clean(self):
        r = subprocess.run([sys.executable, '-I', CHECK, '--hub', self.hub], capture_output=True, text=True,
                           encoding='utf-8', env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def committed_clean(self):
        self.assertEqual(self.g('status', '--porcelain'), '')
        self.check_clean()

    def last_msg(self):
        return self.g('log', '-1', '--format=%B')


class Events(Fixture):
    # 1. go / group handed out
    def test_go_from_backlog(self):
        self.ok('go ps OFA-F-12 grp=3 release=20 tier=component')
        r = self.row('OFA-F-12')
        self.assertEqual(r[0], '>>')
        self.assertEqual(r[1], '3')
        self.assertTrue(r[3].startswith('UAT 20: twelve'))
        self.assertEqual(r[5], f'ps / go given (hub {DM}); tier: component')
        main_table = self.section('Ps').split('### Backlog')[0]
        self.assertIn('OFA-F-12', main_table)
        self.assertNotIn('OFA-F-12', self.section('Ps').split('### Backlog')[1])
        self.assertRegex(self.section('Release plan'), r'(?m)^\d+\. ps \(hub ' + DM + r'\): OFA-F-12 twelve')
        self.assertIn('pointer: group 1/3: OFA-F-10, OFA-F-12', self.queue())
        self.assertIn('queue, go ps OFA-F-12', self.last_msg())
        self.committed_clean()

    def test_ready_group(self):
        self.ok('ready ps OFA-F-12,OFA-F-13 grp=2 release="UAT 20"')
        self.assertEqual(self.row('OFA-F-13')[0], 'ready')
        self.assertIn(f'ps / ready, group 2 (hub {DM}); tier: affected', self.row('OFA-F-13')[5])
        self.committed_clean()

    def test_go_new_row_needs_item(self):
        rc, out = self.run_update('go ps OFA-F-99 grp=1')
        self.assertEqual(rc, 2)
        self.assertIn('raise it first', out)

    # 2. stage changes
    def test_building_falls_back_to_go_given(self):
        out = self.ok('building ps OFA-F-10')
        self.assertEqual(self.row('OFA-F-10')[5], f'ps / go given (hub {DM}); tier: affected')
        self.assertIn('nothing in the checkout yet', out)
        self.committed_clean()

    def test_building_kept_with_work_in_checkout(self):
        self.files({'apps/ps/new.ts': 'x\n'}, root=os.path.join(self.tmp, 'ps'))
        self.ok('building ps OFA-F-10 since=10:05')
        self.assertEqual(self.row('OFA-F-10')[5], 'ps / building since 10:05; tier: affected')
        self.assertIn('pointer: group 1: OFA-F-10 building since 10:05', self.queue())

    def test_review_gate_integration(self):
        self.files({'apps/ps/new.ts': 'x\n'}, root=os.path.join(self.tmp, 'ps'))
        self.ok('review ps OFA-F-10 since=11:00')
        self.assertTrue(self.row('OFA-F-10')[5].startswith('ps / in review since 11:00'))
        self.ok('gate ps OFA-F-10')
        self.assertTrue(self.row('OFA-F-10')[5].startswith('ps / gate passed'))
        self.ok('integration ps since=12:00')  # the ">>" rows when no IDs are given
        self.assertEqual(self.row('OFA-F-10')[5], 'ps / Integration since 12:00 (affected)')

    def test_built_needs_sha(self):
        rc, out = self.run_update('built ps OFA-F-10')
        self.assertEqual(rc, 2)
        co = os.path.join(self.tmp, 'ps')
        self.files({'apps/ps/new.ts': 'x\n'}, root=co)
        self.g('add', '-A', cwd=co)
        self.g('commit', '-q', '-m', 'w', cwd=co)
        sha = self.g('rev-parse', '--short', 'HEAD', cwd=co)
        self.ok(f'built ps OFA-F-10 sha={sha}')
        self.assertTrue(self.row('OFA-F-10')[5].startswith(f'ps / built, waiting merge {sha}'))

    # 3. merged
    def test_merged(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(
            [('OFA-F-10', 3, 'Done 2026-12-07')] + PS_ROWS[1:])})
        self.ok('merged ps OFA-F-10 sha=deadbee')
        q = self.queue()
        self.assertIsNone(self.row('OFA-F-10'))
        self.assertRegex(q, r'On main: SHELL-F-3 old thing \(abc1234\); OFA-F-10 ten \(deadbee\)\.')
        self.assertNotRegex(q, r'(?m)^1\. ps .*OFA-F-10')
        self.assertIn('2. Check the email wall.', q)                         # "once OFA-F-10 is on main" gone
        self.assertEqual(self.row('OFA-F-11')[5], 'ps / ready, group 2')    # "waits on OFA-F-10" gone
        self.assertIn('pointer: ready: group 2 (OFA-F-11)', q)
        self.committed_clean()

    # 4. merge blocked
    def test_blocked(self):
        self.ok('blocked ps reason=conflict detail="apps/ps/a.ts"')
        self.assertIn('; merge blocked: CONFLICT (apps/ps/a.ts))', self.queue())
        self.ok('blocked ps reason=dirty')
        self.assertIn('merge blocked: DIRTY OVERLAP)', self.queue())

    # 5. raised / split / resized / renumbered / withdrawn / closed
    def test_raise_size_from_pmbook(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(PS_ROWS + [('OFA-F-14', 8, 'Open')])})
        out = self.ok('raise ps OFA-F-14 item="fourteen" size=3')
        r = self.row('OFA-F-14')
        self.assertEqual((r[1], r[3], r[4]), ('X', 'Later: fourteen', '8'))
        self.assertIn('PMBook wins', out)
        self.assertIn('OFA-F-14', self.section('Ps').split('### Backlog')[1])
        self.committed_clean()

    def test_raise_unknown_size(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(PS_ROWS + [('OFA-F-15', '??', 'Open')])})
        self.ok('raise ps OFA-F-15 item="fifteen"')
        self.assertEqual(self.row('OFA-F-15')[4], '??')

    def test_raise_into_release(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(PS_ROWS + [('OFA-F-16', 2, 'Open')])})
        self.ok('raise ps OFA-F-16 item="sixteen" release=20 grp=3')
        self.assertIn('OFA-F-16 sixteen', self.section('Release plan'))
        self.assertNotIn('OFA-F-16', self.section('Ps').split('### Backlog')[1])
        self.committed_clean()

    def test_split(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(
            [PS_ROWS[0], ('OFA-F-11', 5, 'Split into OFA-F-20, OFA-F-21')] + PS_ROWS[2:] +
            [('OFA-F-20', 2, 'Open'), ('OFA-F-21', 3, 'Open')])})
        self.ok('split OFA-F-11 into=OFA-F-20,OFA-F-21 item:OFA-F-21="the second half"')
        self.assertIsNone(self.row('OFA-F-11'))
        self.assertEqual(self.row('OFA-F-20')[4], '2')
        self.assertEqual(self.row('OFA-F-21')[3], 'UAT 20: the second half')
        self.assertIn('OFA-F-20, OFA-F-21', self.section('Release plan'))
        self.committed_clean()

    def test_resize(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(PS_ROWS[:2] + [('OFA-F-12', 5, 'Open')] +
                                                                  PS_ROWS[3:])})
        self.ok('resize OFA-F-12')
        self.assertEqual(self.row('OFA-F-12')[4], '5')
        self.committed_clean()

    def test_renumber(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(PS_ROWS[:3] + [('OFA-F-13', 1, 'Moved to OFA-F-30'),
                                                                                ('OFA-F-30', 1, 'Open')])})
        self.ok('renumber OFA-F-13 to=OFA-F-30')
        self.assertIsNone(self.row('OFA-F-13'))
        self.assertIsNotNone(self.row('OFA-F-30'))
        self.committed_clean()

    def test_withdraw(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(PS_ROWS[:1] + [('OFA-F-11', 5, 'Withdrawn')] +
                                                                  PS_ROWS[2:])})
        self.ok('withdraw OFA-F-11')
        self.assertIsNone(self.row('OFA-F-11'))
        self.assertNotIn('OFA-F-11', self.section('Release plan'))
        self.committed_clean()

    def test_close_rel_row_in_leftovers_too(self):
        self.ok('close REL-001', extra=('--ruling', "REL-001 won't be done. Ruled by Muhammed. Items: REL-001."))
        self.assertIsNone(self.row('REL-001'))
        self.assertNotIn('REL-001', slurp(os.path.join(self.hub, 'docs', 'leftovers.md')))
        changed = self.g('show', '--name-only', '--format=', 'HEAD').split()
        self.assertEqual(sorted(changed), ['.claude/queue.md', 'docs/hub/rulings.md', 'docs/leftovers.md'])
        self.committed_clean()

    def test_raise_rel_with_leftovers_row(self):
        self.ok('raise go-live REL-002 item="the restore test" release=Later owner=Muhammed phase=Go-live size=2 '
                'public="One restore test"')
        lo = slurp(os.path.join(self.hub, 'docs', 'leftovers.md'))
        self.assertIn('| 2 | REL-002 | the restore test | 2 | Muhammed | Open |', lo)
        plan = json.loads(slurp(os.path.join(self.hub, 'docs', 'hub', 'status-plan.json')))
        self.assertEqual(plan['backlog']['items']['REL-002'], 'One restore test')
        self.committed_clean()

    # 6. moved between workers / releases
    def test_move_to_new_worker_section(self):
        self.ok('move OFA-F-11 to=ps2')
        q = self.queue()
        self.assertLess(q.index('## Ps ('), q.index('## Ps 2 ('))
        self.assertTrue(self.row('OFA-F-11')[5].startswith('ps2 / ready, group 2'))
        self.assertIn('OFA-F-11', self.section('Ps 2'))
        self.committed_clean()

    def test_retag_moves_block_and_drops_after_uat(self):
        self.commit_files({'.claude/queue.md': self.queue().replace(
            'ps / ready, group 2; waits on OFA-F-10', 'ps / ready, group 2; after UAT 20 sign-off')})
        self.ok('retag OFA-F-11 release="UAT 21"')
        r = self.row('OFA-F-11')
        self.assertTrue(r[3].startswith('UAT 21: eleven'))
        self.assertNotIn('after UAT', r[5])
        plan = self.section('Release plan')
        self.assertIn('**UAT 21**', plan)
        self.assertRegex(plan, r'\*\*UAT 21\*\*\n\d+\. ps \(hub ' + DM + r'\): OFA-F-11')
        self.assertNotRegex(plan.split('**UAT 21**')[0], r'OFA-F-11')
        self.committed_clean()

    def test_retag_released_uat_refused(self):
        rc, out = self.run_update('retag OFA-F-11 release=19')
        self.assertEqual(rc, 2)
        self.assertIn('already released', out)

    # 7. hold / unhold
    def test_hold_and_unhold(self):
        self.ok('hold OFA-F-11 reason="waits on Luke"')
        self.assertEqual(self.row('OFA-F-11')[0], 'held')
        self.assertEqual(self.row('OFA-F-11')[5], f'ps / held (hub {DM}): waits on Luke')
        self.ok('unhold OFA-F-11 reason="Luke answered"')
        self.assertEqual(self.row('OFA-F-11')[0], 'ready')
        self.assertIn('released from hold', self.row('OFA-F-11')[5])
        rc, _ = self.run_update('hold OFA-F-11')
        self.assertEqual(rc, 2)

    # 8. designer rows, hub items, go-live
    def test_design_rows(self):
        self.ok('design row=O106 item="master upload screen" for=ps')
        q = self.queue()
        self.assertLess(q.index('## Release plan'), q.index('## Designer rows'))
        self.assertLess(q.index('## Designer rows'), q.index('## Go-live'))
        self.assertIn('| O106 | master upload screen | ps | Open |', q)
        self.ok('design row=O106 state=done')
        self.assertNotIn('O106', self.queue())

    def test_hub_items(self):
        for removed in ('hub add text="Deploy UAT 20 tonight."', 'hub edit match="full run" text="x"'):
            rc, out = self.run_update(removed)
            self.assertEqual(rc, 2)
            self.assertIn('removed', out)
        self.ok('hub done match="full run"')
        self.assertNotIn('full run', self.section('Hub'))
        rc, out = self.run_update('hub done match="nothing like this"')
        self.assertEqual(rc, 2)

    def test_go_live_row(self):
        self.ok('hold go-live REL-001 reason="after the load test"')
        self.assertEqual(self.row('REL-001')[0], 'held')

    # 9. ruling in the same commit
    def test_ruling(self):
        self.ok('hold OFA-F-12 reason="speed round"', extra=('--ruling', 'Speed work waits. Items: OFA-F-12.'))
        log = slurp(os.path.join(self.hub, 'docs', 'hub', 'rulings.md'))
        self.assertRegex(log, r'- \d{4}-\d{2}-\d{2} \d{2}:\d{2}, hub: Speed work waits\. Items: OFA-F-12\.\n$')
        self.assertIn('docs/hub/rulings.md', self.g('show', '--name-only', '--format=', 'HEAD'))

    def test_several_events_one_commit(self):
        before = int(self.g('rev-list', '--count', 'HEAD'))
        self.ok('hold OFA-F-12 reason="x"', 'go ps OFA-F-13 grp=4 release=20', 'hub done match="full run"')
        self.assertEqual(int(self.g('rev-list', '--count', 'HEAD')), before + 1)
        self.committed_clean()


class Invariants(Fixture):
    # 1. reconcile, never append: queue_check's mechanical findings are fixed
    def test_reconcile_stale_row_goes_on_main(self):
        self.commit_files({'docs/shell/project-management.md': SHELL_PM.replace('| SHELL-F-1 | a | 3 | Open |',
                                                                              '| SHELL-F-1 | a | 3 | Done 2026-12-07 |')})
        self.ok('check')
        self.assertIsNone(self.row('SHELL-F-1'))
        self.assertIn('SHELL-F-1 a.', self.section('Release plan'))
        self.committed_clean()

    def test_reconcile_withdrawn_row_not_on_main(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(PS_ROWS[:3] + [('OFA-F-13', 1, 'Withdrawn')])})
        self.ok('check')
        self.assertIsNone(self.row('OFA-F-13'))
        self.assertNotIn('OFA-F-13', self.queue())

    def test_reconcile_size_and_stale_wait(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(PS_ROWS[:2] + [('OFA-F-12', 8, 'Open')] +
                                                                  PS_ROWS[3:]),
                           '.claude/queue.md': self.queue().replace('| Raised 07-12 |\n| | X | OFA-F-13',
                                                                    '| Raised 07-12; after UAT 19 |\n| | X | OFA-F-13')})
        self.ok('check')
        self.assertEqual(self.row('OFA-F-12')[4], '8')
        self.assertEqual(self.row('OFA-F-12')[5], 'Raised 07-12')
        self.committed_clean()

    def test_reconcile_plan_id_on_main(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm([('OFA-F-10', 3, 'Done 2026-12-07')] +
                                                                  PS_ROWS[1:])})
        self.ok('check')
        self.assertRegex(self.section('Release plan'), r'On main: .*OFA-F-10')
        self.assertNotRegex(self.section('Release plan'), r'(?m)^1\. .*OFA-F-10')

    def test_unfixable_finding_writes_nothing(self):
        self.commit_files({'docs/ps/project-management.md': ps_pm(PS_ROWS + [('OFA-F-40', 1, 'Open')])})
        head = self.g('rev-parse', 'HEAD')
        rc, out = self.run_update('hold OFA-F-12 reason="x"')
        self.assertEqual(rc, 1)
        self.assertIn('UNQUEUED', out)
        self.assertEqual(self.g('status', '--porcelain'), '')
        self.assertEqual(self.g('rev-parse', 'HEAD'), head)

    # 2. forward view only
    def test_done_lines_removed(self):
        self.commit_files({'.claude/queue.md': self.queue().replace('2. Check the email wall',
                                                                    '2. Done 07-12: a thing.\n3. Check the email wall')})
        self.ok('check')
        self.assertNotIn('Done 07-12', self.queue())

    # 3. section order
    def test_section_order(self):
        q = self.queue()
        shell = self.section('Shell')
        q = q.replace(shell, '')
        q = q.replace('## Hub', shell + '## Hub')
        self.commit_files({'.claude/queue.md': q})
        self.ok('check')
        titles = re.findall(r'^## (\w[\w -]*)', self.queue(), re.M)
        self.assertEqual([t.split(' (')[0].strip() for t in titles], ['Hub', 'Release plan', 'Go-live', 'Shell', 'Ps'])

    # 4. Updated: from the clock, matching the commit
    def test_updated_stamp(self):
        self.ok('hold OFA-F-12 reason="x"')
        stamp = re.search(r'^Updated: (.+)$', self.queue(), re.M).group(1)
        commit = dt.datetime.fromisoformat(self.g('log', '-1', '--format=%cI')).strftime('%Y-%m-%d %H:%M')
        self.assertEqual(stamp, commit)

    # 6. owners
    def test_bad_owner_refused(self):
        rc, out = self.run_update('owner REL-001 owner="compliance (worker), Muhammed runs first"')
        self.assertEqual(rc, 1)
        self.assertIn('OWNER', out)
        self.assertEqual(self.g('status', '--porcelain'), '')

    def test_missing_public_wording_refused(self):
        rc, out = self.run_update('raise go-live REL-003 item="x" owner=hub phase=Go-live size=1')
        self.assertEqual(rc, 1)
        self.assertIn('WORDING', out)

    # 7. commit by path, refuse during a merge
    def test_commit_by_path_only(self):
        self.files({'apps/shell/a.txt': 'someone else\n'})
        self.ok('hold OFA-F-12 reason="x"')
        self.assertEqual(self.g('status', '--porcelain'), 'M apps/shell/a.txt')
        self.assertEqual(self.g('show', '--name-only', '--format=', 'HEAD'), '.claude/queue.md')

    def test_trailers(self):
        self.ok('hold OFA-F-12 reason="x"', extra=('--trailer', 'Co-Authored-By: X <x@example.com>'))
        self.assertIn('Co-Authored-By: X <x@example.com>', self.last_msg())

    def test_refuse_during_merge(self):
        gd = self.g('rev-parse', '--absolute-git-dir')
        put(os.path.join(gd, 'MERGE_HEAD'), self.g('rev-parse', 'HEAD') + '\n')
        rc, out = self.run_update('hold OFA-F-12 reason="x"')
        self.assertEqual(rc, 3)
        self.assertIn('Retry after the merge', out)

    def test_refuse_wrong_branch(self):
        self.g('checkout', '-q', '-b', 'side')
        rc, _ = self.run_update('check')
        self.assertEqual(rc, 3)

    # 8. one writer at a time
    def test_lock(self):
        gd = self.g('rev-parse', '--absolute-git-dir')
        put(os.path.join(gd, 'queue-update.lock'), '999 10:00:00')
        rc, out = self.run_update('check', extra=('--lock-wait', '1'))
        self.assertEqual(rc, 3)
        self.assertIn('another queue update', out)
        old = time.time() - 3600
        os.utime(os.path.join(gd, 'queue-update.lock'), (old, old))  # a dead writer's lock is taken over
        out = self.ok('check', extra=('--lock-wait', '1'))
        self.assertIn('no change', out)

    # 10. never touch other sessions' dirty files
    def test_dirty_queue_refused(self):
        self.files({'.claude/queue.md': self.queue() + '\nhand edit\n'})
        rc, out = self.run_update('check')
        self.assertEqual(rc, 3)
        self.assertTrue(self.queue().endswith('hand edit\n'))

    def test_dirty_rulings_refused(self):
        self.files({'docs/hub/rulings.md': '# Hub rulings log\n\nanother session\n'})
        rc, out = self.run_update('check', extra=('--ruling', 'x'))
        self.assertEqual(rc, 3)
        self.assertIn('another session', slurp(os.path.join(self.hub, 'docs', 'hub', 'rulings.md')))

    # 11. dry run
    def test_dry_run(self):
        head = self.g('rev-parse', 'HEAD')
        q = self.queue()
        rc, out = self.run_update('hold OFA-F-12 reason="x"', extra=('--dry-run',))
        self.assertEqual(rc, 0, out)
        self.assertIn('+| held | X | OFA-F-12', out)
        self.assertIn('dry run: nothing written', out)
        self.assertEqual(self.queue(), q)
        self.assertEqual(self.g('rev-parse', 'HEAD'), head)


class Publish(Fixture):
    # 9. after the commit: a failed publish is shown, and re-run when the queue is not the cause
    def setUp(self):
        super().setUp()
        self.gd = self.g('rev-parse', '--absolute-git-dir')
        with open(os.path.join(self.gd, 'hooks', 'post-commit'), 'w') as f:
            f.write('#!/bin/sh\n# status_hooks (fixture)\nexit 0\n')
        self.cfg = dict(HUB_JSON, status={'repo': '../status'})
        self.marker = os.path.join(self.gd, 'status-autopublish.failed')

    def test_failure_rerun(self):
        sha = self.g('rev-parse', '--short', 'HEAD')
        with open(os.path.join(self.gd, 'status-autopublish.log'), 'w') as f:
            f.write(f'10:00:00 hook for {sha} (pid 1): x\npublish exit 1\n')
        put(self.marker, '2026-12-07 10:00 auto: exit 1\nowner "x" has no public name\n')

        class FakeProc:
            def __init__(s, cmd, **k):
                s.cmd = cmd
                os.remove(self.marker)

            def wait(s, timeout=None):
                return 0
        with mock.patch.object(qu, 'spawn', FakeProc):
            rc = qu.follow_publish(self.hub, self.cfg, sha, 5)
        self.assertEqual(rc, 0)

    def test_failure_shown_when_rerun_fails(self):
        sha = self.g('rev-parse', '--short', 'HEAD')
        with open(os.path.join(self.gd, 'status-autopublish.log'), 'w') as f:
            f.write(f'10:00:00 hook for {sha} (pid 1): x\npublish exit 1\n')
        put(self.marker, '2026-12-07 10:00 auto: exit 1\nboom\n')

        class FakeProc:
            def __init__(s, cmd, **k):
                pass

            def wait(s, timeout=None):
                return 1
        with mock.patch.object(qu, 'spawn', FakeProc), mock.patch('sys.stdout') as out:
            rc = qu.follow_publish(self.hub, self.cfg, sha, 5)
        self.assertEqual(rc, 4)
        self.assertIn('STILL NOT PUBLISHED', ''.join(str(c) for c in out.write.call_args_list))

    def test_success(self):
        sha = self.g('rev-parse', '--short', 'HEAD')
        with open(os.path.join(self.gd, 'status-autopublish.log'), 'w') as f:
            f.write(f'10:00:00 hook for {sha} (pid 1): x\npublish exit 0\n')
        self.assertEqual(qu.follow_publish(self.hub, self.cfg, sha, 5), 0)


class Text(unittest.TestCase):
    def test_cut_id(self):
        self.assertEqual(qu.cut_id('7. plan: OFA-F-355 email wall, OFA-F-353 Outbox (ps); OFA-F-359 scan', 'OFA-F-353')[0],
                         '7. plan: OFA-F-355 email wall (ps); OFA-F-359 scan')
        self.assertEqual(qu.cut_id('x: OFA-B-469, B-473, B-485', 'OFA-B-473')[0], 'x: OFA-B-469, B-485')

    def test_clear_waits(self):
        self.assertEqual(qu.clear_waits('On hold; after OFA-F-319; the rest', 'OFA-F-319'), 'On hold; the rest')
        self.assertEqual(qu.clear_waits('Check it once OFA-F-10 is on main.', 'OFA-F-10'), 'Check it.')


if __name__ == '__main__':
    unittest.main()
