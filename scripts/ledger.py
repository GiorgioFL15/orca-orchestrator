"""Append-only ledger of what happened to each task. Stdlib only. This script never calls Orca.

One JSON line per event in `.orca-orchestrator/ledger.jsonl` (git-ignored). Everything else reads it:
`retry.py` (the attempts), `step.py` (what to do next), `status.py` (what the plan looks like). Each event
also says which card update it implies, so the board follows the ledger instead of the coordinator's memory.

  python3 scripts/ledger.py add --file L --task T-1 --event started --executor claude:haiku --attempt 1
  python3 scripts/ledger.py add --file L --task T-1 --event attempt_end --executor claude:haiku \
         --outcome qa_failed --verdict verdict.json
  python3 scripts/ledger.py state --file L            # {accepted, active, review_pending, paused}
  python3 scripts/ledger.py waiting --file L          # T-3,T-5: ids waiting on the operator (paused, escalated)
  python3 scripts/ledger.py attempts --file L --task T-1   # the attempts.json of retry.py

Events: started, attempt_end (outcome qa_failed | exited | limit), review_pending, accepted, paused, escalated,
resumed. `escalated` (the operator was asked; the worker may still run) leaves the task's state as it was and
only marks it as waiting on the operator, like `paused`; `resumed` clears both. After a pause, `resumed` also
starts that task's attempt count over. `add --panel OUT --plan P [--manual M]` rewrites the panel file after
every append, so the dashboard never goes stale (see panel.py).
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

EVENTS = ("started", "attempt_end", "review_pending", "accepted", "paused", "escalated", "resumed")
on_add = None  # shortcut: one module-level hook, set by a CLI that was given --panel; called after each append
OUTCOMES = ("qa_failed", "exited", "limit")


def card_update(ev):
    """The card change this event implies (CONTRACT.md statuses), or None."""
    e, t = ev["event"], ev["task"]
    if e in ("started", "review_pending", "resumed"):
        return {"key": t, "status": "doing", **({"executor": ev["executor"]} if ev.get("executor") else {})}
    if e == "attempt_end":
        return {"key": t, "status": "doing", "result": f"attempt {ev.get('attempt', '?')}: {ev['outcome']}"}
    if e == "accepted":
        return {"key": t, "status": "done"}
    if e in ("paused", "escalated"):
        return {"key": t, "status": "blocked", "result": ev.get("detail", "waiting for the operator")}
    return None


def add(path, ev, now=None):
    if ev.get("event") not in EVENTS or not ev.get("task"):
        raise ValueError(f"event must be one of {', '.join(EVENTS)} and name a task")
    if ev["event"] == "attempt_end":
        if ev.get("outcome") not in OUTCOMES:
            raise ValueError(f"attempt_end needs --outcome: {', '.join(OUTCOMES)}")
        if not ev.get("executor"):  # retry.py reads it from every finished attempt
            raise ValueError("attempt_end needs --executor")
    ev = {"ts": (now or datetime.now(timezone.utc)).isoformat(), **{k: v for k, v in ev.items() if v is not None}}
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(ev) + "\n")  # one write of one line: concurrent appenders do not interleave
    if on_add:
        on_add()
    return ev


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []


def state(events):
    last = {}
    for ev in events:
        t, e = ev["task"], ev["event"]
        if e == "escalated" or (e == "resumed" and last.get(t) != "paused"):
            continue  # neither changes what the task is doing
        last[t] = e
    pick = lambda *names: sorted(t for t, e in last.items() if e in names)  # noqa: E731
    return {"accepted": pick("accepted"), "active": pick("started", "review_pending"),
            "review_pending": pick("review_pending"), "paused": pick("paused")}


def waiting(events):
    """Tasks waiting on the operator: the last thing recorded about them is `paused` or `escalated`."""
    w = {}
    for ev in events:
        w[ev["task"]] = ev["event"] in ("paused", "escalated")
    return sorted(t for t, on in w.items() if on)


def attempts(events, task):
    """Finished attempts of a task since its last `resumed`, in the shape retry.py reads."""
    out = []
    for ev in events:
        if ev["task"] != task:
            continue
        if ev["event"] == "resumed":
            out = []
        elif ev["event"] == "attempt_end":
            out.append({k: ev[k] for k in ("executor", "outcome", "verdict") if k in ev})
    return out


def panel_hook(plan, ledger_path, out, manual=None):
    """The callable for `on_add`: rewrite the panel file. A panel failure never undoes the event."""
    def hook():
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import panel
        try:
            panel.refresh(plan, ledger_path, out, manual)
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as ex:
            print(f"warning: panel not refreshed: {ex!r}", file=sys.stderr)
    return hook


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ledger")
    ap.add_argument("cmd", choices=("add", "state", "attempts", "waiting"))
    ap.add_argument("--file", required=True)
    ap.add_argument("--task")
    ap.add_argument("--event")
    ap.add_argument("--executor")
    ap.add_argument("--attempt", type=int)
    ap.add_argument("--outcome")
    ap.add_argument("--verdict", help="JSON file with the verify.py output")
    ap.add_argument("--detail")
    ap.add_argument("--panel", help="add: rewrite this panel file after the append (needs --plan)")
    ap.add_argument("--plan")
    ap.add_argument("--manual", help="add: manual tasks file for the panel")
    a = ap.parse_args(argv)
    global on_add
    try:
        if a.cmd == "add":
            if a.panel:
                on_add = panel_hook(a.plan, a.file, a.panel, a.manual)
            ev = add(a.file, {"task": a.task, "event": a.event, "executor": a.executor, "attempt": a.attempt,
                              "outcome": a.outcome, "detail": a.detail,
                              "verdict": _load(a.verdict) if a.verdict else None})
            print(json.dumps({"event": ev, "card": card_update(ev)}, indent=2))
        elif a.cmd == "waiting":
            print(",".join(waiting(read(a.file))))
        elif a.cmd == "state":
            print(json.dumps(state(read(a.file)), indent=2))
        else:
            print(json.dumps(attempts(read(a.file), a.task), indent=2))
    except (OSError, ValueError, KeyError) as ex:
        print(f"error: {ex!r}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
