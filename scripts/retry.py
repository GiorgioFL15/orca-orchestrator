"""Retry decisions and the retry brief. Stdlib only. This script decides; it never calls Orca.

A failed task is retried without a count cap, while the failure keeps changing. Safeguards against a blind loop:
the same failure twice in a row moves the task up the ladder at once; the same failure SAME_PAUSE times in a
row pauses the task ("same failure, needs triage"); workers that keep dying at start pause it for the
operator; an optional plan `max_attempts` is a last resort, discouraged. `triage` says who acts on the last
failure: "develop" (back to a worker with the findings), "coordinator" (only generated files out of scope:
delete them and run verify again, no new dispatch) or "operator" (the task is paused).

  python3 scripts/retry.py next --attempts attempts.json [--max-attempts N]
  python3 scripts/retry.py brief --plan plan.json --task T-1 --verdict verdict.json --attempt 2

attempts.json is one record per finished attempt, oldest first:
  {"executor": "claude:haiku", "outcome": "qa_failed", "verdict": <verify.py output>}
`outcome` is `qa_failed`, `exited` (the worker ended without reporting done, or died at start) or `limit`
(a usage limit: not the task's fault, never counted).
"""
import argparse
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pick import FAILS_PER_EXECUTOR  # noqa: E402

SAME_FAILURE = 2   # identical failures in a row before the executor counts as worn out
DYING_STREAK = 3   # workers in a row that exited without reporting
ALERT_STREAK = 3   # identical failures in a row that deserve the operator's attention
SAME_PAUSE = 4     # identical failures in a row: stop redispatching (two per executor on two executors)
GENERATED = re.compile(r"(^|/)(__pycache__(/|$)|\.DS_Store$)|\.pyc$")


def signature(attempt):
    """Hash of what failed, ignoring numbers (timings, line numbers). None when there is nothing to compare."""
    checks = (attempt.get("verdict") or {}).get("checks") or []
    failed = sorted((c["name"], re.sub(r"[\d\s]+", "", c.get("detail", ""))[:200]) for c in checks if not c["passed"])
    return hashlib.sha256(json.dumps(failed).encode()).hexdigest()[:12] if failed else None


def _trailing(items, same):
    n = 0
    for x in reversed(items):
        if not same(x):
            break
        n += 1
    return n


def only_generated_out_of_scope(attempt):
    """True when the one failed check is scope and every path it names is a known generated file."""
    failed = [c for c in ((attempt.get("verdict") or {}).get("checks") or []) if not c["passed"]]
    m = len(failed) == 1 and failed[0]["name"] == "scope" and re.match(r"out of scope: (.*) \(", failed[0].get("detail", ""))
    return bool(m) and all(GENERATED.search(x.strip()) for x in m.group(1).split(","))


def decide(attempts, max_attempts=None):
    counted = [a for a in attempts if a.get("outcome") != "limit"]
    failures = [a["executor"] for a in counted]
    sigs = [signature(a) for a in counted]
    last = sigs[-1] if sigs else None
    same = _trailing(sigs, lambda s: s is not None and s == last)
    if same >= SAME_FAILURE:  # the same failure again: this executor will not fix it
        ex = counted[-1]["executor"]
        failures += [ex] * max(0, FAILS_PER_EXECUTOR - failures.count(ex))
    dying = _trailing(counted, lambda a: a.get("outcome") == "exited")
    pause, reason = False, ""
    if dying >= DYING_STREAK:
        pause, reason = True, f"{dying} workers in a row exited without reporting: the operator must look"
    elif same >= SAME_PAUSE:
        pause, reason = True, f"same failure {same} times in a row, needs triage: stop redispatching it"
    elif max_attempts and len(counted) >= max_attempts:
        pause, reason = True, f"the plan's last-resort limit of {max_attempts} attempts is reached"
    alert = reason or (f"the same failure {same} times in a row" if same >= ALERT_STREAK else "")
    triage = "coordinator" if counted and only_generated_out_of_scope(counted[-1]) else "operator" if pause else "develop"
    return {"failures": ",".join(failures), "attempt": len(counted) + 1, "pause": pause,
            "reason": reason, "alert": alert, "triage": triage}


def brief(task, verdict, attempt, forbidden_resources=(), fresh=False):
    failed = [c for c in (verdict or {}).get("checks", []) if not c["passed"]]
    lines = []
    if fresh:  # the worker starts in a new worktree: it has none of the previous attempt's work or context
        lines += [f"Task {task['id']}: {task.get('title', '')}", "", "Change: " + task["change"],
                  "Acceptance: " + task["acceptance"], "Touch only: " + ", ".join(task["touch_paths"]),
                  "Checks:"] + [f"  {c if isinstance(c, str) else c['cmd']}" for c in task.get("checks", [])] + [""]
    lines += [f"Attempt {attempt} of task {task['id']}. The previous attempt failed these checks:"]
    lines += [f"- {c['name']}: {c['detail']}" for c in failed] or ["- (no QA verdict: the worker ended without reporting)"]
    lines += ["", "Fix exactly that. Before you report done, run these from the worktree root and confirm each "
              "exits 0:"]
    cmds = [c if isinstance(c, str) else c["cmd"] for c in task.get("checks", [])]
    lines += [f"  {c}" for c in cmds] or ["  (the task has no commands)"]
    lines += ["", "Change only: " + ", ".join(task["touch_paths"]) + ". Do not commit or push."]
    if forbidden_resources:
        lines.append("Do not touch: " + ", ".join(forbidden_resources) + ".")
    lines.append("Leave no generated files outside the scope: run python with -B and delete any __pycache__ before you report.")
    return "\n".join(lines)


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="retry")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("next")
    n.add_argument("--attempts", required=True)
    n.add_argument("--max-attempts", type=int)
    b = sub.add_parser("brief")
    b.add_argument("--plan", required=True)
    b.add_argument("--task", required=True)
    b.add_argument("--verdict")
    b.add_argument("--attempt", type=int, required=True)
    b.add_argument("--fresh", action="store_true", help="the worker gets a new worktree: include the whole task")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "next":
            print(json.dumps(decide(_load(a.attempts), a.max_attempts), indent=2))
        else:
            plan = _load(a.plan)
            task = next(t for t in plan["tasks"] if t["id"] == a.task)
            print(brief(task, _load(a.verdict) if a.verdict else None, a.attempt,
                        plan.get("forbidden_resources", []), a.fresh))
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as ex:
        print(f"error: {ex!r}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
