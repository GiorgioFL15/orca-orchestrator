# Toy repo

A two-task example to try orca-orchestrator on something tiny.

- `plan.json`: T-1 adds `src/greeting.py`, T-2 adds `src/farewell.py`, each with a unittest check. T-2
  depends on T-1 for ordering only: it does not use T-1's files, so no integration branch is needed.
- `executors.example.json`: an example executor ladder. The ids are illustrative; replace them with what
  `python3 scripts/executors.py discover` prints on your machine.
- `.gitignore`: keeps `__pycache__/` out of the worktrees, so QA sees only the workers' files. Keep it when
  you copy the folder: `verify.py` fails any generated file the repository does not ignore as out of scope.

To run it, copy this folder somewhere outside the orca-orchestrator checkout, make it a git repository with
one commit, add it to Orca, and ask the coordinator to run `plan.json` on it (see the main README's
quickstart). `tests/test_flow.py` runs this same plan against a stub Orca.
