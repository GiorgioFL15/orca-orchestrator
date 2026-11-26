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
| The scheduled monitor firing | `needs_answer` with the question in the snapshot, `snapshot` with a pending question or `agent_wait` |
| Climbing the ladder: 2 failures on the cheap executor, the 3rd attempt on the next | Failure triage as written in [recovery.md](recovery.md) (unit tests only); `coordinator.py retry` with a `pause` or a `coordinator` triage; a `risk: high` task through `qa` |
| A pause at the optional `max_attempts` and its resume (`resumed`), accepted afterwards | |
| `retry.py brief --fresh` and `close_task.py` with real workers | |
| A worker stopped waiting for an answer: verdict `stuck`, nudge, the coordinator answered, task accepted | |
| Closing in the order above, panel file refreshed | |
| A fourth run on Orca 1.4.277 using only `step.py`, `coordinator.py`, `close_task.py` and `panel.py`: `coordinator.py start` for 2 tasks in parallel (one spec generated from the plan, one given as a file), `snapshot` with one active worker running, `qa` accepting one task and rejecting the other, `retry` redispatching with `brief --fresh`, the new attempt accepted, `close_task.py` on both | |

One task paused at the `max_attempts` limit for a reason the coordinator could have fixed alone: generated
files (`__pycache__`) left out of scope. That is the case that motivated failure triage, and why the retry
brief now ends with a line about generated files.

## One run, step by step

`scripts/coordinator.py` is the glue between `step.py` and Orca: four subcommands, all by argument, state in
one directory (here `.orca-orchestrator`: `map.json`, `ledger.jsonl`, specs, verdicts, `snapshot.json`).
Each prints JSON with `ok` and a `next` sentence. Below, `P` is the approved `plan.json`, `E` the confirmed
`executors.json`, `R` the Orca repo selector (`id:<id>` or `path:<path>`), `S=.orca-orchestrator`.

1. **Decide.** `python3 scripts/step.py --plan P --executors E --ledger S/ledger.jsonl` prints actions.
2. **Start** each `start` action: `python3 scripts/coordinator.py start --plan P --state-dir S --task T-1
   --executor claude:haiku --attempt 1 --base main --repo R`. It starts a worker in a new worktree with a
   spec generated from the plan (or your `--spec FILE`), records dispatch, worktree, executor and base commit
   in `map.json`, and writes `started` to the ledger.
3. **Sleep** on `orca orchestration check --wait --types worker_done,question,escalation`. Answer questions
   from the plan or the operator.
4. **QA** on `worker_done`: `python3 scripts/coordinator.py qa --plan P --state-dir S --task T-1`. It runs
   `verify.py` against the recorded base, saves `verdict-T-1.json` and records `accepted` (a `risk: high`
   task records `review_pending` instead: review it, then `ledger.py add --event accepted`) or
   `attempt_end` with the executor and `qa_failed`.
5. **Retry** after a failure: `python3 scripts/coordinator.py retry --plan P --executors E --state-dir S
   --task T-1 --base main --repo R`. It runs `retry.py`: `pause` records `paused` and dispatches nothing; a
   `coordinator` triage prints the generated files to delete (clean them, run `qa` again); otherwise it asks
   `step.py` for the executor and, only if one can start, ends the old worker, removes its worktree and
   starts the next attempt with `retry.py brief --fresh`. A worker that exited without reporting is recorded
   first with `ledger.py add --event attempt_end --outcome exited --executor <id>`.
6. **Close** an accepted task with `close_task.py` (above), then `panel.py`, then back to step 1.
7. **Watch.** Schedule an automation of the bot every `monitor_minutes`; the prompt is: "Run `python3
   scripts/coordinator.py snapshot --state-dir S`, then `python3 scripts/monitor.py tick --plan P --snapshot
   S/snapshot.json --state S/monitor-state.json`, and carry out each action as monitor.md says (nudge with
   `send --to dispatch:<id>`, restart through `coordinator.py retry` after recording `exited`). Do nothing
   else. When no task is active, remove this automation."

`snapshot` covers each active task (the ledger says started or review pending): `worker-show` for the state
and the wait flag, `worker-read` for the output tail. A worker that already finished is left out: it waits
for `qa`, which is not a stall.

**Limit: the pending question.** Orca does not put a worker's question in `worker-show`. `snapshot` looks for
it in the unread `question` mail (`check --peek --types question --full`) and matches it to the worker by
dispatch id or terminal handle. The mail is gone from that view once a consuming `check` has returned it, so
answer or escalate a question in the same pass that read it. `agent_wait` (`waitingOnHuman` is `true`, or
`observation.agentWait` is set) still flags the worker, and `monitor.py` escalates it even without the text.
The answer shapes of `worker-start`, `worker-show` and `worker-read` were seen with real workers on Orca
1.4.277 and `coordinator.py` read them correctly. The `check --peek` answer for a question is still read
defensively and has not been seen with a real waiting worker.

Two limits seen in that run: `start` cannot name the worktree (Orca gives it a random name), and it does not
link the worker to a bot item (`worker-start --item`).
