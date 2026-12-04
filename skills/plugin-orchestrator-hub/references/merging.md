# Merging a worker branch

Merges go folder to folder on this machine, never through a remote. The hub merges into
`hub.workBranch` (in the hub checkout) and then moves `hub.mainBranch` up to it. A big or conflicted
merge goes to a background helper briefed with this file and the guardrails.

## Who is never merged

1. A worker with `inHubCheckout: true` commits straight onto `hub.workBranch`. There is nothing to
   merge; its commits are already there. Its **uncommitted** files sit in the hub checkout's working
   tree and belong to it. The hub never stages, edits, restores or deletes them.
2. A branch that carries an ungated commit (no Reviewer PASS for an item it touches). Its other commits
   wait with it.

## Never abort, never reset

The hub never runs `git merge --abort`, `git reset --merge`, `git reset` of any kind, `git rebase
--abort` or `git checkout --` in the hub checkout. An abort resets the index and the working tree of
every path the merge touched, and staged files of an in-hub worker have been wiped that way (they had to
be rebuilt from blobs). Instead, the hub never starts a merge that can stop half-way:

1. **Probe first, every time.** `python -I scripts/merge_probe.py --hub <hub checkout> --strict <worker>`
   right before the merge. It prints CONFLICT (files that would conflict with main) and DIRTY OVERLAP
   (files the merge would write that are uncommitted in the hub checkout), and exits 1 on either.
2. **Merge only when both are clean.** A CONFLICT goes back to the worker: "merge main in, resolve,
   re-send". A DIRTY OVERLAP goes to the session that owns those files: commit them, or park them
   (§Parking an in-hub worker). The hub never resolves a conflict outside a ruled-exception file and
   never aborts.
3. **If a merge stops on a conflict anyway** (the tree moved between the probe and the merge): leave
   it exactly as it is, touch nothing, and tell the user in 🔴 which paths conflict and whose dirty files
   are in the tree. Only the user decides how to back it out.

## Parking an in-hub worker

An in-hub worker (`inHubCheckout: true`) has its uncommitted work in the hub checkout itself. When that
work must not ship (a release is about to build from this tree) or a merge would write over it, the hub
asks the worker to park it. The worker:

1. stages **its own files only, by path** (`git add -- <its paths>`, new files included) and writes
   them as a patch to its session scratchpad: `git diff --cached --binary -- <its paths> >
   <scratchpad>/<item>-park.patch`;
2. checks it will reverse cleanly: `git apply --check -R --index <patch>`;
3. takes it out: `git apply -R --index <patch>` (index and files both back to HEAD for those paths;
   never `git checkout --`, `git restore`, `git reset` or `git stash`);
4. confirms those paths are clean (`git status --porcelain -- <its paths>` prints nothing);
5. sends the hub "parked <full patch path>".

The hub puts the full path in the worker's queue row (`Parked <path>`), and asks for the park before the
release, or earlier as soon as a probe shows a DIRTY OVERLAP with its files. After the release or merge,
the hub gives the go; the worker runs `git apply --check <patch>`, then `git apply <patch>`, re-checks,
and commits as normal.

## Steps

```
# 0. What is dirty here, and whose; and the probe (both must be clean to go on)
git status --porcelain                     # every path you did not write this turn is someone else's
python -I scripts/merge_probe.py --hub <hub checkout> --strict <worker>   # exit 1: CONFLICT or DIRTY OVERLAP

# 1. Fetch (no -q: a quiet run has lost FETCH_HEAD before)
git fetch <checkout> <branch>

# 1b. Is this what the worker reported? (<hash> = the hash in its "ready to merge" message)
git merge-base --is-ancestor <hash> FETCH_HEAD; echo rc=$?          # 0 = it contains the hash
git log --oneline <hash>..FETCH_HEAD                                # anything newer than the report

# 2. Conflicts?
git merge-tree --write-tree HEAD FETCH_HEAD >/dev/null; echo rc=$?     # 0 clean, 1 conflict

# 3. What the merge really changes (the merged tree against HEAD)
git diff --name-only HEAD "$(git merge-tree --write-tree HEAD FETCH_HEAD | head -n 1)"
```

3b. **Merge the reported hash.** The fetched tip can be newer than the hash the worker reported (a
   main merge on top, a commit made since). Merge the reported hash, or, when the tip is newer, merge
   the tip only if it contains the hash (1b rc=0) and every extra commit in 1b is expected (a merge of
   main, a follow-up the worker named). Otherwise ask the worker before merging.
