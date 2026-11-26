"""One decision of the coordinator loop: what to start or ask for now. Stdlib only. Never calls Orca.

It reads the plan, the executors and the ledger, asks `capacity.py` whether the machine can take more,
and prints the actions for the coordinator to carry out. The loop is then: `step.py`, do each action,
wait for Orca mail (`check --wait`), record the result with `ledger.py add`, repeat.

  python3 scripts/step.py --plan plan.json --executors executors.json --ledger .orca-orchestrator/ledger.jsonl
         [--capacity-file cap.json] [--now ISO]

Actions: {"action": "start", task, executor, attempt, retry}   start (or restart) one worker
         {"action": "pause", task, reason, alert}               tell the operator; record `paused`
         {"action": "coordinator_fix", task, reason}            only generated files failed: clean, verify again
         {"action": "ask_operator", reason}                     nothing can move without a person
         {"action": "wait", reason}                             starts held back (capacity or the plan's cap)
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capacity  # noqa: E402
import ledger  # noqa: E402
import retry  # noqa: E402
from pick import pick_executor, ready_tasks  # noqa: E402


def _capacity(path, now):
    if path:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    free, swap = capacity.probe()
    ok, reason = capacity.decide(free, swap, 15, None)
    return {"ok": ok, "reason": reason}


def step(plan, cfg, events, cap, now):
    st = ledger.state(events)
    accepted, active, paused = set(st["accepted"]), set(st["active"]), set(st["paused"])
    by_id = {t["id"]: t for t in plan["tasks"]}
    actions = []
    ready = ready_tasks(plan, accepted, [], active | paused)  # a paused task keeps its paths busy
    if not ready:
        if not active and not paused and len(accepted) < len(by_id):
            actions.append({"action": "ask_operator", "reason": "no task can start and none is running"})
        for tid in sorted(paused):
            actions.append({"action": "ask_operator", "reason": f"{tid} is paused and waits for the operator"})
        return actions
    mp = plan.get("max_parallel", "auto")
    room = len(ready) if mp == "auto" else max(0, mp - len(active))
    if cap.get("ok") is False:
        return [{"action": "wait", "reason": f"capacity: {cap.get('reason', 'not enough memory')}"}]
    if cap.get("ok") is None and mp == "auto":
        return [{"action": "ask_operator", "reason": "capacity cannot be measured here: set plan.max_parallel"}]
    for tid in ready:
        past = ledger.attempts(events, tid)
        d = retry.decide(past, plan.get("max_attempts"))
        if d["pause"]:
            actions.append({"action": "pause", "task": tid, "reason": d["reason"], "alert": d["alert"]})
            continue
        if d["triage"] == "coordinator":  # no worker, so no room used; a repeat counts toward the same-failure pause
            actions.append({"action": "coordinator_fix", "task": tid, "reason": "only generated files out of "
                            "scope: delete them in the worktree and run verify again, no new dispatch"})
            continue
        if room <= 0:
            actions.append({"action": "wait", "reason": f"plan.max_parallel is {mp}", "task": tid})
            continue
        failed = [x for x in d["failures"].split(",") if x]
        ex = pick_executor(by_id[tid], cfg, now, {x: failed.count(x) for x in set(failed)})
        if ex is None:
            actions.append({"action": "ask_operator", "task": tid, "reason": "no executor fits (all out or blocked)"})
            continue
        room -= 1
        act = {"action": "start", "task": tid, "executor": ex, "attempt": d["attempt"], "retry": bool(past)}
        if d["alert"]:
            act["alert"] = d["alert"]
        actions.append(act)
    return actions


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="step")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--executors", required=True)
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--capacity-file")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    try:
        now = datetime.fromisoformat(a.now) if a.now else datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        out = step(_load(a.plan), _load(a.executors), ledger.read(a.ledger), _capacity(a.capacity_file, now), now)
    except (OSError, ValueError, KeyError, TypeError) as ex:
        print(f"error: {ex!r}", file=sys.stderr)
        return 2
    print(json.dumps({"actions": out}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
