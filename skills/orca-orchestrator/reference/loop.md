# The coordinator loop

Nothing in this checkout calls Orca for you: you carry out the actions. What the scripts give you is the
decisions, one lock and one record of what happened, so a loop that restarts, or a second coordinator,
does not lose or repeat work. Run with real workers
under a bot coordinator in two small plans: see [bot-mode.md](bot-mode.md) for what was and was not seen.

## One loop, one instance

Take the lock first, release it on exit: `python3 scripts/lock.py acquire --file .orca-orchestrator/coordinator.lock`
(exit 1: another live loop holds it, do not start; a lock of a dead process is taken over). When you run the
loop from a script, pass its pid with `--pid`; by default the parent process is recorded.

## The pass

1. `python3 scripts/step.py --plan plan.json --executors executors.json --ledger .orca-orchestrator/ledger.jsonl`
   prints actions: `start` (task, executor, attempt, retry), `pause` (tell the operator, then record
   `paused`), `coordinator_fix` (only generated files failed: clean the worktree, run `verify.py` again, record the new
   result; no dispatch), `ask_operator`, `wait` (capacity or `max_parallel`). It already applies readiness, `exclusive`,
   capacity, the executor ladder and the retry safeguards.
2. Carry each action out with the commands in [orca-commands.md](orca-commands.md). A retry brief comes from
   `retry.py brief`. A worker that died is stopped first: `worker-stop --dispatch <id>`, then restart it.
3. Record every transition: `python3 scripts/ledger.py add --file .orca-orchestrator/ledger.jsonl --task <id>
   --event <started|attempt_end|review_pending|accepted|paused|resumed> ...`. It prints the card update that
   event implies: apply it to the board right then, not later (`started` -> `doing`, `accepted` -> `done`,
   `paused` -> `blocked`, an attempt that ended -> `doing` with the reason). The board follows the ledger.
4. Run the monitor ([monitor.md](monitor.md)), then `check --wait`, then back to 1.

`ledger.py attempts --task <id>` is the `attempts.json` of `retry.py`; `ledger.py state` gives the accepted,
active, review-pending and paused sets for `pick.py ready` and `status.py`. After the operator deals with a
pause, record `resumed`: the task's attempt count starts over.

## What it does not decide

- A count of attempts never pauses a task. The same failure three times raises an `alert`; four times in a
  row pauses it for triage ([recovery.md](recovery.md)). `max_attempts` in the plan is a discouraged last resort.
- QA green per task does not prove the assembled system. See "End-to-end" in [plan-format.md](plan-format.md).
