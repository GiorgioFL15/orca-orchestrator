"""Append-only ledger of what happened to each task. Stdlib only. This script never calls Orca.

One JSON line per event in `.orca-orchestrator/ledger.jsonl` (git-ignored). Everything else reads it:
`retry.py` (the attempts), `step.py` (what to do next), `status.py` (what the plan looks like). Each event
also says which card update it implies, so the board follows the ledger instead of the coordinator's memory.

  python3 scripts/ledger.py add --file L --task T-1 --event started --executor claude:haiku --attempt 1
  python3 scripts/ledger.py add --file L --task T-1 --event attempt_end --executor claude:haiku \
         --outcome qa_failed --verdict verdict.json
  python3 scripts/ledger.py state --file L            # {accepted, active, review_pending, paused}
  python3 scripts/ledger.py attempts --file L --task T-1   # the attempts.json of retry.py

Events: started, attempt_end (outcome qa_failed | exited | limit), review_pending, accepted, paused, resumed.
`resumed` (the operator dealt with a pause) starts that task's attempt count over.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

EVENTS = ("started", "attempt_end", "review_pending", "accepted", "paused", "resumed")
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
    if e == "paused":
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
        last[ev["task"]] = ev["event"]
    pick = lambda *names: sorted(t for t, e in last.items() if e in names)  # noqa: E731
    return {"accepted": pick("accepted"), "active": pick("started", "review_pending"),
            "review_pending": pick("review_pending"), "paused": pick("paused")}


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


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ledger")
    ap.add_argument("cmd", choices=("add", "state", "attempts"))
    ap.add_argument("--file", required=True)
    ap.add_argument("--task")
    ap.add_argument("--event")
    ap.add_argument("--executor")
    ap.add_argument("--attempt", type=int)
    ap.add_argument("--outcome")
    ap.add_argument("--verdict", help="JSON file with the verify.py output")
    ap.add_argument("--detail")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "add":
            ev = add(a.file, {"task": a.task, "event": a.event, "executor": a.executor, "attempt": a.attempt,
                              "outcome": a.outcome, "detail": a.detail,
                              "verdict": _load(a.verdict) if a.verdict else None})
            print(json.dumps({"event": ev, "card": card_update(ev)}, indent=2))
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
