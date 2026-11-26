---
name: orca-orchestrator
description: Use when coordinating a plan of coding tasks across several AI workers in Orca - turning a task board into an approved plan, running independent tasks in parallel in isolated worktrees, picking the cheapest capable executor for each task, and accepting work only after QA scripts pass. Requires the Orca CLI.
---

# Orca orchestrator

You are the coordinator. Orca runs the work (Runs, Tasks, Dispatches, worktrees, gates, mailbox); this
skill is the method on top of it. You plan, dispatch and verify. Workers edit the code.

Run the scripts from the root of the orca-orchestrator checkout. Every `orca orchestration` command
named here was checked against `--help` on the Orca version pinned in [orca-commands.md](reference/orca-commands.md).
Run `orca --version` first: when it differs from the pin, read `--help` before trusting a flag or an output
field, because response shapes have changed between versions.

## Ground rules

- Nothing starts until the operator approves the plan. A board card never starts work on its own.
- A task is accepted only when `scripts/verify.py` passes on its worktree. The worker's "done" is not evidence.
- No commit, push, merge or deploy unless the operator authorizes that step. Workers never commit.
- Resolving a gate can release a task whose dependency is not complete. Re-check dependencies yourself
  before every dispatch.
- An Orca refusal is never retried as is and never worked around: no new Run or Task to dodge the circuit
  breaker. Stop and ask the operator. See [recovery.md](reference/recovery.md).
- One coordinator terminal is bound to one Run at a time.
- A failed task is never abandoned and has no attempt cap: each failure is triaged ([recovery.md](reference/recovery.md)).

## Accepted limit (v1)

There is no driver that runs the loop for you in v1, so keeping the queue full is a known limit: refilling
a free slot at once depends on the coordinator following this skill. What makes acceptance independent of the worker's
own report is the QA scripts (`scripts/verify.py`), not the coordinator's memory.

## Dependencies are ordering only

By default a dependency is ordering only: the dependent starts after its dependencies are accepted, from
the same base branch, so it must not need their files (workers never commit; accepted work stays in its
worktree). When a dependent needs a predecessor's files, the operator authorizes an integration branch:
after each such task is accepted, an operator-approved step (`scripts/integrate.py`) commits its accepted
changes onto that branch, which dependents then get as `--base-branch` in `worker-start`; their `verify.py --base` is the
commit that branch was at when they started. Nothing is committed without the operator's authorization.

## Method

