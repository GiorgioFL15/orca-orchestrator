# Recovery

Orca is the only authority on what happened. When in doubt, ask Orca with a read-only command before
acting, and never act twice on a guess.

## Lost or unclear start response

You recorded the `--retry-request` id before calling `worker-start`. If the call timed out, crashed, or
exited 1 with `failed` or `outcome_unknown`:

1. `orca orchestration request-show --request <id> --json`.
2. `completed`: the start took effect. Repeat the same `worker-start` with the **same** id to get the
   recorded receipt; it does not start a second worker.
3. `pending`: the original call is still running, or Orca restarted before recording it. If the original
   command is still alive, wait for it. Otherwise repeat with the same id.
4. `absent`: Orca holds no receipt. That is not proof nothing happened. Look for a live worker on the task
   with `worker-list --json` and `task-list --json`. If there is one, adopt it. If you cannot tell, stop
   and ask the operator.

Never start a second worker for a task that already has a live one.

## Worker exited without `worker_done`

An empty `check --wait` is a checkpoint, not a failure. After a few empty waits, look at the worker with
`worker-show --dispatch <id> --json` and `worker-list --json`.

- **Verify before redoing.** A worker that exited or was lost with changes in its worktree may have finished:
  its "done" is often what got lost. Run `python3 scripts/coordinator.py qa` first (it needs `map.json` and the
  worktree, not a recorded `worker_done`) and retry only if QA fails. A coordinator that restarts does the same
  for every task whose worktree has changes and no `accepted`: it re-runs QA instead of losing the work.
- Declare it failed only with positive evidence from Orca that the worker exited or settled without
  reporting. Then `worker-stop --dispatch <id>` first (Orca can refuse a retry with `task_not_startable` while
  the dead dispatch still counts as active), `task-update --status failed`, `worker-release`, and retry.
- An unknown or unverifiable state is not evidence. Keep waiting, read output with `worker-read`, or ask
  the operator. Never stop, abandon or restart a worker on a guess.
- `observation.agentWait` set: the worker waits on a prompt only a person can answer. It is healthy. Tell
  the operator; you may refuse the prompt with `deny`, never allow it.

## Questions and escalations

`check --wait` returns `question` and `escalation` messages along with `worker_done`.

