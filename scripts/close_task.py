"""Close one accepted task: integrate, end its workers, then remove the worktree. Stdlib only.

Order matters. Workers never commit, so removing the worktree before `integrate.py` runs loses the work;
and a worktree or terminal left open keeps using memory. Removing a worktree while any dispatch of the task
(a follow-up included) is still open raises a false "worker lost" alert, so every dispatch is ended first.

  python3 scripts/close_task.py --ledger L --task T-1 --worktree PATH --branch integ --message TEXT \
         --dispatch D1 [--dispatch D2 ...] [--base REF]

Refuses unless the ledger says the task is accepted. If integration fails, or a worker cannot be ended,
nothing further happens and the worktree stays. `--base` creates the branch from that ref when it is missing.
Prints JSON {ok, step, error, integrate}. Exit 0 when ok, 1 when not, 2 on bad input.

  python3 scripts/close_task.py sweep --state-dir D

The plan-close sweep. It reads D/map.json, the worktrees and dispatches this run created, and handles what is
still there: a worktree with no changes (git status clean, HEAD still at the recorded base) has its dispatch
released or stopped and is removed; a worktree with changes is listed and left alone. A worktree that is not in
map.json is never looked at. Prints JSON {ok, removed, kept, gone}; exit 1 when something could not be ended.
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


def end_dispatch(d, run):
    """Release a dispatch; when it is not settled, stop it and release again. Returns the exit code (0 = ended)."""
    if run(["orchestration", "worker-release", "--dispatch", d]):
        run(["orchestration", "worker-stop", "--dispatch", d])
        return run(["orchestration", "worker-release", "--dispatch", d])
    return 0


def _git(wt, *args):
    p = subprocess.run(["git", *args], cwd=wt, capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else None


def sweep(state_dir, run=orca):
    with open(os.path.join(state_dir, "map.json"), encoding="utf-8") as f:
        m = json.load(f)
    res = {"ok": True, "removed": [], "kept": [], "gone": []}
    for tid, e in sorted(m.items()):
        wt = e["worktree"]
        if not os.path.isdir(wt):
            res["gone"].append(tid)  # already closed
        elif _git(wt, "status", "--porcelain") != "" or _git(wt, "rev-parse", "HEAD") != e.get("base"):
            res["kept"].append({"task": tid, "worktree": wt, "reason": "has changes (or git could not say): not removed"})
        elif end_dispatch(e["dispatch"], run) or run(["worktree", "rm", "--worktree", f"path:{wt}", "--delete-branch"]):
            res.update(ok=False)
            res["kept"].append({"task": tid, "worktree": wt, "reason": "its dispatch or worktree could not be ended"})
        else:
            res["removed"].append({"task": tid, "worktree": wt, "dispatch": e["dispatch"]})
    return res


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
        if end_dispatch(d, run):
            res["error"] = f"worker {d} could not be ended, worktree kept"
            return res
    res["step"] = "remove worktree"
    if run(["worktree", "rm", "--worktree", f"path:{worktree}", "--delete-branch"]):
        res["error"] = "orca worktree rm failed"
        return res
    res.update(ok=True, step="done")
    return res


def main(argv=None):
    if (argv if argv is not None else sys.argv[1:])[:1] == ["sweep"]:
        ap = argparse.ArgumentParser(prog="close_task sweep")
        ap.add_argument("sweep")
        ap.add_argument("--state-dir", required=True)
        try:
            r = sweep(ap.parse_args(argv).state_dir)
        except (OSError, ValueError, KeyError) as ex:
            print(f"error: {ex!r}", file=sys.stderr)
            return 2
        print(json.dumps(r, indent=2))
        return 0 if r["ok"] else 1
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