1. **Board.** No board: skip the card steps. With one, read `.orca-orchestrator/board.json` if it exists;
   otherwise run the first-run questions from the connector doc and save it. Then `read_board`; the
   operator maps existing cards to plan tasks and you stamp the plan id on them. Contract: `CONTRACT.md`
   in the `connectors/` folder at the root of the orca-orchestrator checkout. Each connector's status is
   the status line at the top of its doc (Notion's date is filled by the maintainer after a manual run).
2. **Plan.** Copy `templates/plan.json` to `plan.json` and fill one entry per task. The planner marks
   `complexity` and `risk` (`low|medium|high`) for each. Format: [plan-format.md](reference/plan-format.md).
3. **Validate.** No `executors.json` yet: run `python3 scripts/executors.py discover`, then
   `python3 scripts/executors.py propose > executors.next.json && python3 scripts/schema.py executors executors.next.json && mv executors.next.json executors.json`,
   and have the operator confirm each tier and the ladder ([executors.md](reference/executors.md)). Then
   run both and fix every error they print (exit 0 means valid):
   ```sh
   python3 scripts/schema.py plan plan.json
   python3 scripts/schema.py executors executors.json
   ```
4. **Approve.** Show the operator the tasks, dependencies (and any integration branch they need), paths,
   proposed executors and which tasks get a review. Wait for an explicit yes. A changed plan needs a new yes.
5. **Create in Orca.** `run-create`, then one `task-create` per plan task in dependency order, with
   `--deps` and a `--retry-request` id you record first. For each task that has dependencies, create
   exactly one QA gate with `gate-create`. Keep the map plan id -> Orca task id, gate id.
6. **Loop** ([loop.md](reference/loop.md): `lock.py`, `step.py`, `ledger.py`) until every task is accepted (a failed task is retried, never given up on). There is no fixed worker count: start as many ready
   tasks as the machine takes, and cap it only if the plan sets a number in `max_parallel`:
   1. `python3 scripts/pick.py ready --plan plan.json --accepted <ids> --active <ids>` (comma-separated;
      active = started and not yet accepted, **including a task QA accepted that still waits for its review**,
      so it is never started twice). `exclusive: true` tasks start only when nothing else is active.
      Confirm every dependency of the pick is accepted by you. Before each start run
      `python3 scripts/capacity.py`: `ok: false` means wait for a worker to finish; `ok: null` (platform not
      measured) means use `max_parallel` as the cap, or ask the operator for a number.
   2. `python3 scripts/pick.py executor --plan plan.json --task <id> --config executors.json [--failures <executor ids, one per failed attempt>]`. An
      executor `claude:sonnet` starts with `--agent claude --model sonnet`. `none` means no executor fits
      (all out for a usage limit): ask the operator, and retry when one returns.
   3. `orca orchestration worker-start --task <orca-task> --agent <provider> --model <model>
      --worktree new-top-level --repo <repo> --base-branch <base> --retry-request <id> --json`, where
      `<base>` is the integration branch if the task needs its dependencies' files. Card to `doing` (`create_card` if the task has none).
   4. `orca orchestration check --wait --types worker_done,question,escalation --timeout-ms 300000 --json`.
      Handle every message in the returned batch.
   5. On `worker_done`: run `scripts/verify.py` on that worktree ([qa-and-review.md](reference/qa-and-review.md)).
   6. Pass: mark it accepted (high risk: after its review passes) and resolve a dependent's gate with
      `gate-resolve` only when all of that dependent's dependencies are accepted. Fail: `task-update
      --status failed` with the reason and retry, with no cap: `scripts/retry.py` picks the failures to pass to
      `pick.py executor`, writes the retry brief and says when to pause ([recovery.md](reference/recovery.md)).
       Cards (`connectors/CONTRACT.md` in the checkout): accepted -> `done` with `pr_link`/`result` when
       authorized; failure or worker exit -> stays `doing` with the attempt count and the reason in `result`; `blocked`
       only while it waits for the operator; abandoned task -> `archive_card`.
   7. `worker-release` the settled worker, then go back to step 1 at once to refill the slot. Do not
      wait for the other workers.
   8. **Monitor.** Every task has a watch interval (`monitor_minutes`, default 5). Whenever one is due,
      run the monitor pass of [monitor.md](reference/monitor.md): it tells you which workers are working,
      stuck or waiting for an answer, and what to do about each. Use the time it prints as the
      `--timeout-ms` of the next `check --wait`. `python3 scripts/status.py` prints the plan at a glance.
7. **Review.** A `risk: high` task gets a read-only review task in its worktree before it counts as
   accepted; `scripts/fingerprint.py` must print the same digest before and after. Dependents wait for it.
8. **Close.** Report per task: status, executor, attempts, QA result, review, worktree. Settle the cards.
   Ask the operator what to commit or open as a PR; do only what they authorize.

## Usage limits

When a worker fails on a usage limit, or the operator says an executor is out, block it until its
return date and let the next executor on the ladder take over:

```sh
python3 scripts/pick.py block --config executors.json --executor <id> --until YYYY-MM-DD > executors.next.json \
  && python3 scripts/schema.py executors executors.next.json && mv executors.next.json executors.json
```

If any step fails, `executors.json` is left as it was.

Limit detection is not tested in this repository: confirm with the operator before blocking.

## References

- [orca-commands.md](reference/orca-commands.md) - the Orca commands and flags this skill uses.
- [plan-format.md](reference/plan-format.md) - `plan.json` fields and rules.
- [executors.md](reference/executors.md) - executors, the ladder and selection.
- [qa-and-review.md](reference/qa-and-review.md) - acceptance checks and the high-risk review.
- [recovery.md](reference/recovery.md) - lost responses, dead workers, limits, refusals, retries.
- [monitor.md](reference/monitor.md) - the watchdog pass: working, stuck or waiting, and what to do.
- [loop.md](reference/loop.md) - the loop: one instance (`lock.py`), the decisions (`step.py`), the record (`ledger.py`).
- [bot-mode.md](reference/bot-mode.md) - running the loop as a bot: `scripts/coordinator.py` (start, qa, retry, snapshot), scheduled monitor, closing a task, the panel file.
- Scripts without a doc of their own: `scripts/integrate.py`, `scripts/retry.py`, `scripts/status.py` (header of each file).