- Answer with `reply --id <msg_id> --body <text>` only when the answer is already in the approved plan.
- Anything else (scope, design, credentials, permissions) goes to the operator, raised once as a question with
  choices and the recommendation first, not buried in a report: the interactive question prompt in a plain session,
  the bot's item set to "needs you" in bot mode; a manual step gets a "done" choice. Record `ledger.py add --event
  escalated` (or `paused`) so it shows as waiting on the operator, and `resumed` when answered. Do not re-ask on
  every monitor pass, and do not open a prompt for a plain capability question. Its card shows `blocked`
  only while it waits for the answer; independent tasks keep running.

## Retries

There is **no cap on attempts**: a failed task is retried until it passes. Every retry gets a new request
id (the attempt number is part of it) and the findings of the previous attempt. After two failures on an
executor the task moves to the next one on the ladder (`pick.py executor --failures <ids>`); when every
fitting executor has failed twice, it keeps retrying on the strongest. The monitor ([monitor.md](monitor.md))
asks the operator when the same task keeps failing, but the retrying does not stop.

- **The worker failed** (its dispatch failed or it reported `failed`): `worker-start --task <task>
  --retry-of <dispatch> --worktree path:<same worktree> --agent ... --model ... --retry-request <new id>`.
  `--retry-of` does not inherit placement, so repeat the worktree and agent flags.
- **The worker succeeded but QA or review rejected it:** after `task-update --status failed`, set the task
  back with `task-update --status ready`. Noted from earlier use (Orca 1.4.225), not covered by tests in
  this repository: `--retry-of` reopened only a failed dispatch. Reuse the previous attempt's worktree
  (`--worktree path:<same worktree> --retry-of <dispatch>`): the worker keeps its work and the brief can be
  the findings alone. If that worktree no longer exists, start in a new one and build the brief with
  `retry.py brief --fresh`, which puts the whole task (change, acceptance, touch paths, checks) before the findings.
- Send the findings to the new worker: `send --to dispatch:<new dispatch> --subject "QA findings" --body
  <failed checks>`.
- **Safeguards against a blind loop** (`python3 scripts/retry.py next --attempts attempts.json`, one record
  per finished attempt: executor, outcome `qa_failed`/`exited`/`limit`, the `verify.py` verdict):
  the same failure twice in a row wears the executor out at once, so the next attempt climbs the ladder;
  after three workers in a row that exit without reporting, it returns `pause: true` (that is the operator's
  problem, not the task's: tell them, show `worker-read` of the last one, and clear those records when
  they have dealt with it); the same failure three or more times raises an `alert` you show the operator;
  and the plan may set `max_attempts` as a last-resort pause, discouraged. There is none by default. The result
  also carries `triage`; see "Failure triage" below.
- Build every retry brief with `python3 scripts/retry.py brief --plan plan.json --task <id> --verdict
  verdict.json --attempt <n> [--fresh]`: it names exactly what failed and orders the worker to run the task's own
  commands before reporting done. Send it as the findings above. If retried workers die at start, the cause
  is not known: read `worker-read` and `worker-show` of the dead one and tell the operator what you see.
- A failure never ends in `blocked`. Its dependents keep waiting. The card stays `doing`, with the attempt
  count and the last findings in `result` (`CONTRACT.md` in the `connectors/` folder at the root of the
  orca-orchestrator checkout).

## Failure triage

Every failure is triaged; `retry.py next` returns `triage` for the last one. Four identical failures in a row
(two per executor, on two executors) come back as `pause` with "same failure, needs triage": stop redispatching
and go to step 2.

1. **Needs development** (`develop`): send the worker the findings. It may go back and forth ten times or more
   while the failure changes.
2. **Needs manual action** (`coordinator`, or `operator` when you cannot): not the worker's code. Fix it
   yourself when you can, without a new dispatch: delete generated files out of scope (`__pycache__`, `.pyc`,
   `.DS_Store`) in the worktree and run `verify.py` again; answer a question the plan already answers. A wrong
   check in the plan needs the operator's yes before you change it. If you cannot, tell the operator what it is
   and wait; record `resumed` when they unblock it.
   `step.py` emits `coordinator_fix` for this case; record the new verify result, so a repeat counts toward the pause.
3. **What must not happen**: redispatching with the same error again and again.

## A worker stopped to ask for a decision

A worker that stops with a question (for example, its brief forbids a file and the dependency it needs is
not available yet) is healthy, not failed. Answer through the mailbox (`reply --id <msg> --body ...`) when
the approved plan already says how; otherwise ask the operator. If it already ended with `stopped_for_decision`:
record the answer in the task (the plan's `change`, or a note the operator approves), `task-update --status
failed` with the question as the reason, then retry it as a new attempt whose brief carries the answer. The
brief of every task must say: when blocked by something outside your task, stop and ask, do not work around it.

## Usage limit hit

The worker's output (`worker-read`) shows the provider refusing for a usage limit, or the operator reports
one:

1. Block the executor until the date the provider gives. If any step fails, `executors.json` is left
   as it was:
   ```sh
   python3 scripts/pick.py block --config executors.json --executor <id> --until YYYY-MM-DD > executors.next.json \
     && python3 scripts/schema.py executors executors.next.json && mv executors.next.json executors.json
   ```
2. Retry the task: `pick.py executor` now returns the next executor on the ladder.
3. A start that failed because of the limit is not the task's fault. Tell the operator in the report.

Limit detection is not tested in this repository: confirm with the operator before blocking.

## Orca refuses a call

A refusal is Orca protecting the Run (task not startable, a circuit breaker, a bad state).

- Do not repeat the same call. Orca records the refusal under its request id, so the same id returns the
  same refusal.
- Do not work around it. Never create a new Run or a new Task for the same work to dodge the breaker.
- Stop and ask the operator: repeating the same call can only get the same refusal, so this is the one
  case that waits for a person instead of retrying. Its card shows `blocked` with the reason until the
  operator answers. A refusal does not count as an attempt.

## Coordinator restarted

1. `run-current` shows the bound Run; if none, `run-use --id <run_id>`.
2. Rebuild your view from Orca: `task-list --run <id> --json`, `gate-list --run <id> --json`,
   `worker-list --run <id> --json`.
3. Re-read the board; a card left in `doing` whose worker is gone leaves `doing` or is archived if abandoned.
   Adopt live workers; never start a second one for the same task.
4. Unread mail is still in the Run mailbox; `inbox --terminal run:<run_id> --limit <n> --full` shows mail
   already read.
5. Rebuild the accepted set from your report or the board cards. Re-run `verify.py` on any task whose
   acceptance you cannot prove, and run `coordinator.py qa` on every task whose worktree has changes and no
   `accepted` event: a finished worker's report may have been lost, and QA needs no recorded `worker_done`.
