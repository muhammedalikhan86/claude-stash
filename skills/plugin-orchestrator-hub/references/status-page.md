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
2. **Hub queue**: the queue file (`SKILL.md` §Queue file) matches what the workers were told.
3. **Status JSON**: `status.file` in the status repo, patched as below.
4. **Queue copy**: the status repo's copy of the queue file (`queue.md` beside `status.file`), copied
   from the hub's queue file.
5. **Pushed**: commit both in the status repo and push, when `push.statusRepo` is `true`.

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

Then, in the status repo: copy the hub's queue file over its `queue.md`, `git add <status.file> queue.md`,
`git commit -m "status: <log line>"`, and `git push origin <its branch>` only when `push.statusRepo` is
`true`.

## What the file must hold

The patcher expects: `components[]` (`name`, `pointsDone`, `pointsRemaining`, `pointsTotal`,
`itemsRemaining`), `velocity` (`series[]`, `wholePeriodWorkingDays`, `pointsPerWorkingDay`,
`pointsPerWorkingDayWholePeriod`), `forecast` (`perComponent{}` with `rateLast10`, `rateWhole`, and
`overall`), and optionally `milestones[]`, `phases[]`, `log[]`. It stamps `updatedAt`, appends a `log`
entry each run, and writes `foundDuringBuild` (step 5); the page must render that line itself. A file without that shape needs its own patcher (`status.patcher`).
