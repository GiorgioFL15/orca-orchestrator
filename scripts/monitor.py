"""Watchdog pass over the running workers. Stdlib only.

The coordinator saves one snapshot of the running workers (see reference/monitor.md), runs `tick`, and
carries out the actions it prints. This script decides; it never calls Orca.

Usage: python3 scripts/monitor.py tick --plan plan.json --snapshot snap.json --state STATE.json [--now ISO]
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone

DEFAULT_MINUTES = 5
STUCK_AFTER = 2      # unchanged checks in a row before a worker counts as stuck
MAX_RESTARTS = 2     # restarts of a stuck task before the operator is asked
GRACE_S = 120        # a worker that has shown no output this long after it was first seen gets `submit`
LIMIT = re.compile(r"usage limit|rate limit|limit (resets|reached)", re.I)


def minutes_for(plan, tid):
    task = next((t for t in plan["tasks"] if t["id"] == tid), {})
    return task.get("monitor_minutes") or plan.get("monitor_minutes") or DEFAULT_MINUTES


def _act(item, verdict, action, reason, **extra):
    return {"task": item["task"], "dispatch": item.get("dispatch"), "verdict": verdict,
            "action": action, "reason": reason, **extra}


def _judge(item, e, now):
    """One due check of one worker. Updates entry e in place and returns an action."""
    out = item.get("output") or ""
    if item["state"] == "queued":  # not started yet, held back by the machine: a wait, never a failure
        return _act(item, "waiting_capacity", "none", "waiting for capacity (memory); not a failure")
    if item["state"] in ("exited", "failed"):
        e.update(quiet=0, nudged=False, digest=None, q_id=None, escalated=False, first_seen=None, submitted=False)
        if LIMIT.search(out):
            return _act(item, "limit", "block_executor", "the provider refused for a usage limit")
        return _act(item, "exited", "retry", "the worker ended without reporting done")
    q = item.get("question")
    if q or item.get("agent_wait"):
        if item.get("agent_wait") and not q:
            if e.get("escalated"):
                return _act(item, "needs_answer", "none", "waiting for the operator")
            e["escalated"] = True
            return _act(item, "needs_answer", "escalate", "the worker waits on a prompt only a person can answer")
        if e.get("q_id") != q["id"]:
            e.update(q_id=q["id"], escalated=False)
            return _act(item, "needs_answer", "answer", "answer it only if the approved plan already says how",
                        question=q.get("text", ""))
        if e.get("escalated"):
            return _act(item, "needs_answer", "none", "waiting for the operator")
        e["escalated"] = True
        return _act(item, "needs_answer", "escalate", "the question is not answered by the plan",
                    question=q.get("text", ""))
    digest = hashlib.sha256(out.encode("utf-8", "replace")).hexdigest()
    if not e.get("first_seen"):
        e["first_seen"] = now.isoformat()
    if (digest == e.get("digest") and item.get("no_output") and not e.get("submitted")
            and (now - datetime.fromisoformat(e["first_seen"])).total_seconds() >= GRACE_S):
        e["submitted"] = True  # once: after this a silent worker takes the normal stuck path
        return _act(item, "not_started", "submit", "no output since it started: the brief may be pasted but not "
                    "submitted; read the terminal, send Enter once", terminal=item.get("terminal"))
    if digest != e.get("digest"):
        e.update(digest=digest, quiet=0, nudged=False, escalated=False, q_id=None)
        return _act(item, "working", "none", "output changed since the last check")
    e["quiet"] = e.get("quiet", 0) + 1
    if e["quiet"] < STUCK_AFTER:
        return _act(item, "working", "none", "quiet, not yet stuck")
    if not e.get("nudged"):
        e["nudged"] = True
        return _act(item, "stuck", "nudge", "no new output; ask the worker for its status and to continue")
    if e.get("restarts", 0) < MAX_RESTARTS:
        e.update(restarts=e.get("restarts", 0) + 1, nudged=False, quiet=0, digest=None, first_seen=None, submitted=False)
        return _act(item, "stuck", "restart", "still silent after a nudge; stop it and retry on the next executor")
    if e.get("escalated"):
        return _act(item, "stuck", "none", "waiting for the operator")
    e["escalated"] = True
    return _act(item, "stuck", "escalate", "restarted and still stuck; the operator must look")


def tick(plan, snapshot, state, now):
    """Returns (actions, new_state, seconds until the next task is due)."""
    new, actions, wait = {}, [], None
    for item in snapshot:
        tid = item["task"]
        e = dict(state.get(tid, {}))
        every = minutes_for(plan, tid) * 60
        last = e.get("last_check")
        age = (now - datetime.fromisoformat(last)).total_seconds() if last else None
        if age is not None and age < every:
            new[tid] = e
            left = every - age
        else:
            before = e.get("digest")
            act = _judge(item, e, now)
            actions.append(act)
            e["verdict"] = act["verdict"]
            if e.get("digest") not in (None, before):
                e["changed_at"] = now.isoformat()  # lets status.py say how long a worker has been silent
            e["last_check"] = now.isoformat()
            new[tid] = e
            left = every
        wait = left if wait is None else min(wait, left)
    return actions, new, int(wait) if wait is not None else DEFAULT_MINUTES * 60


def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        if default is not None:
            return default
        raise


def main(argv=None):
    ap = argparse.ArgumentParser(prog="monitor")
    ap.add_argument("cmd", choices=("tick",))
    ap.add_argument("--plan", required=True)
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--now", help="ISO time (tests); default now")
    a = ap.parse_args(argv)
    try:
        plan, snap, state = _load(a.plan), _load(a.snapshot), _load(a.state, {})
        now = datetime.fromisoformat(a.now) if a.now else datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        actions, new, wait = tick(plan, snap, state, now)
        tmp = a.state + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(new, f, indent=2)
        os.replace(tmp, a.state)
    except (OSError, ValueError, KeyError, TypeError) as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    print(json.dumps({"actions": actions, "next_check_s": wait}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
