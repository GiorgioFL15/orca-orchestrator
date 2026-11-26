# QA and review

A worker's `worker_done` with outcome `succeeded` only means the worker thinks it is done. A task is
**accepted** when all of these hold:

1. `scripts/verify.py` passes on the task's worktree.
2. For a `risk: high` task, the read-only review approves.

Only then does it count in `pick.py ready --accepted`, and only then may its dependents' gates be resolved.
A QA failure blocks acceptance; it is never a warning.

## Running verify.py

`verify.py` takes the plan task as-is: save the task's entry from `plan.json`, unchanged, as its own JSON
file (for example `T-1.task.json`) and run:

```sh
python3 scripts/verify.py --worktree <worktree> --task T-1.task.json \
  --base "$(git -C <worktree> merge-base <base-branch> HEAD)"
```

A string check is named after its command; an object check without `name` is named after its `cmd`.
Each check times out after 300 seconds unless the object sets `timeout_s`. A malformed check fails.

- `--worktree`: the worker's worktree. Find its path with `orca worktree list --json` or
  `orca worktree show --worktree <selector> --json`.
- `--base`: the commit the worktree started from, always computed as above, where `<base-branch>` is the
  `--base-branch` you passed to `worker-start`. Never pass the branch name itself: if that branch (the
  integration branch for a dependent that needed its dependencies' files) moves later, a diff against its
  name picks up the reverse of the new commits. Never pass the worktree's current commit either: it
  already contains any commit the worker made, so those changes would count as base.
- `--forbidden`: comma-separated paths no task may touch. Default `.git/,.env`. Add your own, such as
  lock files or deploy config, and pass the same list for every task.

It prints JSON (`passed` plus one entry per check) and exits 0 on pass, 1 on fail. Run it yourself, from
the coordinator's shell, outside the worker. It runs these checks in order:

| Check | Fails when |
|---|---|
| `git_integrity` | The worktree has commits beyond `--base`, or is on `main` or `master` (workers must not commit); a tracked file is marked assume-unchanged or skip-worktree; or a `.gitignore` or `.gitattributes` (in any letter case) is new or changed, ignored ones included (see the limits below). |
| `scope` | A changed or untracked file is outside the task's `touch_paths`, or inside a forbidden path, or `touch_paths` is not a list of non-empty strings. |
| `secret_scan` | An added line or a new file matches a known secret pattern. Matches are redacted in the output. |
| each task check | The command exits non-zero or runs past its timeout. Output is redacted and cut to the tail. |

A verifier step that cannot run (for example a git error) fails; it never passes by default. Every
untracked file up to 512 MiB is scanned for secrets whatever its content; a larger one fails
`secret_scan`.

Limits of `verify.py`:

- A tool cache's own `.gitignore` is allowed: one whose only rule is `*`, directly inside a directory named
  `.pytest_cache`, `.mypy_cache`, `.venv`, `venv` or `.ruff_cache`. Files inside such a directory are not
  seen by `scope` or `secret_scan`. They are never committed, but they can influence the task's checks.
- A directory that is already ignored as a whole, such as `node_modules/` when the base's `.gitignore`
  lists it, is not looked into: the `.gitignore` and `.gitattributes` files packages ship there do not fail
  `git_integrity`, and nothing in it is seen by `scope` or `secret_scan`.
- Files git ignores are not seen by `scope` or `secret_scan`: `scope` reads `git status`, which skips them.
  Generated files such as `__pycache__/` are out of scope only when the repository's own `.gitignore`
  (committed in the base) ignores them. A repository without one fails `scope` on every `__pycache__` or
  `.pyc` a worker or a check leaves behind; add the rule to the repository first (see
  `examples/toy-repo/.gitignore`). `retry.py` classes that case as a `coordinator` fix: delete the files and
  run `verify.py` again. The same rule means a base `.gitignore` that lists `.env` hides a worker's `.env`.
- Any other new or changed `.gitignore` or `.gitattributes` fails, even an ignored one. A task that must
  change one cannot pass `verify.py`; the operator checks it by hand.
- Nested git repositories inside touch paths are not scanned.

**Trust boundary.** `verify.py` and `fingerprint.py` run git with the worktree's fsmonitor hook, untracked
cache and replace refs turned off, and set their own diff prefixes, so those settings cannot run a
command through them or hide a change. Beyond that, verify trusts the repo's git metadata that workers
cannot be stopped from changing: other git config such as filter drivers, `core.excludesFile` and
`core.worktree`; `info/exclude` and `info/attributes`; refs; the worktree's `.git` file. Git runs any
filter driver configured there during verify, and each of these can hide a change. A worker running as
the same OS user can also edit this checkout. Isolate workers if that is in your threat model, and keep
the worktree's `.git` file and the repository's git directory read-only to workers: a worker that can
rewrite them can make verify pass.

## What the messages and defaults mean

- Every scope and secret failure says the rule that fired and the usual fix, so the retry does not repeat
  the same approach. Only the exit code of a check decides pass or fail; the printed tail is for reading, and
  text from a test runner is never evidence (output may be truncated or rewritten by the environment). When a
  runner can write a structured report, make the check read it and exit non-zero on failure.
- Forbidden paths default to `.git/`, `.env` and `.env.*` at any depth. `.env.example`, `.env.sample` and
  `.env.template` are allowed by default as scaffold files. Change both lists with `--forbidden` and `--allow`.
- A security scanner that needs a normal checkout can fail inside a worktree, where `.git` is a file. Run it
  from the main checkout on the accepted files, or use the package manager's own audit; do not skip it.
- The repository's own commit hooks may run a full suite that needs services the worktree does not have.
  `scripts/integrate.py` commits with `--no-verify`, and only after `verify.py` passed on that worktree: the
  verified checks are the evidence, so record the passing verdict with the commit. Never use it without
  the operator's authorization to commit.

## Integrating and conflicts

- Keep the integration branch out of every worktree: `integrate.py` refuses a checked-out branch. A detached
  worktree at its tip, updated (`git checkout --detach <branch>`) after each integration, is a way to look at it.
- A file every task only appends to (a changelog, an index of docs) conflicts on every integration. The
  coordinator, never a worker, may set `merge=union` for that one file in the repository's `info/attributes`.
  `info/attributes` is outside what `verify.py` trusts, so set it before the run and keep workers away from it.
- A lockfile is never `union`-merged: regenerate it with the package manager after integrating, then commit it
  as its own step the operator authorizes.
- On any other conflict `integrate.py` leaves the branch as it was: ask the operator.

## The target repository's own gate

An outside reviewer applies the target repository's lint and static-analysis rules, which the QA scripts do not
know. Put the rules in every brief, and put the repository's own gate command in the task's `checks`, so QA
sees what the reviewer would see.

## After the verdict

- **Pass, low or medium risk:** the task is accepted. Move its card to `done` (`CONTRACT.md` in the
  `connectors/` folder at the root of the orca-orchestrator checkout). For each task that depends on it,
  resolve that task's gate with `gate-resolve` once all of its dependencies are accepted.
- **Pass, high risk:** start the review below. Dependents keep waiting.
- **A dependent needs this task's files:** before it starts, the operator-approved step commits this
  task's accepted changes onto the integration branch (see "Dependencies are ordering only" in
  [SKILL.md](../SKILL.md)): `python3 scripts/integrate.py --worktree <path> --branch <integration branch>
  --message <text>`. It prints `{ok, commit, ...}`; `commit` is the dependents' `--base-branch` tip. On a
  conflict it leaves the branch as it was (`ok: false`, the files in `conflicts`): ask the operator. The branch
  must not be checked out anywhere. Without the operator's authorization nothing is committed.