4. **Scope check.** Every changed path must sit under that component's `roots` or match a
   `merge.ruledExceptions` entry. Anything else: stop, ask the worker why, and do not merge until it is
   explained or removed. (Use the merge-tree list, not a three-dot diff: once a branch has merged main
   back in, a three-dot diff lists main's own files too.)
5. **Dirty-file check.** If any changed path is also dirty in the hub checkout (step 0; the probe's
   DIRTY OVERLAP), stop. The merge would write over another session's work. Ask that session to commit
   or park first (§Parking an in-hub worker).
6. **Merge.** History is linear on top of HEAD → `git merge --ff-only FETCH_HEAD`. Otherwise
   `git merge --no-ff FETCH_HEAD -m "Merge <component>: <item IDs>"`.
7. **Conflict** (rc=1): only in a ruled-exception file, resolve as its reason says (e.g. take HEAD's
   version, re-apply only that component's change), `git add <that path>`, `git commit --no-edit`.
   Anywhere else: do not start the merge. Send the worker the conflicting paths: "merge main in,
   resolve, re-send" (§Doc conflicts). Never resolve it in the hub checkout, and never abort
   (§Never abort, never reset).
8. **Move main up** (when `hub.workBranch` ≠ `hub.mainBranch`): run `hub.fastForwardMain`. It fails if
   main is not an ancestor; then stop and tell the user.
9. **After:** shared-docs warning (§Catching conflicts early, item 2), green counts (below), status patch (`references/status-page.md`), tell any worker waiting on
   these items that they are on main and it should pull, and tell the user the milestone. Then start
   the strict **after-group disparity check** for that component in a background helper
   (`references/priorities-and-groups.md` §After-group disparity check).
10. **Full test run — the hub's decision.** Workers gate only the tests their change impacts (at most
   their component's), so the entire suite is the hub's call alone: decide it now by `SKILL.md`
   §Testing (the worker's `Full suite:` line, what the merge touched, `testing.fullAfter`), record the
   decision in the rulings log, and when it is yes run §Full run after merge.

## Catching conflicts early

A conflict found at the merge check comes after the worker's gates, so it costs a second loop (merge
main, re-test, resend). Find it before the gates instead.

1. **Probe.** `python -I scripts/merge_probe.py --hub <hub checkout> [<worker>]` fetches each worker's
   tip into `refs/probe/<short>` (no checkout touched) and reports ahead/behind, the files that would
   conflict now, DIRTY OVERLAP (files the merge would write that are uncommitted in the hub checkout),
   DOCS MOVED (main changed files under that worker's roots since it last took main) and
   which workers share roots. Run it on every heartbeat, on every Integration announcement (for that
   worker), after every merge, and with `--strict` right before every merge (§Never abort, never
   reset).
2. **Shared docs.** Two workers share docs when their `roots` overlap (two checkouts of one component)
   or hub.json `sharesDocsWith` says so. Right after a merge that touched a shared root, tell every other
   live worker sharing it: "main moved your docs (<files>): merge main in at your next safe point,
   before your gates". Do not wait for its merge check.
3. **On an Integration announcement** with CONFLICT or DOCS MOVED in the probe: answer "merge main in
   first, then <go | downscope ...>". The worker's Step 2.0 does this anyway; the hub's line makes it
   certain.

## Doc conflicts

Most doc conflicts are two workers appending to the same changelog, history table or log, and two
workers taking the same version number. `python -I scripts/doc_conflicts.py [--write] [--main-side
theirs|ours] <files>` (main is `theirs` when a worker merges main in, `ours` when the hub merges a
worker):

1. **APPEND** hunks (rows, list items, blank lines only) are resolved with `--write`: main's lines first,
   then the branch's, identical lines once.
2. **VERSION** hunks (the same version number on both sides) stay marked: keep both, renumber the
   branch's entries after main's (the next free number), and move every pointer to them: the
   `> Version:` header, the PMBook pointer, changelog headings, handoff lines.
3. **OTHER** hunks stay marked for a person.

Then `git add` the files and commit the merge. The worker resolves conflicts in its own roots; a
conflict anywhere else goes to the hub.

## Full run after merge

Workers gate only what their change impacts. The entire suite runs only here, when the hub decides
(`SKILL.md` §Testing), in a background helper, on the hub checkout (its port offset), never in a
worker's checkout.

1. Run `testing.fullCommand` with each suite's output sent to a log file (summary lines and failures
   only, never a whole log). Leave out `testing.onDemand` suites.
2. **All green:** update the green counts (below). One ⚪ FYI line at most.
3. **A red:** re-run that one test once. Still red → find its owner: the component whose roots hold the
   test, else the component whose merge since the last green full run touched what it tests. Send that
   worker "red after merge: `<test>` — `<log path>`, raise it as a functional bug". It goes ahead of
   queued features. A known-red already on the list is not re-sent.
4. Main is not moved back. A red the owner can't fix in its next group goes on the known-red list with
   its bug ID.
5. The layout and parity crawls (`testing.onDemand`) run only when the user asks or on a nightly cron.

## Push

Never push the main branch. Give the user the command, e.g.
`git -C <absolute hub checkout path> push origin <mainBranch>`.

## Green counts and known-reds

`paths.devEnvironment` holds each test project's passing count and the list of known-red tests. After a
merge that moves them (the worker's report says so), update only those lines with a pattern-based edit,
never by line number, and commit that one path. If the hub checkout has that file dirty from another
session, build the commit without touching the working tree:

```
S='s/<old line>/<new line>/'
h=$(git show HEAD:<file> | sed "$S" | git hash-object -w --stdin)
git update-index --cacheinfo 100644,$h,<file>
git commit -m "chore: green counts after <component> <items>"
```

Workers leave that file out of their own commits and send the counts to the hub.
