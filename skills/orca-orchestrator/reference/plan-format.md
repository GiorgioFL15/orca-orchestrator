# plan.json

Start from `templates/plan.json`. The planner writes the plan; the operator approves it before anything
runs. `scripts/schema.py` (`validate_plan`) is the source of truth for these rules.

## Top level

| Field | Type | Rule |
|---|---|---|
| `id` | string | Non-empty. Used in request ids and reports. |
| `title` | string | Non-empty. |
| `tasks` | list | At least one task. |

## Task fields (all required)

| Field | Type | Meaning |
|---|---|---|
| `id` | string | Unique in the plan, for example `T-1`. |
| `title` | string | One line. Becomes the Orca task title. |
| `change` | string | What the worker changes, concretely. |
| `acceptance` | string | What must be true when the task is done. |
| `touch_paths` | list of strings | The only paths the worker may change. A path, a directory prefix (`src/`) or a glob (a `*` also matches `/`, so `docs/*.md` admits `.md` files at any depth). |
| `deps` | list of task ids | Tasks that must be accepted before this one starts. No cycles, no unknown ids. Ordering only unless the task runs on an integration branch (below). |
| `checks` | list | Commands run from the worktree root during QA. Each is a command string, or an object `{"cmd": ..., "name": ..., "required": ...}` where only `cmd` is required (`required: false` makes a failure not block). |
| `complexity` | `low`, `medium` or `high` | How hard the change is. Picks the executor. |
| `risk` | `low`, `medium` or `high` | How much damage a wrong change does. `high` adds a review. |
| `executor_hint` | executor id or `null` | Optional preference such as `claude:sonnet`. Honored only when it fits the rules in [executors.md](executors.md). |

Optional, not required: plan-level `max_parallel` (`"auto"`, the default, or a whole number): `auto` starts
as many ready tasks as `scripts/capacity.py` says the machine takes; a number is a hard cap on top of that.
`monitor_minutes` (whole minutes, 1 or more) on a task sets how often the monitor
checks it; on the plan it is the default for every task; without both it is 5. See [monitor.md](monitor.md).

Also optional: on a task, `exclusive: true` (runs only when nothing else is active; later tasks wait for it);
on the plan, `forbidden_resources` (list of strings, such as local ports or services other projects use; the
retry brief repeats them and the initial brief must too) and `max_attempts` (a last-resort pause, discouraged: a count
ignores whether the failure is changing; none by default). Give every worker its own port for any local test service and say so in its brief.

## Rules

- Two tasks that can run at the same time (neither depends on the other, directly or not) must not share
  a `touch_paths` entry. `validate_plan` catches identical entries. At dispatch time `pick.py ready` also
  treats prefixes and globs as overlapping (`src/` overlaps `src/a.py`), so overlapping tasks wait for
  each other.
- Keep `touch_paths` narrow. QA fails any change outside them.
- Write `checks` so they run without prompts in a fresh worktree. Each has a 300 second timeout in QA.
- A task that edits shared files (lock files, config, migrations) should depend on, or be depended on by,
  every other task touching them.

## Dependencies and the integration branch

By default a dependency is **ordering only**. Every worker starts from the same base branch, and workers
never commit, so a dependent's worktree does not contain the files its dependencies changed. Write such a
dependent so it does not need them.

When a dependent does need a predecessor's files, say so in its `change` text and get the operator to
authorize an **integration branch** at approval time. Then:

1. After the predecessor is accepted (QA and, for high risk, review), an operator-approved step commits its
   accepted changes onto the integration branch.
2. The dependent's worker starts with `--base-branch <integration branch>`.
3. `verify.py` checks the dependent with `--base "$(git -C <worktree> merge-base <integration branch> HEAD)"`,
   the integration branch's commit when the dependent started, so the predecessor's files count as base,
   not as the dependent's changes.

Nothing is committed to any branch without the operator's authorization. In `templates/plan.json`, `T-2`
needs `T-1`'s parser, so it is an example of a task that runs on an integration branch.

## End-to-end

A green QA per task does not prove the assembled system: each task's tests can call its piece directly while
nothing ever connects them (a queue with no consumer, a required field no producer sets). For a plan of five or
more tasks, make the last task an **end-to-end** task: `"end_to_end": true`, depending on every other task,
whose `checks` exercise the assembled system through its real path (the real queue, the real route), not the
pieces. `schema.py` rejects an `end_to_end` task that does not depend on all the others and warns when a plan
of five or more tasks has none. Before closing, run an independent read-only review of the whole integrated
result, as in [qa-and-review.md](qa-and-review.md).

## Promises about dependencies

QA checks what you ask it to. If a task must change a dependency version or a config key, write that as a
`checks` command (for example `grep -q '"some-package": "1.2.3"' package.json`) so a worker cannot pass by
mocking around it. Say in the `change` text what must change; do not trust the worker's report of it.

## Task states the coordinator tracks

`not started`, `active` (started, not accepted) and `accepted`. A high-risk task QA accepted but whose review
has not finished is still **active**: pass it in `pick.py ready --active` so it is not dispatched again.

## Marking complexity and risk

The planner marks both for every task; the operator can change them before approving.

| Level | Complexity | Risk |
|---|---|---|
| `low` | Mechanical change, one or two files, the pattern already exists. | Easy to see and undo; no data, security or public interface involved. |
| `medium` | Several files or a small design choice. | Touches behavior users see or a shared module. |
| `high` | New design, tricky logic, broad change. | Security, money, data loss, migrations, public APIs, anything hard to undo. |

`complexity` selects the cheapest executor that can handle it. `risk: high` never goes to a `cheap` tier
executor and always gets a read-only review ([qa-and-review.md](qa-and-review.md)).

## Validate

From the checkout root:

```sh
python3 scripts/schema.py plan plan.json
```

It prints one error per line and exits 1, or prints `ok` and exits 0. Exit 2 means the file is missing or
is not valid JSON. Fix all errors before asking for approval.

## From the plan to Orca

Each plan task becomes one Orca task. The task spec you pass to `task-create` should carry the
`change`, the `acceptance`, the `touch_paths` as the only paths allowed, the `checks`, and these lines:
do not commit or push; do not edit outside the allowed paths; ask the coordinator if blocked; report
`worker_done` with outcome `succeeded` or `failed` when finished. `--deps` takes the Orca ids of the
task's dependencies, so create dependencies first.
