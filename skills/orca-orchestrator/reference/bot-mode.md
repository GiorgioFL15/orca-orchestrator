# Bot mode

The coordinator can be a bot: an Orca agent that runs [the loop](loop.md) itself. `step.py` decides, the bot
dispatches with `worker-start`, then sleeps; each `worker_done` wakes it, it runs `verify.py`, records the
result in the ledger and goes back to `step.py`.

## The monitor is a scheduled automation

A sleeping bot cannot run the monitor pass. Schedule an automation of the bot that runs
[monitor.md](monitor.md) every `monitor_minutes` and acts on what it prints. It is the same pass, only
triggered by a timer instead of by the coordinator remembering.

## Closing an accepted task

When the ledger says `accepted`, run `python3 scripts/close_task.py --ledger L --task T --worktree PATH
--branch B --message TEXT --dispatch D [--dispatch D2 ...]`. Pass every dispatch of the task, follow-ups
included. The order is fixed, and the script stops at the first step that fails:

1. **Integrate** (`integrate.py`). Workers never commit, so the work exists only in the worktree: removing
   it first loses it. On a conflict the branch and the worktree stay as they were.
2. **End the workers.** Each dispatch is released, or stopped and then released. Removing a worktree under
   an open dispatch (a follow-up included) makes Orca raise a false "worker lost" alert.
3. **Remove the worktree.** Open worktrees and terminals keep using memory.

It refuses a task the ledger does not call accepted. `--base REF` creates the branch from that ref when it
does not exist yet.

## The panel file

`python3 scripts/panel.py --plan plan.json --ledger L --out panel.json [--notes notes.json]` writes
`{key, title, tasks: [{id, title, status, note, wave}]}` for a dashboard, replacing the file atomically.
`status` is `pending`, `running`, `done` or `attention` (paused); `wave` is the task's depth in the
dependency graph. Run it after every ledger change. `status.py` is the text view for a person.

## What was seen

Three runs on 2026-11-26 with real workers and a bot coordinator.

| Seen with real workers | Not seen |
|---|---|
| 3 parallel tasks, each accepted on the first attempt | The monitor restarting a worker (`restart`) and escalating |
| 4 tasks, one dependency integrated onto a branch (`integrate.py`) | The usage-limit fallback |
| Two QA rejections, retried and accepted | The high-risk review |
| The scheduled monitor firing | `needs_answer` with the question in the snapshot |
| Climbing the ladder: 2 failures on the cheap executor, the 3rd attempt on the next | Failure triage as written in [recovery.md](recovery.md) (unit tests only) |
| A pause at the optional `max_attempts` and its resume (`resumed`), accepted afterwards | |
| `retry.py brief --fresh` and `close_task.py` with real workers | |
| A worker stopped waiting for an answer: verdict `stuck`, nudge, the coordinator answered, task accepted | |
| Closing in the order above, panel file refreshed | |

One task paused at the `max_attempts` limit for a reason the coordinator could have fixed alone: generated
files (`__pycache__`) left out of scope. That is the case that motivated failure triage, and why the retry
brief now ends with a line about generated files.
