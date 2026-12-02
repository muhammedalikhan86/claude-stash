"""Add a release to the status site's deploy log, in the same turn as the release (plugin-orchestrator-hub).

usage:
    python -I status_release.py --hub <hub checkout> --html <changelog draft.html>
                                [--name "UAT 12 deployment"] [--from 2026-12-02T15:40] [--dry-run]

The hub writes only the changelog wording (one HTML page, in business words). This script does the rest:

  1. copies the page into the status repo as <dir>/<date>-<slug>-<n>.html (n = the next number there);
  2. prints it to <same name>.pdf with headless Edge or Chrome;
  3. adds {"name", "from", "html", "pdf"} to the "releases" list of the notes file;
  4. commits the page and the PDF (by path), then publishes the status site (hub.json `status.publish`,
     or the skill's patcher) under the status hooks' lock, which commits the notes file;
  5. runs status_push.py, which pushes only when hub.json's push.statusRepo schedule allows.

--name defaults to the next "UAT <k> deployment" after the last row; --from defaults to now, machine
clock, as YYYY-MM-DDTHH:MM. A name already in the log is refused. Ends with one line the hub copies into
its release report: "DEPLOY LOG UPDATED: ..." or "DEPLOY LOG NOT UPDATED: <why>" (exit 1).

hub.json `status.deployLog` (all optional): {"notes": "uat-notes.json", "dir": "changelogs",
"slug": "test-site-update", "name": "UAT {k} deployment"}.
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import status_hooks as sh  # noqa: E402

BROWSERS = [
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
]


def fail(why):
    print(f'DEPLOY LOG NOT UPDATED: {why}')
    sys.exit(1)


def arg(a, flag, default=None):
    return a[a.index(flag) + 1] if flag in a else default


def browser():
    for p in BROWSERS:
        if os.path.exists(p):
            return p
    for n in ('msedge', 'chrome', 'chromium', 'google-chrome'):
        p = shutil.which(n)
        if p:
            return p
    return None


def git(repo, *a):
    return subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, encoding='utf-8')


def main():
    a = sys.argv[1:]
    hub, draft = arg(a, '--hub'), arg(a, '--html')
    if not hub or not draft:
        sys.exit(__doc__)
    hub = os.path.abspath(hub)
    dry = '--dry-run' in a
    cfg = sh.load(hub)
    st = cfg.get('status') or {}
    if not st.get('repo'):
        fail('hub.json has no status.repo')
    repo = os.path.normpath(os.path.join(hub, st['repo']))
    dl = st.get('deployLog') or {}
    notes_rel = dl.get('notes', 'uat-notes.json')
    folder = dl.get('dir', 'changelogs')
    slug = dl.get('slug', 'test-site-update')
    name_fmt = dl.get('name', 'UAT {k} deployment')
    if not os.path.isfile(draft):
        fail(f'no changelog page at {draft}')

    notes_path = os.path.join(repo, notes_rel)
    with open(notes_path, encoding='utf-8') as f:
        notes = json.load(f)
    rows = notes.setdefault('releases', [])
    now = dt.datetime.now()

    name = arg(a, '--name')
    if not name:
        ks = [int(m.group(1)) for r in rows for m in [re.search(r'(\d+)', r.get('name', ''))] if m]
        name = name_fmt.format(k=max(ks, default=0) + 1)
    if any(r.get('name') == name for r in rows):
        fail(f'"{name}" is already in {notes_rel}')
    when = arg(a, '--from', f'{now:%Y-%m-%dT%H:%M}')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}(T\d{2}:\d{2})?', when):
        fail(f'--from must be YYYY-MM-DD or YYYY-MM-DDTHH:MM, not {when}')

    os.makedirs(os.path.join(repo, folder), exist_ok=True)
    pat = re.compile(rf'^\d{{4}}-\d{{2}}-\d{{2}}-{re.escape(slug)}(?:-(\d+))?\.html$')
    ns = [int(m.group(1) or 1) for x in os.listdir(os.path.join(repo, folder)) for m in [pat.match(x)] if m]
    n = max(ns, default=0) + 1
    base = f'{folder}/{when[:10]}-{slug}-{n}'
    html_rel, pdf_rel = base + '.html', base + '.pdf'
    row = {'name': name, 'from': when, 'html': html_rel, 'pdf': pdf_rel}
    print(f'row: {json.dumps(row)}')
    if dry:
        print('dry run: nothing written')
        return

    exe = browser()
    if not exe:
        fail('no Edge or Chrome found to print the PDF')
    html_abs = os.path.join(repo, *html_rel.split('/'))
    pdf_abs = os.path.join(repo, *pdf_rel.split('/'))
    shutil.copyfile(draft, html_abs)
    r = subprocess.run([exe, '--headless=new', '--disable-gpu', '--no-pdf-header-footer',
                        f'--print-to-pdf={pdf_abs}', 'file:///' + html_abs.replace('\\', '/')],
                       capture_output=True, text=True, timeout=120)
    if not os.path.isfile(pdf_abs) or os.path.getsize(pdf_abs) < 1000:
        fail(f'the PDF was not made ({r.returncode}): {(r.stderr or r.stdout).strip()[-300:]}')

    rows.append(row)
    with open(notes_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(json.dumps(notes, indent=2, ensure_ascii=False) + '\n')

    short = name.replace(' deployment', '')
    c = git(repo, 'commit', '-q', '-m', f'changelogs: {slug.replace("-", " ")} {n} ({short}), {when[:10]}',
            '--', html_rel, pdf_rel) if not git(repo, 'add', '--', html_rel, pdf_rel).returncode else None
    if c is None or c.returncode:
        fail(f'could not commit the changelog page: {(c.stderr if c else "git add failed").strip()}')

    with sh.Lock(os.path.join(sh.git_dir(hub), 'status-autopublish.lock')):
        code, out = sh.build(hub, cfg, f'deploy log: {name}', now)
    if code:
        print(out.strip()[-1500:])
        fail(f'the publish failed; the page and PDF are committed, the row is in {notes_rel} uncommitted')
    if git(repo, 'status', '--porcelain', '--', notes_rel).stdout.strip():
        c = git(repo, 'commit', '-q', '-m', f'deploy log: {name}', '--', notes_rel)
        if c.returncode:
            fail(f'could not commit {notes_rel}: {c.stderr.strip()}')
    head = git(repo, 'log', '-1', '--format=%h').stdout.strip()
    p = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'status_push.py'), '--hub', hub],
                       capture_output=True, text=True, encoding='utf-8')
    push = (p.stdout + p.stderr).strip().splitlines()
    print(f'DEPLOY LOG UPDATED: {name} from {when}, {html_rel} + .pdf, status repo {head}; '
          f'push: {push[-1] if push else "no output"}')


if __name__ == '__main__':
    main()
