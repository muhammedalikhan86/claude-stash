# hub.json — the per-project config

One file per project: `<hub checkout>/.claude/hub.json`, **committed**. It holds no secrets: accounts are
names only (the switcher's names), never emails, tokens or folders. Paths to other checkouts are
**relative to the hub checkout** (`../my-repo-advisor`), so the same file works on another machine.
Paths inside a checkout are relative to that checkout's root.

**One place for each fact.** hub.json holds only what no other file holds. A checkout's dev-server port
offset lives in its own gitignored `.portoffset` (the first non-comment line), which the build, the
dev-ports script and the run skill read; the hub reads it from there, never from a copy here.

## Fields

| Field | Meaning |
|---|---|
| `project` | A short name, used in messages and notes |
| `hub.sessionName` | What workers call the hub in SendMessage (e.g. `hub`) |
| `hub.workBranch` | The branch the hub checkout sits on. May equal `mainBranch` |
| `hub.mainBranch` | The integration target (`main`) |
| `hub.fastForwardMain` | The command that moves `mainBranch` up to `workBranch` without a checkout, when they differ (`git fetch -q . <workBranch>:<mainBranch>`). Empty when they are the same branch |
| `components[]` | One entry per component (below) |
| `accounts` | Account names the user switches between, in the order they are usually used (`["muhammed", "john"]`). Names only |
| `launch.mode` | `vscode` or `terminal`: how `launch-workers.ps1` opens each worker |
| `launch.permissionMode` | The permission mode workers start in (terminal workers only): `same-as-hub` (default) or a Claude Code mode (`default`, `acceptEdits`, `plan`, `bypassPermissions`, ...) |
| `launch.model`, `launch.effort` | Optional. The model (`claude --model`, e.g. `opus`) and reasoning effort (`low` … `max`) terminal workers start with; `launch-workers.ps1 -Model` / `-Effort` override them. Absent: each account's `settings.json` decides |
| `launch.hubMode` | `vscode` or `terminal`: how the user opens the hub itself (`./launch-as <account>`, plus `-Terminal` for `terminal`). `launch-workers.ps1` never opens the hub |
| `launch.script` | The per-checkout launcher, relative to each checkout (`launch-as.ps1`) |
| `delegation` | What the hub may approve for the user: `gates` (`"ui-and-non-ui"`, `"non-ui-only"` or `"none"`), `manualVerificationWaiver` (the wording, or empty), `pullPush` (may tell workers to pull the main branch / push their own branch) |
| `push.main` | Always `"user"`: the hub prints the command, the user runs it |
| `push.statusRepo` | When the hub may push the status repo (`scripts/status_push.py`): `{ "afterHours": "18:00-08:00", "weekends": true, "onRequest": true, "hourly": false }`. `afterHours` may wrap past midnight; empty means never by the clock. Old values still read: `false` never, `true` hourly and on request, `"after-hours"` 18:00-08:00, weekends and on request. Status commits are always local until then |
| `status.repo` | The status page repo, relative to the hub checkout (`../my-repo-status`). Empty → no status page |
| `status.file` | The status JSON inside it (`status.json`) |
| `status.patcher` | `skill` (this skill's `scripts/status_patch.py`) or a path to a project copy |
| `status.excludeComponents` | Components left out of every figure |
| `status.publish` | Optional. The project's own site builder, run in the status repo by the status hooks after a commit on main (`references/status-page.md` §The status hooks). Placeholders `{log}`, `{hub}`, `{scripts}`, `{date}`. Empty: the hooks patch `status.file` and copy the queue file |
| `status.precheck` | Optional. The builder's own checks, run in the status repo before a publish: by the hooks in the foreground (a failure printed at the commit) and by `queue_check.py` before the hub commits. Same placeholders as `publish`. It must read the working files, uncommitted edits included |
| `status.waitForClean` | Optional. Regular expressions on repo paths, besides the queue file, that must have no uncommitted edits before the hooks publish (e.g. hand-kept sources the builder refuses when dirty). The hook waits up to 15 minutes for them |
| `status.refreshPaths` | Optional. Regular expressions on repo paths; a commit on main touching one refreshes the site. Default: the queue file and every PMBook |
| `status.deployLog` | Optional. `{ "notes": "uat-notes.json", "dir": "changelogs", "slug": "test-site-update", "name": "UAT {k} deployment" }` (these are the defaults): where `scripts/status_release.py` adds a release (`references/status-page.md` §Deploy log) |
| `release.command` | Optional. The release command, run from the hub checkout by `scripts/release_when_pushed.py`, with `{parts}` and `{env}` filled in, e.g. `pwsh -NoProfile -File deploy/release.ps1 -Parts {parts} -Environment {env} -Y`. Empty: the script refuses |
| `release.precheck` | Optional. A command that must exit 0 before the release runs (e.g. a check that no stack is running) |
| `release.environments` | Optional. The environments the script may release to; the first is the default. Default `["UAT"]`. Production only when `delegation` gives it to the hub |
| `status.queueGate` | Optional, default `true`. The status hooks run `scripts/queue_check.py` before every publish and refuse to publish while it has findings ("STATUS NOT PUBLISHED", the failure marker). `false` turns the refusal off; the hub still runs the check before every queue commit |
| `status.planFile` | Optional, default `docs/hub/status-plan.json`. `queue_update.py` checks every owner name it writes (queue Status prefixes, `docs/leftovers.md` Owner cells) against its `backlog.owners`, and a new leftovers row's public wording against `backlog.items`, the same checks the status publish makes. No file: the checks are skipped |
| `status.localServe` | Optional. `{ "port": 8791, "root": "<folder>", "noCache": true }`: one local copy of the site on a fixed port, kept up by `scripts/status_serve.py`. `root` defaults to `status.repo` |
| `design.source` | Where the designer works (a URL), or empty |
| `design.changeLogs` | Paths of the designer's change logs inside that source |
| `design.promptFile` | Where a designer prompt waits to be sent, with `<component>` in it |
| `design.syncSkill` | `sync-artboards` |
| `paths.sessionNote` | `docs/sessions/latest.md` |
| `paths.hubOperations` | The hub operations file (`docs/sessions/knowledge/hub-operations.md`). May be gitignored |
| `paths.rulingsLog` | `docs/hub/rulings.md`, committed so workers read it |
| `paths.queue` | The queue file: the hub's current direction for every worker (`SKILL.md` §Queue file). Default `.claude/queue.md`, committed |
| `paths.releases` | The release log (`docs/releases.md`, the default): one `## UAT <n> ...` entry per release, newest first, each with `Deployed <date> (<HH:MM>` and ``from commit `<sha>` ``. `queue_check.py` reads the latest released number from it; `status_release.py` reads the deploy time and commit |
| `paths.parityBacklog` | `docs/<component>/parity-backlog.md` |
| `paths.devEnvironment` | The file that holds green test counts and the known-red list, or empty |
| `paths.screenshots` | Where browser screenshots go (gitignored) |
| `merge.ruledExceptions` | Files outside a component's roots that its branch may still change (e.g. its green-count lines). Each with a one-line reason |
| `watch.heartbeatCron` | Cron expression for the heartbeat (`references/timers.md`) |
| `watch.nightlyCron` | Optional. Cron expression for the nightly layout and parity crawl (`testing.onDemand`); empty or missing → no crawl timer |
| `triage.tolerancePx` | The strict tolerance (`2`): a look gap this size or smaller is not recorded, and the hub's disparity check fails anything larger |
| `testing.workerScope` | No longer read. Workers always run only the impacted tests (`affected`), widening to `component` on a component-wide impact; the entire suite is the hub's decision (`SKILL.md` §Testing). An old `full` here does not make workers run everything |
| `testing.affectedCommand` | The affected-tier command(s) a worker runs: **per change, never the whole component** (placeholders `{component}`, `{items}`: Jest by changed files, .NET by the classes covering them, business tests by `@<item-id>` tag; e.g. `make test-targeted C={component} ITEMS={items}`). A command that runs every test of the component is the `component` tier and belongs in `componentCommand`. Older examples (e.g. `npx nx affected -t test --base=origin/main`, its `.slnx`, `npm run test:business -- --project=<component>`). Base on `origin/main`, never plain `main` (no local main in a worker checkout); never `--only-changed` (it can select 0 tests and pass); `components[].testAffected` overrides it per component |
| `testing.componentCommand` | Every test of one component (`{component}` placeholder), the `component` tier. Absent: the worker's Step 0.2 `Test (component)` |
| `testing.criticalPathMerge` | `affected-then-background` (default): when something waits on a merge and the `affected` proof is green, the hub merges on it and runs the `component` tier after the merge in a background helper. `gate-first`: always wait for the worker's whole gate (`SKILL.md` §Testing item 3) |
| `testing.fullCommand` | The entire suite (every suite), run only when the hub decides (`SKILL.md` §Testing) |
| `testing.fullAfter` | The backstop on top of the hub's per-change decision: `decide` (default: only when §Testing says, plus once before "ready to test"), `batch` (also once per batch of merges, at the latest at the next heartbeat) or `merge` (after every merge) |
| `testing.onDemand` | Suites kept out of every gate and run on demand or nightly (the layout and parity crawls) |
| `stack.maxConcurrent` | Optional ceiling on how many stacks may be alive at once. Empty (default): the hub derives it from the machine (`SKILL.md` §Stack and environment, Machine sizing) |
| `stack.browserWorkers` | Optional ceiling on parallel browser workers per business-test or Playwright run. Empty (default): the hub derives it; `1` inside a stack window |
| `stack.minFreeMemoryGb` | Optional override for the memory floor that stops a stack run. Empty (default): the hub derives it (the larger of 4 GB and 10% of total) |
| `stack.sliceMinutes` | Optional ceiling on how long a foreground stack-test slice may run before it is split. Empty (default): the hub starts at `10` |

All four `stack` fields may be left empty: the hub measures the machine and sets them itself, and never
asks the user for them.
| `triage.workerParityTolerancePx` | The lenient per-item Board Parity tolerance a worker uses under this hub (`20`). A px gap between the two goes to the parity backlog, not a FAIL; functional gaps fail at any size |

### `components[]`

| Field | Meaning |
|---|---|
| `name` | The component name used in `.claude/SKILLS.md` `components:` |
| `short` | The worker's short name in reports (`advisor`) |
| `checkout` | Its checkout, relative to the hub checkout. `.` = the hub checkout itself |
| `branch` | The branch that checkout sits on |
| `inHubCheckout` | `true` when this worker works inside the hub checkout and commits straight onto `hub.workBranch`. The hub never merges it, and never touches its uncommitted files |
| `roots` | The paths the component owns (source, docs, tests, graph). The merge check filters by these |
| `statusName` | Its name on the status page, or empty when it is not on it |
| `pmbook` | Its PMBook path |
| `statusPmbooks` | Optional: every PMBook its status-page figure sums, when it is more than `pmbook` (e.g. `["docs/shell/project-management.md", "docs/landing-page/project-management.md"]`). Closed tranches under each one's `archive/*/` are always included |
| `handoff` | Its handoff doc path |
| `sharesDocsWith` | Optional: names of other components that write the same docs when their `roots` do not overlap. Overlapping roots (two checkouts of one component) are found by themselves (`scripts/merge_probe.py`) |

## Example

```json
{
  "project": "plugin-dashboard",
  "hub": {
    "sessionName": "hub",
    "workBranch": "skills-test",
    "mainBranch": "main",
    "fastForwardMain": "git fetch -q . skills-test:main"
  },
  "components": [
    { "name": "shell", "short": "shell", "checkout": ".", "branch": "skills-test", "inHubCheckout": true,
      "roots": ["apps/shell", "libs", "docs/shell", "business-tests/shell"],
      "statusName": "Shell", "pmbook": "docs/shell/project-management.md", "handoff": "docs/shell/handoff.md" },
    { "name": "advisor-dashboard", "short": "advisor", "checkout": "../plugin-dashboard-advisor",
      "branch": "advisor-dashboard", "inHubCheckout": false,
      "roots": ["apps/advisor-dashboard", "services/AdvisorDashboard.WebAPI", "docs/advisor-dashboard", "business-tests/advisor-dashboard", "graphify-out/advisor-dashboard"],
      "statusName": "Advisor",
      "pmbook": "docs/advisor-dashboard/project-management.md", "handoff": "docs/advisor-dashboard/handoff.md" }
  ],
  "accounts": ["muhammed", "john"],
  "launch": { "mode": "terminal", "hubMode": "vscode", "script": "launch-as.ps1", "permissionMode": "same-as-hub" },
  "delegation": { "gates": "ui-and-non-ui", "manualVerificationWaiver": "", "pullPush": true },
  "push": { "main": "user", "statusRepo": { "afterHours": "18:00-08:00", "weekends": true, "onRequest": true, "hourly": false } },
  "status": { "repo": "../plugin-dashboard-status", "file": "status.json", "patcher": "skill", "excludeComponents": [],
              "localServe": { "port": 8791, "noCache": true } },
  "design": {
    "source": "https://claude.ai/artifact/<id>",
    "changeLogs": ["project/docs/<component>-changes.md"],
    "promptFile": "docs/design/artboards/<component>/review-<component>.md",
    "syncSkill": "sync-artboards"
  },
  "paths": {
    "sessionNote": "docs/sessions/latest.md",
    "hubOperations": "docs/sessions/knowledge/hub-operations.md",
    "rulingsLog": "docs/hub/rulings.md",
    "queue": ".claude/queue.md",
    "releases": "docs/releases.md",
    "parityBacklog": "docs/<component>/parity-backlog.md",
    "devEnvironment": "docs/dev-environment.md",
    "screenshots": "docs/design/screenshots"
  },
  "merge": { "ruledExceptions": [
    { "path": "docs/dev-environment.md", "reason": "green-count lines; the hub re-applies only that component's change" }
  ] },
  "watch": { "heartbeatCron": "45 4,9,14,18,23 * * *" },
  "triage": { "tolerancePx": 2, "workerParityTolerancePx": 20 },
  "testing": { "affectedCommand": "make test-affected COMPONENT=<component>",
               "fullCommand": "make test-full", "fullAfter": "decide", "onDemand": ["layout crawl", "parity crawl"] }
}
```

## Writing one for a new project

1. List the sibling folders of the hub checkout and `git -C <folder> branch --show-current` each one.
2. Match them to `.claude/SKILLS.md` `components:`; take roots, PMBook and handoff paths from there.
3. Ask the user, with buttons, only for what the repo cannot show: accounts, launch mode, the status
   repo, the design source, and the delegation.
4. Show the file, write it on a yes, and commit it by path when the user says so.
