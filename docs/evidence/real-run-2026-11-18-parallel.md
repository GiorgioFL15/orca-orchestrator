# Real parallel run, 2026-11-18

Observed once, by hand. Orca 1.4.262 (the skill is documented against 1.4.258), macOS, Claude Code as
coordinator. A scratch git repo with four independent toy tasks (`src/<name>.py` plus its unittest), each with
its own `touch_paths`, registered in Orca. `executor_hint`: `cursor:composer-2.5` on two tasks,
`claude:haiku` on two.

## What happened

- `scripts/capacity.py` printed `ok: true` (39% memory free). `pick.py ready` returned all four tasks.
- One `run-create`, four `task-create`, then four `worker-start` (`--worktree new-top-level`) issued
  concurrently from one script. All four succeeded on the first call and were running before the first
  `worker_done` arrived. This shows the workers overlapped; no timing was measured.
- `verify.py` on the four worktrees: one passed. Three failed `scope` with `src/__pycache__` and
  `tests/__pycache__`: the scratch repo had no `.gitignore` for them and the workers ran `unittest`. The
  verifier was right; the setup was at fault. The toy example in `examples/toy-repo` ignores them.
- Failure and retry, as documented in `recovery.md`: `task-update --status failed`, `worker-release`,
  `task-update --status ready`, `pick.py executor --failures <executor>` (one failure: same executor),
  `worker-start --worktree path:<same worktree>` without `--retry-of` and with a new request id, then `send`
  with the findings. All three retried workers removed the caches and reported success. This also ran in
  parallel.
- **Defect found:** `verify.py` itself left `__pycache__` behind, because the task check
  (`python3 -m unittest`) wrote bytecode. A task that had passed failed on the next verify of the same
  worktree. Fixed by running checks with `PYTHONDONTWRITEBYTECODE=1`; `test_checks_leave_no_bytecode_behind`
  fails without the fix. After the fix every worktree passed `verify.py` twice in a row, 4/4 checks.
- Monitor: one pass over the three running retried workers, built from `worker-show` and `worker-read`.
  All three came out `working`. Orca finished the tasks as `completed`.

## Not exercised

Stuck, question, exit and usage-limit cases with real workers (the monitor saw only `working`); the monitor's
mapping of Orca states to `exited`/`failed`; climbing the ladder after two failures (each task failed once);
`capacity.py` answering `ok: false` under real load; the high-risk review; an integration branch; recovery
of a lost response; a Linux run. `worker-release` answered `retained` for the three retried workers (its
reason mentions ownership); that was not investigated.
