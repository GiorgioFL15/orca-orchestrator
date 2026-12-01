# Monitor

A watchdog pass over every running worker. `scripts/monitor.py` decides; you read the Orca state, run it
and carry out what it says. It never calls Orca.

## Interval

Per task, `monitor_minutes` in `plan.json`; the plan-level `monitor_minutes` is the default for tasks
without one; without both it is 5 ([plan-format.md](plan-format.md)). Run the pass whenever any task is
due. The script skips tasks that are not due yet, so running it more often than needed is harmless. Wait
for the next due time by passing the printed `next_check_s` (times 1000) as `--timeout-ms` of
`check --wait`.

## The pass

1. For each running worker build one entry from Orca (`worker-list --json`, `worker-show --dispatch <id>
   --json`, `worker-read --dispatch <id> --limit 200`, and the unread `question` messages) and save the
   list as `.orca-orchestrator/snapshot.json`:
   ```json
   [{"task": "T-1", "dispatch": "<id>", "executor": "claude:haiku", "state": "running",
     "output": "<tail of worker-read>", "agent_wait": false, "terminal": "<handle>", "no_output": false,
     "question": {"id": "<msg id>", "text": "<the question>"}}]
   ```
   `state` is `running`, or `exited`/`failed` when Orca shows the worker ended without `worker_done`, or
   `queued` for a task you held back because `capacity.py` said `ok: false` (a wait, not a failure).
   `question`, `agent_wait`, `terminal` and `no_output` are optional; `no_output` is true while the worker has
   no transcript yet (`coordinator.py snapshot` sets both).
2. `python3 scripts/monitor.py tick --plan plan.json --snapshot .orca-orchestrator/snapshot.json --state .orca-orchestrator/monitor-state.json`
   prints `{"actions": [...], "next_check_s": n}`. The state file is git-ignored.
3. Carry out each action:

| Verdict | Action | What you do |
|---|---|---|
| `working` | `none` | Nothing. The output changed, or it is only quiet. |
| `not_started` | `submit` | Running, and no output since it was first seen, for more than 2 minutes (`GRACE_S` in `monitor.py`): the brief may be pasted but not submitted. Read the terminal (`worker-read --dispatch <id> --source terminal`); if the brief sits unsent at the prompt, send Enter once: `orca terminal send --terminal <terminal> --enter`. Once per worker; after that it takes the `stuck` path. |
| `stuck` | `nudge` | No new output for two checks. `send --to dispatch:<id> --subject "Status" --body "Report what you are doing and continue."` |
| `stuck` | `restart` | Silent after the nudge. `worker-stop`, then retry the task on the next executor ([recovery.md](recovery.md)). |
| `stuck` | `escalate` | Restarted twice and still stuck. Tell the operator what the worker was doing (`worker-read`) and wait. |
| `needs_answer` | `answer` | `reply` only if the approved plan already answers it. If it does not, do nothing now: the next pass escalates. |
| `needs_answer` | `escalate` | Show the question to the operator; their answer goes back with `reply`. Never allow a permission prompt yourself; `deny` is allowed. |
| `exited` | `retry` | The worker ended without `worker_done`. First look in its worktree: with changes there, run `coordinator.py qa` ([recovery.md](recovery.md)) and retry only if QA fails. Only with nothing to verify: `worker-stop` it first, then `task-update --status failed`, `worker-release`, retry with the next attempt. |
| `waiting_capacity` | `none` | Queued for machine capacity. Say so in the report; it is not stuck and not failed. A review waiting for a slot counts too. |
| `limit` | `block_executor` | Usage limit: block that executor ([SKILL.md](../SKILL.md)), then retry. Confirm with the operator first; detection is not tested. |

## Asking the operator

Every `ask_operator`, `escalate` or `pause` is raised **once**, as a question with choices, your recommendation
first. In a plain Claude Code session that is the interactive question prompt; in bot mode, the bot's item set
to "needs you" with the options ([bot-mode.md](bot-mode.md)). A step only the operator can do gets a "done"
choice. Record it with `ledger.py add --event escalated --detail <question>` so `status.py --waiting` and the
panel list the task under "waiting on operator"; the operator's answer is recorded with `--event resumed`. Do not ask
again on the next pass for the same case, and do not open a prompt for a plain capability question (answer it
in the report). Do not tuck the question into a long report: it is its own prompt.

`none` with "waiting for the operator" means the case was already escalated; do not repeat it. When a
worker makes progress again, the script starts that task's checks from scratch.

## Watcher scripts

Any shell you write around the pass must run on macOS and Linux: prefer `find -mmin` over `-newermt`, and
check a flag on both before relying on it. A watcher that only prints "working" because nothing changed is the
failure this pass exists to catch: show the time since the last output, as `status.py` does.

## Seeing it

`python3 scripts/status.py --plan plan.json --accepted <ids> --review-pending <ids> --snapshot
.orca-orchestrator/snapshot.json --state .orca-orchestrator/monitor-state.json` prints five groups
(waiting on operator, not started, in progress with how long each worker has been silent, done, attention),
each task with its title; `--waiting` takes `ledger.py waiting --file L`. It reads the same files
as the pass and never calls Orca.

## What it does not do

- It reads output, not intent: a worker repeating the same line forever looks like progress.
- It does not run itself. Without the coordinator running the pass, nothing watches the workers.
- Not run against real workers yet: it is covered by unit tests only.