- **Fail:** `task-update --id <task> --status failed --result "<failed checks>"`, then retry with the
  findings ([recovery.md](recovery.md)). There is no cap: it is retried until it passes. Its card stays `doing`
  with the attempt count and the reason in `result`.

Release the worker (`worker-release`) once the verdict is recorded, and refill the slot at once.

## Read-only review for high-risk tasks

1. Before the review, record the worktree's fingerprint:
   `python3 scripts/fingerprint.py --worktree <worktree>`. It prints one sha256 over HEAD, the binary diff
   of tracked files and the content of every untracked, not ignored file (a worker's new files are
   untracked, since workers never commit). Exit 2 means it cannot read the worktree; the review fails.
2. Create a review task with `task-create`. Its spec: review the change in that worktree against the
   task's `change` and `acceptance`; do not edit, create or delete any file; report `worker_done` with
   outcome `succeeded` to approve, or `failed` with the requested changes.
3. Start it in the same worktree: `worker-start --task <review task> --worktree path:<worktree> --agent
   ... --model ...`. Pick the reviewer as described in [executors.md](executors.md).
4. When it reports, run `fingerprint.py` again. A different digest fails the review, whatever the
   reviewer said. Files covered by `.gitignore` are not part of the fingerprint.
5. Approved and unchanged: the implementation task is accepted; resolve its dependents' gates as above.
   Changes requested: reopen the implementation task with the reviewer's findings as a new attempt. It
   counts as one more attempt.

## Whole-result review

After the last task is accepted and integrated, start one more read-only review over the whole integrated
branch (same fingerprint rule as above), not over a single task: it is the check that the pieces work together.

## What the coordinator never does

- Accept a task because the worker said it passed its own tests.
- Resolve a gate before the dependencies pass QA.
- Commit, push, merge or deploy without the operator's authorization.
