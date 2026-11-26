"""Close one accepted task: integrate, end its workers, then remove the worktree. Stdlib only.

Order matters. Workers never commit, so removing the worktree before `integrate.py` runs loses the work;
and a worktree or terminal left open keeps using memory. Removing a worktree while any dispatch of the task
(a follow-up included) is still open raises a false "worker lost" alert, so every dispatch is ended first.

  python3 scripts/close_task.py --ledger L --task T-1 --worktree PATH --branch integ --message TEXT \
         --dispatch D1 [--dispatch D2 ...] [--base REF]

Refuses unless the ledger says the task is accepted. If integration fails, or a worker cannot be ended,
nothing further happens and the worktree stays. `--base` creates the branch from that ref when it is missing.
Prints JSON {ok, step, error, integrate}. Exit 0 when ok, 1 when not, 2 on bad input.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import integrate as integ  # noqa: E402
import ledger  # noqa: E402


def orca(args):
    """The one place that calls Orca. Returns the exit code."""
    return subprocess.run(["orca", *args], capture_output=True, text=True).returncode


def close(ledger_path, task, worktree, branch, message, dispatches, base=None, run=orca, integrate=integ.integrate):
    res = {"ok": False, "step": "check", "error": None, "integrate": None}
    if task not in ledger.state(ledger.read(ledger_path))["accepted"]:
        res["error"] = f"{task} is not accepted in the ledger: nothing closed"
        return res
    if base and subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/heads/{branch}"], cwd=worktree,
                               capture_output=True).returncode:
        subprocess.run(["git", "branch", branch, base], cwd=worktree, capture_output=True)
    res["step"] = "integrate"
    res["integrate"] = r = integrate(worktree, branch, message)
    if not r["ok"]:
        res["error"] = f"integration failed, worktree kept: {r['error']}"
        return res
    res["step"] = "end workers"
    for d in dispatches:
        if run(["orchestration", "worker-release", "--dispatch", d]):  # not settled: stop it, then release
            run(["orchestration", "worker-stop", "--dispatch", d])
            if run(["orchestration", "worker-release", "--dispatch", d]):
                res["error"] = f"worker {d} could not be ended, worktree kept"
                return res
    res["step"] = "remove worktree"
    if run(["worktree", "rm", "--worktree", f"path:{worktree}", "--delete-branch"]):
        res["error"] = "orca worktree rm failed"
        return res
    res.update(ok=True, step="done")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(prog="close_task")
    for n in ("ledger", "task", "worktree", "branch", "message"):
        ap.add_argument(f"--{n}", required=True)
    ap.add_argument("--dispatch", action="append", default=[], help="every dispatch of the task, follow-ups included")
    ap.add_argument("--base")
    a = ap.parse_args(argv)
    if not os.path.isdir(a.worktree) or not a.dispatch:
        print("error: --worktree must be a directory and at least one --dispatch is needed", file=sys.stderr)
        return 2
    r = close(a.ledger, a.task, a.worktree, a.branch, a.message, a.dispatch, a.base)
    print(json.dumps(r, indent=2))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
