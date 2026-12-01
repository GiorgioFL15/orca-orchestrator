# orca-orchestrator

A Claude Code skill that turns a task board into an approved plan and runs it as supervised AI coding
workers (Claude and Cursor) in Orca. Independent tasks run in parallel in isolated worktrees, each on the
first fitting executor on an operator-confirmed, cheapest-first ladder, and a task is accepted only after
QA scripts pass on its worktree.

## How it works

1. **Board.** With the operator, read what there is to do from the board (Notion, Jira or Trello
   [connector contract](connectors/CONTRACT.md)). A card never starts work on its own.
2. **Plan.** Write `plan.json`: per task, the paths it may touch, its dependencies, its checks, its
   complexity and its risk. `scripts/schema.py` validates it.
3. **Approve.** The operator approves the tasks, dependencies, executors and reviews. Nothing runs before
   that yes.
4. **Run in parallel in worktrees.** Each ready task starts as an Orca worker in its own worktree, on the
   first executor of the ladder that can take it. The coordinator refills a free slot (see Known limits).
5. **Verify, then accept.** `scripts/verify.py` checks git integrity, scope, secrets and the task's own
   checks on the worktree. Only a pass accepts the task (high risk: after a read-only review), and only
   accepted tasks release their dependents. A failed task is retried until it passes, moving up the
   executor ladder after repeated failures; it is never given up on.
6. **Monitor.** A watchdog pass runs on an interval you set per task (default 5 minutes). It sorts each
   worker into working, stuck or waiting for an answer, tries to fix it (a nudge, an answer from the plan,
   a restart on the next executor) and only then hands it to the coordinator and you.

The full method is the skill: [skills/orca-orchestrator/SKILL.md](skills/orca-orchestrator/SKILL.md).

## Requirements

- The Orca CLI (`orca`). The skill is pinned to Orca 1.4.277.
- Claude Code, where the coordinator runs the skill.
- The worker CLIs you want to use: `claude` and/or `cursor-agent`.
- Python 3.12 or newer (the suite runs on 3.12, 3.13 and 3.14), standard library only. Nothing to install.
- git.

## Install

```sh
git clone <repo-url> orca-orchestrator && cd orca-orchestrator
mkdir -p ~/.claude/skills && cp -R skills/orca-orchestrator ~/.claude/skills/
```

The copied folder is the skill. The scripts, templates and connector docs stay in this checkout: start the
coordinator session from the checkout root, because the skill runs `python3 scripts/...` from there.

## Quickstart (toy repo)

```sh
cd orca-orchestrator                                          # this checkout
python3 scripts/schema.py plan examples/toy-repo/plan.json    # prints ok
python3 scripts/executors.py discover                         # what claude / cursor-agent offer here
cp examples/toy-repo/executors.example.json executors.json    # then set the ids discover printed
python3 scripts/schema.py executors executors.json            # prints ok
python3 scripts/pick.py ready --plan examples/toy-repo/plan.json   # T-1 (T-2 waits for it)
python3 scripts/pick.py executor --plan examples/toy-repo/plan.json --task T-1 --config executors.json
# the copy keeps examples/toy-repo/.gitignore, which ignores __pycache__
cp -R examples/toy-repo ../toy && git -C ../toy init -q && git -C ../toy add -A && git -C ../toy commit -qm base
# a target repo must ignore generated files itself (qa-and-review.md): without that, QA fails them as out of scope
# add ../toy as a repository in Orca, then in Claude Code, from this checkout:
# "Use the orca-orchestrator skill to run examples/toy-repo/plan.json on ../toy (no board)"
```

The toy run needs no board: with none, the skill skips the card steps.

## The executor ladder

- An executor is `provider:model`: `claude:<model>` or `cursor:<model>`. Each Cursor model is its own
  executor. Claude and Cursor are the only providers in v1.
- Models come from the CLIs at run time: `python3 scripts/executors.py discover` reads
  `cursor-agent --list-models`, and offers the `opus`, `sonnet` and `haiku` aliases when `claude` is
  installed. No model list is fixed in this repository; model names change too often.
