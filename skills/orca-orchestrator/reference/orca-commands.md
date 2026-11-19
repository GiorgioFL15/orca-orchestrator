# Orca commands used by this skill

Pinned to **Orca 1.4.258** (`orca --version`). Every command and flag below was checked against
`orca orchestration <command> --help` on that version. If your version differs, run `--help` before
relying on a flag. Add `--json` to every call so you can read the result.

The gate and request-id behaviors described below do not appear in `--help`. They are noted from earlier
use (Orca 1.4.225); not covered by tests in this repository. Re-check them if your version behaves
differently. Observed once: on 2026-11-17 a real run on Orca 1.4.258 accepted first-call self-generated
`--retry-request` ids for run-create, task-create, gate-create, gate-resolve and worker-start, and a task
created with `--deps` started `pending` and became `ready` after its gate was resolved. The
gate-released-early behavior and request-show were not exercised. See
`docs/evidence/real-run-2026-11-17.md`.

Response shapes have changed between versions (the run object returned flat, `worker-start` without
`effects`, renamed list fields). Read what you need defensively: the worktree path comes from `worker-show`
(its workspace) or `orca worktree list`, never from one field of `worker-start`. Check `orca --version`
against the pin before a run.

## Two rules the commands do not enforce for you

- **Dependencies are re-checked before each dispatch.** A task waits for its `--deps` and for its gates,
  but resolving a gate can make a task ready even when one of its dependencies is not completed. Before
  every `worker-start`, confirm yourself that every dependency of the task passed QA. Do not trust
  `task-list --ready` alone.
- **One gate per dependent task is enough.** A pending gate keeps the task blocked even after its
  dependencies complete; it holds the task until the coordinator's QA says yes. Resolve it only when all
  of that task's dependencies are accepted.

## Request ids

Mutating commands take `--retry-request <id>`. Generate the id yourself, record it before the call,
and pass it on the first call. A repeat with the same id replays the recorded result instead of acting
twice, and `request-show` tells you whether a call with that id took effect. A deterministic UUID works:

```sh
python3 -c 'import uuid,sys; print(uuid.uuid5(uuid.NAMESPACE_URL, sys.argv[1]))' "<plan-id>/<task-id>/start/<attempt>"
```

Orca also records a refused call under its id, so replaying the same id repeats the refusal. Use a new
attempt number only after the operator has dealt with the refusal.

## Run

| Command | Use |
|---|---|
| `run-create --objective <text> [--retry-request <id>]` | Create a Run and bind this terminal to it. |
| `run-current` | Show the Run bound to this terminal. |
| `run-use --id <run_id>` | Bind this terminal to an existing Run again (after a restart). |
| `run-show --id <run_id>` | Inspect one Run. |

A coordinator terminal is bound to one Run at a time; `run-create` and `run-use` move the binding.
Coordinate two plans from two terminals.

## Tasks and gates

| Command | Use |
|---|---|
| `task-create --spec-file <path> --task-title <text> [--deps '<json array of task ids>'] --retry-request <id>` | One per plan task, dependencies first. `--spec <text>` also works. |
| `task-list [--run <id>] [--status <s>] [--ready]` | Read task state. |
| `task-update --id <task_id> --status <s> [--result <text>] [--retry-request <id>]` | Statuses: `pending`, `ready`, `dispatched`, `completed`, `failed`, `blocked`. |
| `gate-create --task <task_id> --question <text> --retry-request <id>` | The QA gate of a dependent task. |
| `gate-resolve --id <gate_id> --resolution <text> [--retry-request <id>]` | Only after the dependencies pass QA. |
| `gate-list [--task <task_id>] [--status <s>] [--run <id>]` | Find a task's gate. |
| `dispatch-show --task <task_id> [--preamble]` | See the context Orca sends a worker with the task. |

## Workers

| Command | Use |
|---|---|
| `worker-start --task <task_id> --agent <claude\|cursor> --model <id> --worktree new-top-level --repo <selector> --base-branch <ref> [--name <name>] --retry-request <id>` | Start one supervised worker in a new worktree. |
| `worker-start --task <task_id> --worktree path:<path> --agent ... --model ... [--retry-of <dispatch_id>] --retry-request <id>` | Start again in an existing worktree. Creation flags (`--repo`, `--base-branch`, `--name`) are rejected there. |
| `worker-show --dispatch <id>` | One worker's state. `observation.agentWait` set means it waits on a prompt only a person can answer: healthy, not failed. |
| `worker-read --dispatch <id> [--limit <n>]` | Bounded output; still readable after release. |
| `worker-list [--run <id>] [--terminal-state <state>]` | All workers of the Run. Terminal state is separate from task status. |
| `worker-stop --dispatch <id>` | Stop a worker and its helpers. Never deletes the worktree. |
| `worker-release --dispatch <id>` | Close the terminal of a settled worker. Idempotent. Orca may also release it about 2 minutes after an accepted `worker_done`. |
| `request-show --request <id>` | Read-only: did that call take effect? `completed`, `pending` or `absent`. |

`worker-start` exits 0 when the worker is ready. It exits 1 for `failed` or `outcome_unknown` while
still printing structured JSON (stage, effects, residual resources, recovery commands). Read it and use
`request-show` before any retry. `--retry-of` needs `--task` naming the failed task and does not inherit
placement, so repeat the worktree, agent and model flags.

New worktrees run the repository's setup unless `--setup skip` is passed. A worker started in a new
worktree stays open after it finishes, so release it once QA is done.

## Mailbox

| Command | Use |
|---|---|
| `check --wait --types worker_done,question,escalation --timeout-ms <n>` | Block until a matching message arrives. Returns the whole unread batch and marks it handled. |
| `check --peek` | Look without consuming. A watcher script must only peek. |
| `reply --id <msg_id> --body <text>` | Answer a worker's question. |
| `send --to dispatch:<id> --subject <text> --body <text>` | Send guidance to a worker, such as QA findings on a retry. |
| `deny --dispatch <id> --prompt <approval_id> --reason <text>` | Refuse a worker's permission prompt. Only a person can allow one. |
| `inbox --terminal run:<run_id> --limit <n> --full` | Find mail after losing context. |

`check` without `--peek` consumes mail: only the coordinator itself runs it. If a `check` response is
lost, rerun it with the `--retry-request` it printed to get the same batch.

## Other commands used

- `orca worktree list [--repo <selector>] --json` and `orca worktree show --worktree <selector> --json`
  find a worker's worktree path for QA.
