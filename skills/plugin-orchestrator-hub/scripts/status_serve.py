"""Keep exactly one local copy of the status site running, on a fixed port (plugin-orchestrator-hub).

usage:
    python -I status_serve.py ensure --hub <hub checkout>          start it if the port is down; stop duplicates
    python -I status_serve.py install-logon --hub <hub checkout>   Windows: start it at every logon
    python -I status_serve.py status --hub <hub checkout>          print what is running, change nothing

Reads hub.json `status.localServe`: {"port": 8791, "root": "<folder>", "noCache": true}. `root` is relative
to the hub checkout and defaults to `status.repo`. No `localServe` → nothing to do.

ensure: if nothing listens on the port, starts `npx -y http-server <root> -p <port> -s [-c-1]` in the
background, detached from this process. Any other http-server serving the same root on another port is
stopped (two copies of one site drift apart). Only a server started with an absolute root can be
matched, so this script always starts with one; a server started by hand with a relative root (`.`) is
never matched or stopped, only listed by `status`. A process on the port that is not this site's
http-server is left alone and reported.

install-logon writes <Startup folder>/<project>-status-<port>.cmd, which runs the same command minimised.
Run it once per machine; it overwrites only its own file.
"""
import json
import os
import re
import socket
import subprocess
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass

WIN = os.name == 'nt'


def conf(hub):
    with open(os.path.join(hub, '.claude', 'hub.json'), encoding='utf-8') as f:
        cfg = json.load(f)
    st = cfg.get('status', {})
    ls = st.get('localServe')
    if not ls:
        sys.exit('hub.json has no status.localServe; nothing to serve')
    root = os.path.normpath(os.path.join(hub, ls.get('root') or st.get('repo') or '.'))
    return cfg.get('project', 'project'), int(ls['port']), root, ls.get('noCache', True)


def args_for(port, root, nocache):
    return ['-y', 'http-server', root, '-p', str(port), '-s'] + (['-c-1'] if nocache else [])


def listening(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(('127.0.0.1', port)) == 0


def servers():
    """(pid, root, port) for every running http-server."""
    if WIN:
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | "
              "Where-Object { $_.CommandLine -match 'http-server' } | "
              "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }")
        out = subprocess.run(['powershell', '-NoProfile', '-Command', ps], capture_output=True, text=True).stdout
    else:
        out = subprocess.run(['ps', '-eo', 'pid=,args='], capture_output=True, text=True).stdout
        out = '\n'.join(l.strip().replace(' ', '\t', 1) for l in out.splitlines() if 'http-server' in l)
    found = []
    for line in out.splitlines():
        pid, _, cmd = line.partition('\t')
        m = re.search(r'http-server[^"\s]*"?\s+"?([^"]+?)"?\s+(?:.*\s)?-p\s+(\d+)', cmd)
        if m and pid.strip().isdigit():
            r = m.group(1)
            # A relative root depends on the cwd it was started in, which the process list does not show:
            # keep it as None (unknown), so it is never taken for this site or stopped.
            r = os.path.normcase(os.path.normpath(r)) if os.path.isabs(r) else None
            found.append((int(pid), r, int(m.group(2))))
    return found


def stop(pid):
    if WIN:
        subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True)
    else:
        subprocess.run(['kill', str(pid)], capture_output=True)


def ensure(hub):
    _, port, root, nocache = conf(hub)
    mine = os.path.normcase(root)
    for pid, r, p in servers():
        if r == mine and p != port:
            stop(pid)
            print(f'stopped a second copy of the site on port {p} (pid {pid})')
    if listening(port):
        ours = any(r == mine and p == port for _, r, p in servers())
        print(f'http://localhost:{port} is up' + ('' if ours else
              ' (started by hand or with a relative root, so its folder is not confirmed; left alone)'))
        return
    npx = 'npx.cmd' if WIN else 'npx'
    flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if WIN else 0
    subprocess.Popen([npx] + args_for(port, root, nocache), cwd=root, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
                     start_new_session=not WIN)
    print(f'started http://localhost:{port} serving {root}')


def install_logon(hub):
    project, port, root, nocache = conf(hub)
    if not WIN:
        sys.exit('install-logon is Windows only; add `npx ' + ' '.join(args_for(port, root, nocache))
                 + '` to your login items by hand')
    folder = os.path.join(os.environ['APPDATA'], r'Microsoft\Windows\Start Menu\Programs\Startup')
    path = os.path.join(folder, f'{project}-status-{port}.cmd')
    cmd = 'npx ' + ' '.join(f'"{a}"' if ' ' in a or a == root else a for a in args_for(port, root, nocache))
    with open(path, 'w', encoding='utf-8', newline='\r\n') as f:
        f.write(f'@echo off\r\nrem plugin-orchestrator-hub: the status site on a fixed port (status_serve.py)\r\n'
                f'start "status-{port}" /min cmd /c {cmd}\r\n')
    print(f'wrote {path}')


def main():
    a = sys.argv[1:]
    if not a or a[0] not in ('ensure', 'install-logon', 'status') or '--hub' not in a:
        sys.exit(__doc__)
    hub = os.path.abspath(a[a.index('--hub') + 1])
    if a[0] == 'ensure':
        ensure(hub)
    elif a[0] == 'install-logon':
        install_logon(hub)
    else:
        _, port, root, _ = conf(hub)
        print(f'port {port}: {"up" if listening(port) else "down"}; site root {root}')
        for pid, r, p in servers():
            print(f'  http-server pid {pid} port {p} root {r or "(relative, unknown)"}')


if __name__ == '__main__':
    main()
