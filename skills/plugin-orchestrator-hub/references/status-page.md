# The status page

`status.repo`/`status.file` is a JSON file that a static page renders. The hub patches it **in place**,
numbers only, and never regenerates it (a regenerate loses the stakeholder wording other people wrote).
Components in `status.excludeComponents` stay out of every figure.

**The PMBook is the only source of sizes.** Every item is sized and has its PMBook row the moment it is
raised (the orchestrator's *Sized and on the PMBook the moment it is raised*), so the page is counted
from the PMBooks, never from numbers in a worker's message.

## Three records, three jobs

| Record | Holds | Kept by |
|---|---|---|
| PMBook | The detail: every item, its size and its state. An item is marked done here when it is done | The worker's orchestrator |
| Queue file | Current and future work only: what each worker is on and what comes next | The hub |
| Status page | The completed picture, bird's eye: counts, velocity, forecast, log | The hub (built by the hooks) |

The hub never writes an item's state or size into the queue or the status page from memory or from a
worker's message. Both come from the PMBooks and the checkouts' live state, every time.

## "Update the status" is a complete pass

"Update the status" means the status page **and** the queue file, rebuilt as a whole from the PMBooks.
Never a surgical edit of the lines that seem to have moved: those leave the rest to go stale. Run it in
one background helper (Guardrail 6), briefed with these steps:

1. **Live state.** Each checkout's `git log`, `git status` and branch tip; each PMBook on main and on its
   worker's branch.
2. **Check the queue.** `python -I scripts/queue_check.py --hub <hub checkout>`. It compares every queue
   row with the PMBooks and lists STALE (done or withdrawn on main), BUILT (done on a branch, not
   merged), MISSING (in no PMBook), SIZE (differs) and UNQUEUED (open in a PMBook, no row).
3. **Rewrite the queue, top to bottom.** Read every line, not only the flagged ones: each worker's
   `pointer` from its live state; the `>>` marks; every row's size, plain-words item and status/depends-on
   cell checked against its PMBook row; STALE rows removed; BUILT rows say "waiting merge"; UNQUEUED items
   added (Grp `X` if not grouped yet); every `## Hub` and designer line still true, or gone; `Updated:`
   stamped. The PMBook wins every disagreement. A MISSING ID, or an UNQUEUED item that should not be
   done at all, goes to its owning worker to raise, close or withdraw in its PMBook; the hub never edits a
   worker's PMBook.
4. **Run the check again** until it reports nothing but BUILT. Commit the queue file by path on main.
5. **Status site.** The commit fires the status hooks, which rebuild the page from the PMBooks (§The
   status hooks). When nothing in the queue changed, `python -I scripts/status_hooks.py run --hub <hub
   checkout> --force`. Read the end of `.git/status-autopublish.log`: a failed build is reported, not
   hidden.
6. **Report** to the user in a few lines: what was stale and is now fixed, what went to which worker, and
   the new totals. No push here: pushing follows the schedule (§Pushing).

A worker merge runs steps 2-5 for the components the merge touched; the heartbeat runs step 2 and does
the full pass when it finds anything.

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
was installed from.

**It does not give up, and it does not fail quietly:**

1. **Waits for the queue.** A commit made while the queue file (or a `status.waitForClean` path) has
   uncommitted edits waits, up to 15 minutes, for that commit, then publishes the newest main. A lock
   keeps two publishes from running at once, and a commit already published is not built twice.
2. **Precheck, in the foreground.** When `status.precheck` is set (the builder's own checks, e.g. a dry
   run), the hook runs it before going to the background and prints "STATUS NOT PUBLISHED: <reason>" in
   the committer's terminal. `queue_check.py` runs the same precheck, so the hub sees it before the
   commit. The precheck must read the working files, uncommitted edits included.
3. **Failure marker.** A failed publish writes `.git/status-autopublish.failed` (when, which commit, the
   last lines of output); a good one deletes it. The skill's PostToolUse hook on Bash and PowerShell
   (`status_hooks.py alert`) injects it into the hub's context after every command while it exists.
   The hub fixes the cause, then commits or runs `status_hooks.py run --hub <hub checkout> --force`.
4. **Logs.** `.git/status-autopublish.log` (each run), `.git/status-autopublish.err` (a crash of the
   script itself).

## Always on

`status.localServe` (`{ "port": 8791, "noCache": true }`, `root` defaults to `status.repo`) keeps one
local copy of the site on a fixed port:

1. `scripts/status_serve.py ensure` at start-up and on every heartbeat: starts `npx -y http-server
   <root> -p <port> -s -c-1` in the background when the port is down, and stops any other http-server
   serving the same root on another port. A server someone started by hand with a relative root (`.`)
   cannot be matched, so it is never stopped: `status_serve.py status` lists it, and the hub tells the
   user once which PID to close.
2. `scripts/status_serve.py install-logon`, once per machine (Windows): a scheduled task,
   "<project> status site <port>", at logon and every 15 minutes, that runs `ensure` through a hidden
   `.vbs`. No window ever shows (the server starts with CREATE_NO_WINDOW), so the user cannot close it
   by closing a terminal, and a stopped site is back within 15 minutes.
3. The site is only as fresh as the files on disk; `-c-1` stops the browser caching them. A stale page
   means the hook did not run: read its log.

## Deploy log

The status hooks rebuild counts and the queue; they never add a release. After every release the hub
runs `scripts/status_release.py` in the same turn (`SKILL.md` §After a release). It:

1. copies the hub's changelog page to `<dir>/<date>-<slug>-<n>.html` in the status repo (n = next number);
2. prints `<same name>.pdf` with headless Edge or Chrome;
3. adds `{name, from, html, pdf}` to the notes file's `releases` (name defaults to the next
   "UAT k deployment", from to now on the machine clock; a name already there is refused);
4. commits the page and PDF by path, publishes under the hooks' lock (the publish commits the notes
   file), and runs `status_push.py`;
5. ends with `DEPLOY LOG UPDATED: ...` or `DEPLOY LOG NOT UPDATED: <why>` (exit 1).

`--dry-run` prints the row and file names only. Names and folders come from hub.json `status.deployLog`
(`references/config.md`).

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
