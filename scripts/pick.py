"""Executor selection and ready-task computation. Stdlib only."""
import argparse
import copy
import fnmatch
import json
import sys
from datetime import date, datetime, timezone

LEVELS = ("low", "medium", "high")


def _blocked(e, now):
    b = e.get("blocked_until")
    if not b:
        return False
    d = datetime.fromisoformat(b)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return now < d


FAILS_PER_EXECUTOR = 2  # failures on one executor before the task moves up the ladder


def pick_executor(task, cfg, now, failures=None):
    """First fitting executor. failures maps executor id -> failed attempts of this task: an executor that
    failed FAILS_PER_EXECUTOR times is skipped; when every fitting one has, retry on the last (strongest)."""
    failures = failures or {}
    by_id = {e["id"]: e for e in cfg["executors"]}
    allowed = cfg.get("allowed_models") or None
    need = LEVELS.index(task["complexity"])

    def ok(eid, risk_check):
        e = by_id.get(eid)
        return (e is not None and LEVELS.index(e["max_complexity"]) >= need and not _blocked(e, now)
                and (allowed is None or eid in allowed)
                and not (risk_check and task["risk"] == "high" and e["tier"] == "cheap"))

    def fresh(eid):
        return ok(eid, True) and failures.get(eid, 0) < FAILS_PER_EXECUTOR

    hint = task.get("executor_hint")
    # a hint still may not put a high-risk task on a cheap tier
    if isinstance(hint, str) and hint in cfg["ladder"] and fresh(hint):
        return hint
    pick = next((eid for eid in cfg["ladder"] if fresh(eid)), None)
    if pick is None:  # all worn out: keep retrying, on the strongest that fits
        pick = next((eid for eid in reversed(cfg["ladder"]) if ok(eid, True)), None)
    return pick


def paths_overlap(a, b):
    a, b = a.rstrip("/"), b.rstrip("/")
    if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
        return True
    return fnmatch.fnmatch(a, b) or fnmatch.fnmatch(b, a)


def ready_tasks(plan, accepted, active_paths, active=()):
    """Ids that can start now. `active` are tasks started and not yet accepted, including one accepted by
    QA that still waits for its review: never started twice, and their paths stay busy. An `exclusive` task
    starts only when nothing else is active, and holds back the tasks after it until it has run."""
    by_id = {t["id"]: t for t in plan["tasks"]}
    live = [by_id[i] for i in active if i in by_id]
    if any(t.get("exclusive") for t in live):
        return []
    busy = set(active_paths) | {p for t in live for p in t["touch_paths"]}
    out = []
    for t in plan["tasks"]:
        if t["id"] in accepted or t["id"] in active or not all(d in accepted for d in t["deps"]):
            continue
        if t.get("exclusive"):
            if not (out or busy or active):
                out.append(t["id"])
            break  # not yet alone: start nothing after it, so it cannot be starved
        if any(paths_overlap(p, q) for p in t["touch_paths"] for q in busy):
            continue
        out.append(t["id"])
        busy.update(t["touch_paths"])
    return out


def mark_blocked(cfg, executor_id, until):
    new = copy.deepcopy(cfg)
    for e in new["executors"]:
        if e["id"] == executor_id:
            e["blocked_until"] = until
            return new
    raise ValueError(f"unknown executor {executor_id}")


def _load(p):
    with open(p) as f:
        return json.load(f)


def _csv(s):
    return {x for x in s.split(",") if x}


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("executor")
    e.add_argument("--plan", required=True)
    e.add_argument("--task", required=True)
    e.add_argument("--config", required=True)
    e.add_argument("--failures", default="", help="comma list of executor ids, one per failed attempt")
    r = sub.add_parser("ready")
    r.add_argument("--plan", required=True)
    r.add_argument("--accepted", default="")
    r.add_argument("--active-paths", default="")
    r.add_argument("--active", default="", help="task ids started and not yet accepted (awaiting review too)")
    b = sub.add_parser("block")
    b.add_argument("--config", required=True)
    b.add_argument("--executor", required=True)
    b.add_argument("--until", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "executor":
        task = next(t for t in _load(a.plan)["tasks"] if t["id"] == a.task)
        failed = [x for x in a.failures.split(",") if x]
        print(pick_executor(task, _load(a.config), datetime.now(timezone.utc),
                            {x: failed.count(x) for x in set(failed)}) or "none")
    elif a.cmd == "ready":
        print("\n".join(ready_tasks(_load(a.plan), _csv(a.accepted), _csv(a.active_paths), _csv(a.active))))
    else:
        try:
            date.fromisoformat(a.until)  # the rule schema.validate_executors applies to blocked_until
        except ValueError:
            print("error: --until must be an ISO date (YYYY-MM-DD)", file=sys.stderr)
            return 1
        try:
            new = mark_blocked(_load(a.config), a.executor, a.until)
        except ValueError as e:  # unknown executor, or a config that is not JSON
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(json.dumps(new, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
