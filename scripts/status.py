"""One-screen text status of a plan: what has not started, what runs and for how long it has been silent,
what is done, what needs attention. Stdlib only; reads files, never calls Orca.

Usage: python3 scripts/status.py --plan plan.json [--accepted A,B] [--review-pending C]
       [--waiting D,E] [--snapshot .orca-orchestrator/snapshot.json] [--state .orca-orchestrator/monitor-state.json] [--now ISO]
"""
import argparse
import json
import sys
from datetime import datetime, timezone

ATTENTION = ("stuck", "needs_answer", "exited", "limit")


def _load(path, default):
    if not path:
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _ago(iso, now):
    if not iso:
        return "no output seen yet"
    m = int((now - datetime.fromisoformat(iso)).total_seconds() // 60)
    return f"silent for {m} min" if m else "output in the last minute"


def stages(plan, accepted, review, snapshot, state, now, waiting=()):
    """`waiting`: ids waiting on the operator (ledger paused or escalated); `ledger.py waiting` lists them."""
    live = {i["task"]: i for i in snapshot}
    cols = {"waiting on operator": [], "not started": [], "in progress": [], "done": [], "attention": []}
    for t in plan["tasks"]:
        tid, e = t["id"], state.get(t["id"], {})
        title = t.get("title", "")
        if tid in accepted:
            cols["done"].append(f"{tid}  {title}")
        elif tid in waiting:
            cols["waiting on operator"].append(f"{tid}  {title}")
        elif tid in review:
            cols["in progress"].append(f"{tid}  {title}: accepted by QA, waiting for its review")
        elif tid in live:
            it = live[tid]
            if e.get("verdict") in ATTENTION or it["state"] in ("exited", "failed"):
                cols["attention"].append(f"{tid}  {title}: {e.get('verdict') or it['state']} ({it.get('executor', '?')})")
            elif it["state"] == "queued":
                cols["in progress"].append(f"{tid}  {title}: queued, waiting for machine capacity")
            else:
                cols["in progress"].append(f"{tid}  {title}: {it.get('executor', '?')}, {_ago(e.get('changed_at'), now)}")
        else:
            waits = [d for d in t["deps"] if d not in accepted]
            cols["not started"].append(f"{tid}  {title}: " + (f"waits for {', '.join(waits)}" if waits else "ready"))
    return cols


def render(cols):
    out = []
    for name, rows in cols.items():
        out.append(f"{name.upper()} ({len(rows)})")
        out += [f"  {r}" for r in rows]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="status")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--accepted", default="")
    ap.add_argument("--review-pending", default="")
    ap.add_argument("--waiting", default="")
    ap.add_argument("--snapshot")
    ap.add_argument("--state")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    try:
        now = datetime.fromisoformat(a.now) if a.now else datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        cols = stages(_load(a.plan, None), {x for x in a.accepted.split(",") if x},
                      {x for x in a.review_pending.split(",") if x}, _load(a.snapshot, []), _load(a.state, {}), now,
                      {x for x in a.waiting.split(",") if x})
    except (OSError, ValueError, KeyError, TypeError) as ex:
        print(f"error: {ex!r}", file=sys.stderr)
        return 2
    print(render(cols))
    return 0


if __name__ == "__main__":
    sys.exit(main())