- `python3 scripts/executors.py propose` suggests tiers (`cheap`, `standard`, `strong`) and a ladder,
  cheapest first. The tiers are a proposal from a name heuristic: no CLI reports cost or capability, so the
  operator confirms or adjusts each tier, `max_complexity` and the order.
- For each task, the first ladder entry that is allowed, not blocked and able to take the task's complexity
  wins. A high-risk task never goes to a `cheap` executor.
- When a worker hits a usage limit, `scripts/pick.py block` takes that executor out until a date and the
  next rung takes over.
- The ids in `templates/executors.json` and `examples/toy-repo/executors.example.json` are illustrative
  examples, not a list of models you have.

## What is tested

| Area | Level | Evidence |
|---|---|---|
| Scripts: `schema`, `executors`, `pick`, `verify`, `fingerprint`, `leakscan`, `monitor` | Unit tests | `tests/test_<script>.py` |
| Coordinator flow | Simulated with a stub Orca | `tests/test_flow.py` (with `tests/fake_orca.py`) |
| Notion connector | Tested manually on 2026-11-17 against a real database: create, find by key, update of status/executor/result. Not tested: `archive_card`, adopting existing cards, PR link | `connectors/notion.md`, [evidence](docs/evidence/real-run-2026-11-17.md) |
| Jira and Trello connectors | Contract defined, not tested. | `connectors/jira.md`, `connectors/trello.md` |
| Usage-limit detection (Claude and Cursor) | Not tested in this repository | None; `tests/test_flow.py` feeds the fallback an invented refusal text |
| Orca command flags | Checked by hand against `--help` on Orca 1.4.277 (2026-11-26); behaviors that `--help` does not show were not re-checked | `skills/orca-orchestrator/reference/orca-commands.md` |
| Orca gate and retry behaviors | Noted from earlier use; one real run on 2026-11-17 observed the request-id and `--deps` behaviors (see evidence); otherwise not covered by tests | `reference/orca-commands.md`, `reference/recovery.md` |
| Real end-to-end run with Orca and real workers | Recorded on 2026-11-17 on the toy plan (2 tasks, one Cursor and one Claude worker, both accepted by `verify.py`). Not exercised there: usage-limit fallback, the high-risk review, an integration branch, recovery | [docs/evidence/real-run-2026-11-17.md](docs/evidence/real-run-2026-11-17.md) |
| Parallel dispatch, verify failure and retry with real workers | Recorded on 2026-11-18: 4 independent tasks started together (2 Cursor, 2 Claude), 3 failed `verify.py` and were retried, all 4 accepted. Found and fixed a verify defect (bytecode left behind) | [docs/evidence/real-run-2026-11-18-parallel.md](docs/evidence/real-run-2026-11-18-parallel.md) |
| Usage-limit fallback, high-risk review and integration branch with real workers | not yet recorded | Unit tests and `tests/test_flow.py` only |
| Capacity check (`scripts/capacity.py`) | Parsers and the decision rule unit-tested; read live on macOS once. The 15% free-memory default is a guess, not measured against real parallel runs. Linux parsing is tested on a sample only; Windows is not measured | `tests/test_capacity.py` |
| Retry safeguards, `exclusive` and active tasks, `integrate.py`, `status.py`, QA rule messages, `.env*` rules, queued workers | Unit tests only (`integrate.py` against real git repositories). Not run with real workers | `tests/test_feedback_round.py`, `tests/test_verify.py` |
| The loop's pieces: `ledger.py`, `lock.py`, `step.py`, the end-to-end plan rule | Unit tests only (the lock against a live and a dead process). No script runs the loop against Orca; not run with real workers | `tests/test_loop_pieces.py`, `reference/loop.md` |
| Bot mode: a bot coordinator running the loop, `close_task.py`, `panel.py`, `retry.py brief --fresh` | Three real runs on 2026-11-26: parallel tasks; a dependency integrated; QA rejections retried and accepted; a ladder climb; a pause at the optional `max_attempts` and its resume; `close_task.py`; a stuck worker nudged and answered. A fourth run on Orca 1.4.277 with only `step.py`, `coordinator.py`, `close_task.py` and `panel.py`: 2 parallel starts (generated and file specs), a snapshot of a running worker, QA accepting and rejecting, a retry with `brief --fresh` accepted, both closed; `coordinator.py` cannot name the worktree or link a bot item. Not seen: the monitor restarting a worker and escalating, usage-limit fallback, high-risk review (also through `coordinator.py qa`), `coordinator.py retry` with a pause or a coordinator triage, `needs_answer` or `agent_wait` with the question in the snapshot, the `check --peek` answer for a question. Added since, unit tests only: the `escalated` event and the waiting-on-operator group, the self-refreshing panel (`--panel`), `since` and manual tasks, `not_started`/`submit`, `close_task.py sweep`, `lock.py status`. Glue scripts: unit tests (`coordinator.py` against a simulated Orca) | `tests/test_bot_mode.py`, `tests/test_coordinator.py`, `tests/test_wave_a.py`, [bot-mode.md](skills/orca-orchestrator/reference/bot-mode.md) |
| Failure triage (`retry.py` `triage`, pause on four identical failures, generated-files line in the brief) | Unit tests only. Not run with real workers; the third real run motivated it | `tests/test_feedback_round.py`, [recovery.md](skills/orca-orchestrator/reference/recovery.md) |
| Monitor (`scripts/monitor.py`) | Unit tests of the stuck, question, exit and interval rules. A real worker stopped for an answer was seen as `stuck`, nudged, then answered. Restart, escalation and `needs_answer` with the question are not seen with real workers | `tests/test_monitor.py`, `reference/monitor.md` |
| Platform | Built to run anywhere Python 3.12+, git and a POSIX shell run | The suite passes on macOS and on Linux (Python 3.12 and 3.13, in Docker). Windows: not tested; `verify.py` runs checks through `/bin/sh`, so use WSL or Git Bash |

