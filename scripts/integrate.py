"""Put one accepted task's changes onto the integration branch. Stdlib only.

Run it only after `verify.py` passed on the worktree and the operator authorized the integration branch.
It commits the worktree (hooks skipped, see qa-and-review.md), cherry-picks that commit onto the branch in
a throwaway checkout, and prints the branch's new tip: the `--base-branch` of the dependents. On a conflict
it aborts, leaves the branch exactly as it was and says so.

Usage: python3 scripts/integrate.py --worktree PATH --branch NAME --message TEXT
Prints JSON {ok, commit, branch_before, error, conflicts}. Exit 0 when ok, 1 when not, 2 on bad input.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile


def _git(cwd, *args, check=True):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and p.returncode:
        raise RuntimeError(f"git {args[0]} failed: {(p.stderr or p.stdout).strip()}")
    return p


def _checked_out(wt, branch):
    out = _git(wt, "worktree", "list", "--porcelain").stdout.splitlines()
    return f"branch refs/heads/{branch}" in out


def integrate(worktree, branch, message):
    res = {"ok": False, "commit": None, "branch_before": None, "error": None, "conflicts": []}
    try:
        before = _git(worktree, "rev-parse", "--verify", f"refs/heads/{branch}").stdout.strip()
        res["branch_before"] = before
        if _checked_out(worktree, branch):  # moving a checked-out branch would leave that checkout stale
            raise RuntimeError(f"branch {branch} is checked out in a worktree; use a branch nobody has checked out")
        if not _git(worktree, "status", "--porcelain", "-uall").stdout.strip():
            raise RuntimeError("nothing to commit in the worktree")
        _git(worktree, "add", "-A")
        _git(worktree, "commit", "--no-verify", "-q", "-m", message)
        pick = _git(worktree, "rev-parse", "HEAD").stdout.strip()
        tmp = tempfile.mkdtemp(prefix="orca-orchestrator-integrate-")
        try:
            _git(worktree, "worktree", "add", "--detach", tmp, before)
            try:
                p = _git(tmp, "cherry-pick", pick, check=False)
                if p.returncode:
                    res["conflicts"] = sorted(_git(tmp, "diff", "--name-only", "--diff-filter=U").stdout.split())
                    _git(tmp, "cherry-pick", "--abort", check=False)
                    raise RuntimeError("conflict: the branch was left as it was")
                new = _git(tmp, "rev-parse", "HEAD").stdout.strip()
                _git(worktree, "update-ref", f"refs/heads/{branch}", new, before)  # only if nobody moved it
                res.update(ok=True, commit=new)
            finally:
                _git(worktree, "worktree", "remove", "--force", tmp, check=False)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            _git(worktree, "worktree", "prune", check=False)
    except (RuntimeError, OSError) as e:
        res["error"] = str(e)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(prog="integrate")
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--branch", required=True)
    ap.add_argument("--message", required=True)
    a = ap.parse_args(argv)
    if not os.path.isdir(a.worktree):
        print("error: --worktree is not a directory", file=sys.stderr)
        return 2
    r = integrate(a.worktree, a.branch, a.message)
    print(json.dumps(r, indent=2))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
