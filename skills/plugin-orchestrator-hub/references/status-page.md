# The status page

`status.repo`/`status.file` is a JSON file that a static page renders. The hub patches it **in place**,
numbers only, and never regenerates it (a regenerate loses the stakeholder wording other people wrote).
Components in `status.excludeComponents` stay out of every figure.

**The PMBook is the only source of sizes.** Every item is sized and has its PMBook row the moment it is
raised (the orchestrator's *Sized and on the PMBook the moment it is raised*), so the page is counted
from the PMBooks, never from numbers in a worker's message.

## "Update the status" means all of it

"Update the status", and every worker merge, means every one of these, in one go:

1. **Live check**: each checkout's live state (log, status, PMBook) first.
2. **Hub queue**: the queue file (`SKILL.md` §Queue file) matches what the workers were told, and is
   committed on main.
3. **Status site**: rebuilt and committed in the status repo, locally. The status hooks do this by
   themselves after every commit or merge on main that touches the queue file or a PMBook (§The status
   hooks); "update the status" by hand is `python -I scripts/status_hooks.py run --hub <hub checkout>
   --force`.
4. **No push here.** Pushing follows the schedule (§Pushing), never this list.

**One rule for the queue copy:** the status hooks own the status repo's copy of the queue file
(`queue.md`). The hub never copies it by hand, and nothing else writes it. A project note that says
otherwise is out of date: fix the note.

**Page layout** (fixed 2026-11-26): no Now section; the Hub section first; separate UAT and Prod tabs;
a User Acceptance Testing bucket for items built and waiting on the business to accept them. The patch
keeps this shape; it never adds a Now section back.

## When

After every merge to main that moves a PMBook (items raised, resized, done or fixed, withdrawn), and when
the user asks for a recount. Do not batch to the end of the day. The count follows main: an item raised
on a worker branch counts once that branch merges.

## The patch

`python -I <patcher> --hub <hub checkout> <YYYY-MM-DD> "<log line in plain words>" [<cross-check spec> ...]`

`<patcher>` is this skill's `scripts/status_patch.py` when `status.patcher` is `skill`, else that path.
It counts each component (`statusName`, not excluded) from its PMBooks on `hub.mainBranch`
(`components[].statusPmbooks`, else `pmbook`, plus each one's closed tranches under `archive/*/`) with
`scripts/pmbook_points.py`: done points, open points, open items. It writes those numbers, and the
change in done points since the last patch feeds the velocity series and rates.

1. **Cross-check (optional).** A spec the hub expected, `"<statusName>:<done>:<remaining>:<total>:<items>"`
   (e.g. a merged group of n points: `n:-n:0:-k`), changes nothing; a disagreement prints `CROSS-CHECK`.
   The PMBook wins. Look at why (an unsized row, a wrong Status), and fix the PMBook, not the page.
2. **Unsized rows** are printed every run (`unsizedOpen`, `unsizedDone`, `uncounted`). An open one
   breaks the size-when-raised rule: send it to its worker to size. A done one is sized at its next
   Finalization (retrospective).
3. **`--dry-run`** prints the counts and writes nothing. **`--rebase`** writes the counts without moving
   the series or rates: the first PMBook-counted patch on a page that was kept by hand, or a recount
   the user asked for. **`--status <file>`** patches a copy instead.
4. A page with no PMBooks behind it can still take hand deltas (the legacy form in the script's usage).
5. **Found during build.** Engineering-only items (test speed-ups, test kits, tooling: no change a
   business user sees) are not product work. Tag the row `[engineering]` in its title cell when it is
   raised (or the first time the hub sees one untagged). The patcher keeps tagged rows out of every
   product figure and the forecast, and writes them as each component's `foundDuringBuild` and the
   page's top-level `foundDuringBuild` (`pointsDone`, `pointsRemaining`, `pointsTotal`, `itemsDone`,
   `itemsRemaining`). The page shows them as a separate "found during build" line. After tagging or
   untagging rows, patch with `--rebase` (a `NOTE: done points fell` line says when one is due).

Try `python -I scripts/pmbook_points.py <hub checkout>` to see the counts and the unsized rows alone.

The hooks run the patch for you (§The status hooks); run it by hand only for a `--dry-run`, a
`--rebase` or a cross-check.

## The status hooks

`scripts/status_hooks.py install --hub <hub checkout>` writes `post-commit` and `post-merge` in the hub
checkout (start-up runs it every time; it rewrites only its own hooks and keeps any other hook as
`<name>.local`, still run first). After a commit or merge on `hub.mainBranch` that touches a path in
`status.refreshPaths` (default: the queue file and every PMBook), the hook runs in the background, so
the commit returns at once, and logs to `<hub>/.git/status-autopublish.log`:

1. `status.publish` set → that command, in the status repo (a project's own builder, e.g.
   `python -I scripts/publish-status.py "{log}" --hub "{hub}" --patcher-dir "{scripts}"`).
2. Not set → the patch above, then the queue file copied over the status repo's `queue.md`, then a commit
   of both by path.

Either way it commits locally and **never pushes**. The hook finds the skill under
`$CLAUDE_CONFIG_DIR` (else `~/.claude`), so it follows an account switch; it falls back to the folder it
was installed from. Look in the log when the page looks stale.

## Always on

`status.localServe` (`{ "port": 8791, "noCache": true }`, `root` defaults to `status.repo`) keeps one
local copy of the site on a fixed port:

1. `scripts/status_serve.py ensure` at start-up and on every heartbeat: starts `npx -y http-server
   <root> -p <port> -s -c-1` in the background when the port is down, and stops any other http-server
   serving the same root on another port. A server someone started by hand with a relative root (`.`)
   cannot be matched, so it is never stopped: `status_serve.py status` lists it, and the hub tells the
   user once which PID to close.
2. `scripts/status_serve.py install-logon`, once per machine (Windows): a Startup-folder `.cmd` that
   starts the same server at logon.
3. The site is only as fresh as the files on disk; `-c-1` stops the browser caching them. A stale page
   means the hook did not run: read its log.

## Pushing

Each push may be a deploy somewhere (a hosted page with a daily deploy cap), so status commits stay local
and the hub pushes only by `python -I scripts/status_push.py --hub <hub checkout> [--asked]`. It reads
`push.statusRepo` (`references/config.md`) and pushes when one of these holds, else prints "held":

1. the local time is inside `afterHours` (or it is a weekend and `weekends` is true): the heartbeat runs
   it on every pass;
2. the user said to push (`--asked`) and `onRequest` is true;
3. `hourly` is true: an hourly timer runs it (`references/timers.md` §Other timers).

The hub never asks the user whether to push the status repo.

## What the file must hold

The patcher expects: `components[]` (`name`, `pointsDone`, `pointsRemaining`, `pointsTotal`,
`itemsRemaining`), `velocity` (`series[]`, `wholePeriodWorkingDays`, `pointsPerWorkingDay`,
`pointsPerWorkingDayWholePeriod`), `forecast` (`perComponent{}` with `rateLast10`, `rateWhole`, and
`overall`), and optionally `milestones[]`, `phases[]`, `log[]`. It stamps `updatedAt`, appends a `log`
entry each run, and writes `foundDuringBuild` (step 5); the page must render that line itself. A file without that shape needs its own patcher (`status.patcher`).