## Known limits

- **Queue refill.** There is no driver script that runs the loop in v1: refilling a free slot at once depends on the
  coordinator following the skill. Acceptance does not; it rests on the QA scripts.
- **Dependencies are ordering only.** A dependent starts after its dependencies are accepted, from the same
  base branch, without their files. When it needs them, the operator authorizes an integration branch.
- **Nothing is committed, pushed or merged without the operator.** Workers never commit.
- **Trust boundary.** `verify.py` and `fingerprint.py` ignore the fsmonitor hook, untracked cache and
  replace refs a worker can set in its worktree. Beyond that, verify trusts the repo's git metadata that
  workers cannot be stopped from changing (other git config such as filter drivers, `core.excludesFile`
  and `core.worktree`; `info/exclude` and `info/attributes`; refs; the worktree's `.git` file). Git runs
  any filter driver configured there during verify. A worker running as the same OS user can also edit
  this checkout. Isolate workers if that is in your threat model, and keep the worktree's `.git` file and
  the repository's git directory read-only to workers: a worker that can rewrite them can make verify
  pass. See
  [qa-and-review.md](skills/orca-orchestrator/reference/qa-and-review.md) for the other limits of `verify.py`.
- **Orca version.** Pinned to Orca 1.4.277; see
  [orca-commands.md](skills/orca-orchestrator/reference/orca-commands.md). On another version, check the
  flags with `--help` first.

## Safety

- QA scripts decide acceptance, not the worker's report. A worker saying "done" only triggers
  `scripts/verify.py`.
- Before anything is published, `scripts/leakscan.py` runs with a private denylist kept outside the
  repository. The checklist is [docs/RELEASE.md](docs/RELEASE.md).
- No credentials in the repository. Connectors are contracts run with the operator's own MCP or API
  access; board ids live only in the git-ignored `.orca-orchestrator/board.json`.

## Contributing

Run the tests from the checkout root (standard library only):

```sh
python3 -W error::ResourceWarning -m unittest discover -s tests -t .
```

The Jira and Trello connectors are contracts nobody has run yet. The Notion connector has had one manual run. Contributions that run them against a
real board and add the tests and evidence are welcome. Before opening a pull request, also run
`python3 scripts/leakscan.py --root . --no-denylist`; it must exit 0.

## License

MIT. See [LICENSE](LICENSE).
